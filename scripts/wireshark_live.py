"""Forward a growing local PCAP file to Wireshark over loopback TCP."""
import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time


def forward(path, connection):
    """Read from the beginning, then follow new bytes until interrupted."""
    with path.open('rb', buffering=0) as source:
        header = bytearray()
        while len(header) < 24:
            chunk = source.read(24 - len(header))
            if chunk:
                header.extend(chunk)
            else:
                time.sleep(0.05)
        if bytes(header[:4]) not in (b'\xd4\xc3\xb2\xa1', b'\xa1\xb2\xc3\xd4',
                                    b'\x4d\x3c\xb2\xa1', b'\xa1\xb2\x3c\x4d'):
            raise ValueError('O ficheiro nao tem um cabecalho PCAP valido.')
        connection.sendall(header)
        while True:
            chunk = source.read(65536)
            if chunk:
                connection.sendall(chunk)
            else:
                if path.stat().st_size < source.tell():
                    raise RuntimeError('O PCAP foi truncado. Reinicia o script.')
                time.sleep(0.05)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pcap', type=Path, help='Ficheiro PCAP produzido pelo GNU Radio')
    parser.add_argument('--wireshark', help='Caminho para Wireshark.exe')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not args.pcap.is_file():
        parser.error('PCAP inexistente. Inicia primeiro a captura no GNU Radio.')
    executable = args.wireshark or shutil.which('Wireshark') or str(
        Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Wireshark' / 'Wireshark.exe')
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind(('127.0.0.1', args.port))
            server.listen(1)
            server.settimeout(30)
            subprocess.Popen([executable, '-k', '-i', f'TCP@127.0.0.1:{args.port}'])
            print('A aguardar o Wireshark...', flush=True)
            connection, _ = server.accept()
            with connection:
                connection.settimeout(5)
                print('A encaminhar o PCAP. Ctrl+C para terminar.', flush=True)
                forward(args.pcap, connection)
    except KeyboardInterrupt:
        print('\nCaptura terminada.')
    except (BrokenPipeError, ConnectionResetError):
        print('Wireshark desligado.')
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f'Erro: {exc}') from exc


if __name__ == '__main__':
    main()
