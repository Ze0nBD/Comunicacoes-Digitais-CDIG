"""Compare equalizadores gr-ieee802-11 com uma gravacao I/Q fixa.
Executar no Radioconda Prompt; apenas biblioteca standard de Python.
"""
import argparse
import collections
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from xml.sax.saxutils import escape

EQUALIZERS = ('LS', 'LMS', 'COMB', 'STA')
RATES = (6, 9, 12, 18, 24, 36, 48, 54)
MODS = ('BPSK 1/2', 'BPSK 3/4', 'QPSK 1/2', 'QPSK 3/4',
        '16-QAM 1/2', '16-QAM 3/4', '64-QAM 2/3', '64-QAM 3/4')
LOG_PATTERN = re.compile(
    r'\b(frame_equalizer|decode_mac)\s*:\s*info\s*:\s*'
    r'encoding\s*:\s*(\d+)\s*-\s*length\s*:\s*(\d+)\s*-\s*symbols\s*:\s*(\d+)')
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def parse_log(path):
    counts = collections.Counter()
    with Path(path).open(encoding='utf-8', errors='replace') as f:
        for line in f:
            for block, enc, _length, _symbols in LOG_PATTERN.findall(ANSI.sub('', line)):
                counts[(block, int(enc))] += 1
    return counts


def ratio(valid, signal):
    return round(100 * valid / signal, 4) if signal else None


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for buf in iter(lambda: f.read(1024 * 1024), b''):
            h.update(buf)
    return h.hexdigest()


def write_csv(path, rows, fields):
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields, delimiter=';')
        writer.writeheader()
        writer.writerows(rows)


def write_svg(path, rows):
    # Comparacao de contagens (media das repeticoes completas, se > 1).
    grouped = collections.defaultdict(list)
    for r in rows:
        if r['status'] == 'ok':
            grouped[r['equalizer']].append(r)
    if not grouped:
        return
    data = [(eq, sum(r['signal'] for r in g)/len(g),
             sum(r['crc_valid'] for r in g)/len(g), len(g))
            for eq, g in grouped.items()]
    ymax = max(1, max(max(a,b) for _,a,b,_ in data))
    scale = 225 / ymax
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="800" height="390" viewBox="0 0 800 390">',
             '<rect width="800" height="390" fill="white"/>',
             '<g font-family="Arial, sans-serif" fill="#172335">',
             '<text x="400" y="27" text-anchor="middle" font-size="19" font-weight="bold">Comparação de equalizadores — mesma gravação I/Q</text>',
             '<rect x="240" y="44" width="14" height="14" fill="#5279a5"/><text x="260" y="56" font-size="13">SIGNAL aceite</text>',
             '<rect x="420" y="44" width="14" height="14" fill="#2a917b"/><text x="440" y="56" font-size="13">CRC válido</text>']
    for i in range(5):
        val = ymax*i/4
        y = 302-val*scale
        lines.append(f'<path d="M75 {y:.2f} H770" stroke="#d8dee8"/>')
        lines.append(f'<text x="66" y="{y+4:.2f}" font-size="12" text-anchor="end">{val:.0f}</text>')
    for i, (eq, a, b, n) in enumerate(data):
        x = 75+(i+.5)*695/len(data)
        for center,val,col in ((x-27,a,'#5279a5'),(x+27,b,'#2a917b')):
            h=val*scale
            label=f'{val:.1f}' if n>1 else f'{val:.0f}'
            lines.append(f'<rect x="{center-21:.2f}" y="{302-h:.2f}" width="42" height="{h:.2f}" fill="{col}"/>')
            lines.append(f'<text x="{center:.2f}" y="{max(72,297-h):.2f}" text-anchor="middle" font-size="12">{label}</text>')
        lines.append(f'<text x="{x:.2f}" y="325" text-anchor="middle" font-size="14" font-weight="bold">{escape(eq)}</text>')
        lines.append(f'<text x="{x:.2f}" y="342" text-anchor="middle" font-size="11">n={n}</text>')
    lines.extend(['<text x="400" y="372" font-size="12" text-anchor="middle">Contagens por ensaio (média se repetido); não correspondem a uma PER.</text>', '</g></svg>'])
    path.write_text('\n'.join(lines), encoding='utf-8')


def main(argv=None):
    root = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--iq-path', type=Path, default=root.parent/'dados'/'semana8_pluto_canal100.bin')
    p.add_argument('--flowgraph', type=Path, default=root/'grc'/'melhorias_equalizadores_offline.py')
    p.add_argument('--freq', type=int, default=5_500_000_000)
    p.add_argument('--n-samples', type=int, default=20_000_000)
    p.add_argument('--equalizers', nargs='+', choices=EQUALIZERS, default=list(EQUALIZERS))
    p.add_argument('--repeat', type=int, default=1)
    p.add_argument('--timeout', type=float, default=180, help='Limite em segundos por ensaio')
    p.add_argument('--out-dir', type=Path, help='Pasta base para resultados (default: junto ao IQ)')
    args = p.parse_args(argv)
    iq = args.iq_path.resolve()
    fg = args.flowgraph.resolve()
    if args.n_samples <= 0 or args.freq <= 0 or args.repeat <= 0 or args.timeout <= 0:
        p.error('Frequencia, amostras, repeticoes e timeout devem ser positivos.')
    if len(set(args.equalizers)) != len(args.equalizers):
        p.error('Nao repitas nomes em --equalizers; usa --repeat.')
    if not iq.is_file():
        p.error(f'Gravacao IQ nao encontrada: {iq}')
    if not fg.is_file():
        p.error(f'Flowgraph Python nao encontrado: {fg}. Gera-o com F5 no GRC.')
    size = iq.stat().st_size
    if size % 8 or size < args.n_samples*8:
        p.error(f'Ficheiro complex64 invalido ou demasiado curto: {size} bytes; necessarios {args.n_samples*8}.')
    parent = args.out_dir.resolve() if args.out_dir else iq.parent
    stamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    out = parent/f'benchmark_equalizers_{stamp}'
    out.mkdir(parents=True, exist_ok=False)
    manifest = {'iq_path': str(iq), 'iq_bytes': size, 'iq_sha256': sha256(iq),
                'flowgraph': str(fg), 'flowgraph_sha256': sha256(fg),
                'freq_hz': args.freq, 'n_samples': args.n_samples,
                'sample_rate_hz_assumed': 20_000_000, 'equalizers': args.equalizers,
                'repeat': args.repeat, 'python': sys.executable,
                'started': dt.datetime.now().isoformat(),
                'notes': 'complex64; SIGNAL e CRC por logs; sem estimativa de SNR; sem PER.'}
    (out/'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f'IQ: {iq}\nAmostras: {args.n_samples:,}\nResultados: {out}\n', flush=True)
    rows, rates = [], []
    fields = ['equalizer','repetition','signal','crc_valid','crc_ratio_pct','wall_seconds','status','returncode','log']
    rate_fields = ['equalizer','repetition','encoding','rate_mbps','modulation','signal','crc_valid','crc_ratio_pct','status']
    for rep in range(1, args.repeat+1):
        for eq in args.equalizers:
            log = out/f'{eq}_r{rep:02d}.log'
            cmd = [sys.executable, '-u', str(fg), '--eq-name', eq, '--freq', str(args.freq),
                   '--iq-path', str(iq), '--n-samples', str(args.n_samples)]
            print(f'[{eq} {rep}/{args.repeat}] A executar...', flush=True)
            status, code = 'ok', None
            t0=time.perf_counter()
            with log.open('wb') as f:
                try:
                    cp = subprocess.run(cmd, cwd=fg.parent, stdout=f, stderr=subprocess.STDOUT,
                                        timeout=args.timeout, check=False)
                    code=cp.returncode
                    if code != 0:
                        status='error'
                except subprocess.TimeoutExpired:
                    status='timeout'
                except OSError as exc:
                    f.write(f'\nLaunch error: {exc}\n'.encode('utf-8', errors='replace'))
                    status='launch_error'
            elapsed=round(time.perf_counter()-t0,3)
            c=parse_log(log)
            signal=sum(v for (k,_),v in c.items() if k=='frame_equalizer')
            valid=sum(v for (k,_),v in c.items() if k=='decode_mac')
            if status=='ok' and (not signal or valid>signal or any(e not in range(8) for _,e in c)
                                 or any(c['decode_mac',e]>c['frame_equalizer',e] for e in range(8))):
                status='check_logs'
            row=dict(equalizer=eq,repetition=rep,signal=signal,crc_valid=valid,
                     crc_ratio_pct=ratio(valid,signal) if status=='ok' else None,
                     wall_seconds=elapsed,status=status,returncode=code,log=log.name)
            rows.append(row)
            for e in range(8):
                a,b=c['frame_equalizer',e],c['decode_mac',e]
                rates.append(dict(equalizer=eq,repetition=rep,encoding=e,rate_mbps=RATES[e],
                                  modulation=MODS[e],signal=a,crc_valid=b,
                                  crc_ratio_pct=ratio(b,a) if status=='ok' else None,status=status))
            write_csv(out/'summary.csv', rows, fields)
            write_csv(out/'by_rate.csv', rates, rate_fields)
            write_svg(out/'comparison.svg', rows)
            pct = f"{row['crc_ratio_pct']:.2f}%" if row['crc_ratio_pct'] is not None else 'N/A'
            print(f'  SIGNAL={signal} | CRC={valid} | validacao={pct} | {elapsed:.2f}s | {status}', flush=True)
            if status!='ok':
                print(f'  Verificar {log.name}. Contagens nao validadas.', flush=True)
    print(f'\nFicheiros guardados em: {out}', flush=True)
    return int(any(r['status']!='ok' for r in rows))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\nBenchmark interrompido. Consultar os resultados ja guardados.', file=sys.stderr)
        sys.exit(130)
