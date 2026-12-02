"""Read classic PCAP files exported by the project's gr-foo Wireshark Connector.

The reader also supports polling a growing file without consuming partial
records. Decodes the original 17-byte layout and our corrected 15-byte layout.
No external Python dependencies are required.
"""

import argparse
from collections import Counter
from dataclasses import dataclass
import os
from pathlib import Path
import struct
from typing import Optional


# Classic PCAP magic -> byte order, timestamp resolution.
MAGIC = {
    b'\xd4\xc3\xb2\xa1': ('<', 1_000_000),
    b'\xa1\xb2\xc3\xd4': ('>', 1_000_000),
    b'\x4d\x3c\xb2\xa1': ('<', 1_000_000_000),
    b'\xa1\xb2\x3c\x4d': ('>', 1_000_000_000),
}
FRAME_TYPES = {0: 'Management', 1: 'Control', 2: 'Data', 3: 'Extension'}
SUBTYPES = {
    (0, 0): 'Association Request', (0, 1): 'Association Response',
    (0, 2): 'Reassociation Request', (0, 3): 'Reassociation Response',
    (0, 4): 'Probe Request', (0, 5): 'Probe Response',
    (0, 8): 'Beacon', (0, 9): 'ATIM', (0, 10): 'Disassociation',
    (0, 11): 'Authentication', (0, 12): 'Deauthentication', (0, 13): 'Action',
    (1, 8): 'Block ACK Request', (1, 9): 'Block ACK', (1, 10): 'PS-Poll',
    (1, 11): 'RTS', (1, 12): 'CTS', (1, 13): 'ACK',
    (1, 14): 'CF-End', (1, 15): 'CF-End + CF-ACK',
    (2, 0): 'Data', (2, 4): 'Null Data', (2, 8): 'QoS Data', (2, 12): 'QoS Null',
}
PHY = {
    6: 'BPSK 1/2', 9: 'BPSK 3/4', 12: 'QPSK 1/2', 18: 'QPSK 3/4',
    24: '16-QAM 1/2', 36: '16-QAM 3/4', 48: '64-QAM 2/3', 54: '64-QAM 3/4',
}


@dataclass(frozen=True)
class Frame:
    timestamp: float  # Host timestamp, not a calibrated RF timestamp.
    captured_length: int  # Includes Radiotap.
    mac_length: int
    frame_type: str
    subtype: str
    rate_mbps: float
    modulation: str
    snr_db: Optional[int]  # Estimate encoded by gr-foo, not calibrated RSSI.
    radiotap_frequency_mhz: int  # Original placeholder or configured frequency in corrected export.
    access_point: Optional['AccessPointInfo'] = None


@dataclass(frozen=True)
class AccessPointInfo:
    bssid: str
    ssid: Optional[str]  # None if missing; empty string if hidden.
    channel: Optional[int]
    beacon_interval_tu: int
    channel_source: Optional[str]


def decode_access_point(mac, subtype):
    """Beacon/Probe Response: fixed 24-byte MAC header + 12-byte body.

    gr-foo exports the MAC frame without FCS. Ignore incomplete IEs; use
    DS Parameter Set or HT Operation primary channel, never Radiotap 178.
    """
    if subtype not in (5, 8) or len(mac) < 36:
        return None
    # Management header is 24 bytes unless Order/HT Control is present.
    fc = struct.unpack_from('<H', mac)[0]
    if fc & 0xC300:  # protected, Order or To/From DS: not our supported layout
        return None
    addr = mac[16:22]
    if not any(addr) or addr[0] & 1:
        return None
    bssid = ':'.join(f'{b:02x}' for b in addr)
    interval = struct.unpack_from('<H', mac, 32)[0]
    ssid = None
    ds, ht = None, None
    offset = 36
    while offset + 2 <= len(mac):
        tag, size = mac[offset:offset+2]
        offset += 2
        if offset + size > len(mac):
            break
        value = mac[offset:offset+size]
        offset += size
        if tag == 0 and size <= 32 and ssid is None:
            if not any(value):
                ssid = ''
            else:
                ssid = ''.join(c if c.isprintable() else '�' for c in value.decode('utf-8', 'replace'))
        elif tag == 3 and size == 1 and 1 <= value[0] <= 14:
            ds = value[0]
        elif tag == 61 and size >= 22 and 1 <= value[0] <= 196:
            ht = value[0]
    if ds is not None and ht is not None and ds != ht:
        channel, source = None, 'DS/HT discordantes'
    elif ht is not None:
        channel, source = ht, 'HT Operation'
    elif ds is not None:
        channel, source = ds, 'DS Parameter Set'
    else:
        channel, source = None, None
    return AccessPointInfo(bssid, ssid, channel, interval, source)


def decode_frame(timestamp, packet):
    """Interpret the specific Radiotap layout exported by our gr-foo block."""
    if len(packet) < 17:
        raise ValueError('Registo demasiado curto para Radiotap e Frame Control.')
    version, _, length, bitmap = struct.unpack_from('<BBHI', packet)
    if version != 0 or (length, bitmap) not in ((17, 0x86e), (15, 0x80e)):
        raise ValueError('Formato Radiotap nao suportado por este leitor.')
    if len(packet) < length + 2:
        raise ValueError('Registo Radiotap incompleto.')
    rate = packet[9] / 2
    frequency = struct.unpack_from('<H', packet, 10)[0]
    # gr-foo uses signed 8-bit signal/noise fields to encode rounded SNR.
    snr = None
    if length == 17:
        signal, noise = struct.unpack_from('<bb', packet, 14)
        snr = signal - noise
    fc = struct.unpack_from('<H', packet, length)[0]
    frame_type, subtype = (fc >> 2) & 3, (fc >> 4) & 15
    return Frame(timestamp, len(packet), len(packet) - length,
                 FRAME_TYPES[frame_type],
                 SUBTYPES.get((frame_type, subtype), f'{FRAME_TYPES[frame_type]} subtype {subtype}'),
                 rate, PHY.get(rate, 'Unknown'), snr, frequency,
                 decode_access_point(packet[length:], subtype) if frame_type == 0 else None)


class PcapReader:
    """Maintain a cursor; poll() reads up to max_records complete records.

    Reopen after restarting the capture. A truncation that occurs and regrows
    between polls may not be detectable; do not overwrite while reading.
    """
    def __init__(self, path):
        self.path = Path(path)
        self.file = self.path.open('rb', buffering=0)
        self.endian = None
        self.resolution = None
        self.snaplen = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.file.close()

    @property
    def pending_bytes(self):
        return os.fstat(self.file.fileno()).st_size - self.file.tell()

    def _header(self):
        header = self.file.read(24)
        if len(header) < 24:
            self.file.seek(0)
            return False
        if header[:4] not in MAGIC:
            raise ValueError('PCAP classico esperado (PCAPNG nao suportado).')
        endian, resolution = MAGIC[header[:4]]
        major, minor, _, _, snaplen, linktype = struct.unpack(endian + 'HHIIII', header[4:])
        if (major, minor) != (2, 4) or linktype != 127 or not 1 <= snaplen <= 16_777_216:
            raise ValueError('Cabecalho PCAP invalido ou link type diferente de Radiotap (127).')
        self.endian, self.resolution, self.snaplen = endian, resolution, snaplen
        return True

    def poll(self, max_records=1024):
        if max_records <= 0:
            raise ValueError('max_records deve ser positivo.')
        if self.pending_bytes < 0:
            raise RuntimeError('O PCAP foi truncado. Reabre o leitor.')
        if self.endian is None and not self._header():
            return []
        frames = []
        for _ in range(max_records):
            start = self.file.tell()
            header = self.file.read(16)
            if len(header) < 16:
                self.file.seek(start)
                break
            sec, fraction, captured, original = struct.unpack(self.endian + 'IIII', header)
            if not 17 <= captured <= self.snaplen or original < captured or fraction >= self.resolution:
                raise ValueError(f'Registo PCAP invalido no offset {start}.')
            packet = self.file.read(captured)
            if len(packet) < captured:
                self.file.seek(start)
                break
            frames.append(decode_frame(sec + fraction / self.resolution, packet))
        return frames


def main():
    parser = argparse.ArgumentParser(description='Resumo de um PCAP terminado do recetor SDR.')
    parser.add_argument('pcap', type=Path)
    args = parser.parse_args()
    count = total_bytes = snr_sum = snr_count = 0
    first: Optional[float] = None
    last: Optional[float] = None
    categories, subtypes, rates, frequencies = Counter(), Counter(), Counter(), Counter()
    try:
        with PcapReader(args.pcap) as reader:
            while True:
                frames = reader.poll()
                if not frames:
                    break
                for frame in frames:
                    if first is None:
                        first = frame.timestamp
                    last = frame.timestamp
                    count += 1
                    total_bytes += frame.captured_length
                    if frame.snr_db is not None:
                        snr_sum += frame.snr_db
                        snr_count += 1
                    categories[frame.frame_type] += 1
                    subtypes[frame.subtype] += 1
                    rates[frame.rate_mbps] += 1
                    frequencies[frame.radiotap_frequency_mhz] += 1
            if reader.endian is None or reader.pending_bytes:
                raise ValueError('Cabecalho ou registo incompleto; termina a captura antes deste teste.')
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f'Erro: {exc}\n')
    print(f'Tramas: {count}')
    if count:
        elapsed = last - first
        print(f'Duracao (timestamps PCAP): {elapsed:.3f} s')
        if elapsed > 0:
            print(f'Tramas/s: {count / elapsed:.2f}')
        print(f'Bytes capturados (incl. Radiotap): {total_bytes}')
        print(f'SNR medio estimado: {snr_sum / snr_count:.2f} dB' if snr_count else 'SNR indisponivel')
        print(f'Frequencias Radiotap: {dict(frequencies)} (178 e o valor fixo do conector original)')
    for name, counter in [('Categorias', categories), ('Tipos de trama', subtypes), ('Debitos PHY (Mbit/s)', rates)]:
        print(f'\n{name}:')
        for key, value in counter.most_common():
            print(f'  {key}: {value}')


if __name__ == '__main__':
    main()
