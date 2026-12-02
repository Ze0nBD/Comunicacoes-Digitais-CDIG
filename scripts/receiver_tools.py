"""Local session metadata, CSV and safe Radiotap export for the SDR monitor."""
import csv
import json
from pathlib import Path
import re
import struct
import tempfile
from pcap_reader import MAGIC

EQUALIZERS = ('LS', 'LMS', 'COMB', 'STA')

class OverflowCounter:
    """Count standalone runs of O from gr-iio; not a lost-sample counter."""
    def __init__(self):
        self.complete = 0
        self.pending = ''
    @staticmethod
    def count_line(line):
        return sum(len(m.group()) for m in re.finditer(r'(?<![\w])O+(?![\w])', line))
    def feed(self, chunk):
        lines = (self.pending + chunk).split('\n')
        self.pending = lines.pop()
        self.complete += sum(self.count_line(line) for line in lines)
    @property
    def count(self):
        return self.complete + self.count_line(self.pending)


def sidecar(path):
    return Path(path).with_suffix('.session.json')


def save_session(path, data):
    dest = sidecar(path)
    temp = dest.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    temp.replace(dest)


def load_session(path):
    try:
        data = json.loads(sidecar(path).read_text(encoding='utf-8'))
        if isinstance(data, dict) and data.get('pcap') == Path(path).name:
            return data
    except (OSError, ValueError):
        pass
    return None


def sessions(directory):
    result = []
    for meta in Path(directory).glob('*.session.json'):
        path = meta.with_name(meta.name[:-len('.session.json')] + '.pcap')
        data = load_session(path)
        if data and path.is_file():
            result.append((path, data))
    return sorted(result, key=lambda x: str(x[1].get('started','')), reverse=True)


def export_csv(path, stats, config):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f, delimiter=';')
        w.writerow(['grupo', 'metrica', 'valor', 'unidade'])
        for k, v in config.items():
            w.writerow(['sessao', k, v, ''])
        for k,v,u in [('tramas',stats.count,''),('duracao_pcap',stats.duration,'s'),
                      ('taxa_media',stats.average_rate,'tramas/s'),('bytes',stats.total_bytes,'B'),
                      ('snr_medio',stats.average_snr,'dB'),('snr_min',stats.snr_min,'dB'),
                      ('snr_max',stats.snr_max,'dB'),('pontos_acesso',len(stats.access_points),'')]:
            w.writerow(['resumo',k,v,u])
        for group, counter in [('categoria',stats.categories),('tipo',stats.subtypes),('phy',stats.rates)]:
            for k,v in sorted(counter.items()):
                w.writerow([group,k,v,'tramas'])
        # Do not export SSID/BSSID; aggregate statistics suffice for comparisons.


def corrected_pcap(source, dest, frequency_mhz):
    """Write new PCAP: set configured RF frequency/OFDM flags, omit fake dBm.

    Original remains untouched. Corrected Radiotap has 15 bytes and no RSSI/SNR.
    Only the project's known 17-byte gr-foo format is accepted.
    """
    source, dest = Path(source), Path(dest)
    if source.resolve() == dest.resolve() or dest.exists():
        raise ValueError('Escolhe um novo ficheiro de destino.')
    if 2412 <= frequency_mhz <= 2472 or frequency_mhz == 2484:
        flags = 0x00c0
    elif 5000 <= frequency_mhz <= 5900:
        flags = 0x0140
    else:
        raise ValueError('Frequência de sintonia inválida.')
    count = 0
    tmp = None
    try:
        with source.open('rb') as src, tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
            tmp = Path(out.name)
            head = src.read(24)
            if len(head) != 24 or head[:4] not in MAGIC:
                raise ValueError('PCAP clássico incompleto ou inválido.')
            endian, resolution = MAGIC[head[:4]]
            major,minor,_,_,snap,link = struct.unpack(endian+'HHIIII',head[4:])
            if (major,minor,link)!=(2,4,127) or not 19 <= snap <= 16777216:
                raise ValueError('Formato PCAP não suportado.')
            out.write(head)
            while True:
                rec = src.read(16)
                if not rec: break
                if len(rec)!=16: raise ValueError('Registo PCAP incompleto.')
                sec,frac,cap,orig=struct.unpack(endian+'IIII',rec)
                if not 19 <= cap <= snap or cap != orig or frac >= resolution:
                    raise ValueError('Registo PCAP inválido ou truncado.')
                packet=src.read(cap)
                if len(packet)!=cap: raise ValueError('Registo PCAP incompleto.')
                ver,_,length,bitmap=struct.unpack_from('<BBHI',packet)
                if (ver,length,bitmap)!=(0,17,0x86e):
                    raise ValueError('Radiotap não corresponde ao formato original gr-foo.')
                # Flags, rate, channel frequency+flags, antenna; no dBm fields.
                rt=struct.pack('<BBHI',0,0,15,0x80e)+packet[8:10]+struct.pack('<HH',frequency_mhz,flags)+packet[16:17]
                out.write(struct.pack(endian+'IIII',sec,frac,cap-2,orig-2))
                out.write(rt+packet[17:])
                count+=1
        # Never overwrite an existing destination (also guards against a race).
        with dest.open('xb') as out, tmp.open('rb') as src:
            import shutil
            try: shutil.copyfileobj(src,out)
            except BaseException:
                out.close(); dest.unlink(missing_ok=True); raise
        return count
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)
