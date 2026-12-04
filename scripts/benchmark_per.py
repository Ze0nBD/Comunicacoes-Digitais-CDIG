"""Fase 4: PER vs SNR e multipercurso, sem alterar os flowgraphs.
Executar no Radioconda Prompt, na pasta trabalho/scripts.
Requer NumPy e o benchmark_equalizers.py existente.
"""
import argparse
import collections
import datetime as dt
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

import numpy as np
from benchmark_equalizers import EQUALIZERS, parse_log, sha256, write_csv

CHANNELS = {'plano': [1], 'eco_moderado': [1, 0, 0, .3],
            'eco_forte': [1, 0, 0, .7]}
COLORS = dict(zip(EQUALIZERS, ['#2465a4', '#d08020', '#b94153', '#16816c']))
N_TX, N_SAMPLES = 98, 198500


def frame_windows(x):
    """Independent TX count for the existing zero-padded clean recording."""
    i = np.flatnonzero(np.abs(x) > 1e-8)
    if not len(i):
        raise ValueError('Gravacao sem amostras ativas.')
    groups = np.split(i, np.flatnonzero(np.diff(i) > 100) + 1)
    windows = [(int(g[0]), int(g[-1]) + 1) for g in groups]
    if (len(windows) != N_TX or any(b-a not in (1520, 1521) for a,b in windows)
            or windows[0][0] == 0 or windows[-1][1] == len(x)):
        raise ValueError(f'Esperadas {N_TX} tramas completas de 1520/1521 amostras; '
                         f'encontradas {len(windows)}: {collections.Counter(b-a for a,b in windows)}')
    return windows


def channel_signal(x, windows, taps):
    h = np.asarray(taps, dtype=np.float64)
    h /= np.linalg.norm(h)
    y = np.convolve(x, h)[:len(x)].astype(np.complex64)
    active = np.zeros(len(x), dtype=bool)
    for a,b in windows:
        active[a:min(len(x), b+len(h)-1)] = True
    power = float(np.mean(np.abs(y[active].astype(np.complex128))**2))
    return y, active, power, h.tolist()


def add_noise(y, active, power, snr, seed):
    if snr is None:
        return y.copy(), 0.0, None
    rng = np.random.default_rng(seed)
    # Circular complex Gaussian noise; calibrate E[|n|^2] over packet windows.
    noise = rng.standard_normal(len(y)) + 1j*rng.standard_normal(len(y))
    target = power * 10**(-snr/10)
    noise *= np.sqrt(target / np.mean(np.abs(noise[active])**2))
    noisy = (y + noise).astype(np.complex64)
    actual = float(np.mean(np.abs((noisy-y)[active].astype(np.complex128))**2))
    return noisy, actual, 10*math.log10(power/actual)


def capture_worker(fg, iq, eq, freq, n, result):
    """Import generated flowgraph and attach an in-memory PDU sink at runtime."""
    from gnuradio import blocks
    import pmt
    sys.path.insert(0, str(fg.parent))
    spec = importlib.util.spec_from_file_location('per_receiver', fg)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = getattr(module, fg.stem)
    tb = cls(eq_name=eq, freq=freq, iq_path=str(iq), n_samples=n,
             noise_voltage=0.0, noise_seed=42, taps_text='1')
    sink = blocks.message_debug()
    tb.msg_connect((tb.ieee802_11_decode_mac_0, 'out'), (sink, 'store'))
    tb.run()
    frames = []
    for i in range(sink.num_messages()):
        payload = pmt.cdr(sink.get_message(i))
        # Hash only the MAC frame, not metadata (SNR/CFO vary across runs).
        data = pmt.serialize_str(payload)
        if isinstance(data, str):
            data = data.encode('latin1')
        frames.append(hashlib.sha256(data).hexdigest())
    result.write_text(json.dumps(frames), encoding='utf-8')


def run_receiver(fg, iq, eq, freq, log, timeout):
    result = log.with_suffix('.json')
    cmd = [sys.executable, '-u', str(Path(__file__).resolve()), '--capture',
           str(fg), str(iq), eq, str(freq), str(N_SAMPLES), str(result)]
    with log.open('wb') as f:
        subprocess.run(cmd, cwd=fg.parent, stdout=f, stderr=subprocess.STDOUT,
                       timeout=timeout, check=True)
    c = parse_log(log)
    sig = sum(v for (k,_),v in c.items() if k == 'frame_equalizer')
    crc = sum(v for (k,_),v in c.items() if k == 'decode_mac')
    frames = json.loads(result.read_text(encoding='utf-8'))
    if len(frames) != crc or crc > sig:
        raise RuntimeError(f'Contagens inconsistentes: SIGNAL={sig}, CRC={crc}, PDUs={len(frames)}. Consulta {log}')
    return sig, frames


def score(frames, reference):
    received = set(frames)
    valid = len(received & reference)
    return valid, len(frames)-len(received), len(received-reference), 100*(N_TX-valid)/N_TX


def plot(path, rows, channel):
    data = [r for r in rows if r['channel'] == channel and r['snr_db'] is not None]
    if not data:
        return
    levels = sorted({r['snr_db'] for r in data})
    lo, hi = min(levels), max(levels)
    if hi == lo: lo, hi = lo-1, hi+1
    x = lambda v: 80 + 670*(v-lo)/(hi-lo)
    y = lambda v: 330 - 260*v/100
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="820" height="420" viewBox="0 0 820 420">',
             '<rect width="820" height="420" fill="white"/>', '<g font-family="Arial" fill="#172335" font-size="13">',
             f'<text x="410" y="28" font-size="20" font-weight="bold" text-anchor="middle">PER vs. SNR — {escape(channel)}</text>',
             '<text x="410" y="49" text-anchor="middle">98 tramas por ensaio; SNR nas janelas de transmissao</text>']
    for v in range(0,101,20):
        lines += [f'<path d="M80 {y(v)} H750" stroke="#d8dee8"/>', f'<text x="69" y="{y(v)+4}" text-anchor="end">{v}</text>']
    for v in levels:
        lines.append(f'<text x="{x(v)}" y="350" text-anchor="middle">{v:g}</text>')
    lines += ['<path d="M80 70 V330 H750" stroke="#172335" fill="none"/>', '<text transform="translate(24 200) rotate(-90)" text-anchor="middle">PER (%)</text>', '<text x="415" y="375" text-anchor="middle">SNR nominal (dB)</text>']
    for j,eq in enumerate(EQUALIZERS):
        pts = sorted((r['snr_db'],r['per_pct']) for r in data if r['equalizer']==eq)
        col = COLORS[eq]
        if pts:
            coords = ' '.join(f'{x(a):.2f},{y(b):.2f}' for a,b in pts)
            lines.append(f'<polyline points="{coords}" fill="none" stroke="{col}" stroke-width="2"/>')
            for a,b in pts:
                lines.append(f'<circle cx="{x(a):.2f}" cy="{y(b):.2f}" r="3" fill="{col}"/>')
        lx=235+100*j
        lines.append(f'<path d="M{lx} 399 h22" stroke="{col}" stroke-width="3"/><text x="{lx+28}" y="403">{eq}</text>')
    lines.append('</g></svg>')
    path.write_text('\n'.join(lines), encoding='utf-8')


def main():
    root = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--iq-path', type=Path, default=root.parent/'dados'/'semana2_wifi_gerado.bin')
    p.add_argument('--flowgraph', type=Path, default=root/'grc'/'melhorias_deteccao_offline.py')
    p.add_argument('--reference-flowgraph', type=Path, default=root/'grc'/'melhorias_deteccao_offline.py')
    p.add_argument('--freq', type=int, default=5500000000)
    p.add_argument('--snr', type=float, nargs='+', default=[0,5,10,15,20,25,30])
    p.add_argument('--seeds', type=int, nargs='+', default=[42,43,44])
    p.add_argument('--channels', nargs='+', choices=CHANNELS, default=list(CHANNELS))
    p.add_argument('--equalizers', nargs='+', choices=EQUALIZERS, default=list(EQUALIZERS))
    p.add_argument('--timeout', type=float, default=60)
    p.add_argument('--quick', action='store_true', help='Canal plano; sem ruido, 10 e 20 dB; seed 42')
    args = p.parse_args()
    iq, fg, ref_fg = (a.resolve() for a in (args.iq_path,args.flowgraph,args.reference_flowgraph))
    if not all(a.is_file() for a in (iq,fg,ref_fg)):
        p.error('Ficheiro IQ ou flowgraph em falta. Gera o .py com F5 no GRC.')
    if iq.stat().st_size % 8 or iq.stat().st_size < 8*N_SAMPLES:
        p.error('Gravacao complex64 invalida ou demasiado curta.')
    if any(not math.isfinite(a) or abs(a)>100 for a in args.snr) or args.timeout<=0 or not math.isfinite(args.timeout) or args.freq<=0 or any(s<0 for s in args.seeds):
        p.error('Parametros numericos invalidos.')
    if any(len(set(v))!=len(v) for v in (args.snr,args.seeds,args.channels,args.equalizers)):
        p.error('Nao repitas parametros.')
    x = np.fromfile(iq, dtype=np.complex64, count=N_SAMPLES)
    windows = frame_windows(x)
    channels = ['plano'] if args.quick else args.channels
    snrs = [10.,20.] if args.quick else sorted(args.snr)
    seeds = [42] if args.quick else args.seeds
    out = iq.parent/f'benchmark_per_{dt.datetime.now():%Y%m%d_%H%M%S_%f}'
    out.mkdir()
    manifest = dict(iq=str(iq),iq_sha256=sha256(iq),flowgraph=str(fg),flowgraph_sha256=sha256(fg),
                    reference_flowgraph=str(ref_fg),reference_flowgraph_sha256=sha256(ref_fg),
                    n_samples=N_SAMPLES,n_tx=N_TX, freq_hz=args.freq,sample_rate_hz=20000000,
                    active_windows=windows,channels={},snr_db=snrs,seeds=seeds,equalizers=args.equalizers,
                    notes='Complex AWGN; SNR measured over TX windows after energy-normalized FIR. '
                    'No additional GNU Radio channel impairment. TX identities inferred from clean STA baseline and independent burst count. '
                    'Duplicates and unknown frames excluded from RX. Noise-free points are not plotted on finite SNR axis.')
    rows = []
    run_fields = ['channel','snr_db','seed','equalizer','signal_power','noise_power','snr_measured_db','tx','signal','crc_valid','rx_matched','duplicates','unknown','per_pct']
    total = len(channels)*(1+len(snrs)*len(seeds))*len(args.equalizers)
    print(f'Resultados: {out}\nTX: {N_TX} | Amostras: {N_SAMPLES} | Ensaios: {total}',flush=True)
    with tempfile.TemporaryDirectory(prefix='wifi_per_') as temp:
        temp_iq = Path(temp)/'input.bin'
        x.tofile(temp_iq)
        print('A verificar as identidades das tramas na referencia STA sem ruido...',flush=True)
        sig, frames = run_receiver(ref_fg,temp_iq,'STA',args.freq,out/'reference.log',args.timeout)
        reference = set(frames)
        if sig != N_TX or len(frames)!=N_TX or len(reference)!=N_TX:
            raise RuntimeError(f'Referencia nao validada: SIGNAL={sig}, CRC={len(frames)}, unicas={len(reference)}. Consulta reference.log/json.')
        print(f'Referencia validada: {len(reference)} tramas distintas.',flush=True)
        for channel in channels:
            y, active, power, h = channel_signal(x,windows,CHANNELS[channel])
            manifest['channels'][channel] = dict(taps=h,signal_power=power)
            (out/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
            for snr in [None]+snrs:
                for seed in (seeds[:1] if snr is None else seeds):
                    noisy, npower, measured = add_noise(y,active,power,snr,seed)
                    noisy.tofile(temp_iq)
                    label = 'clean' if snr is None else f'{snr:g}dB'
                    for eq in args.equalizers:
                        log = out/f'{channel}_{eq}_{label}_s{seed}.log'
                        signal, frames = run_receiver(fg,temp_iq,eq,args.freq,log,args.timeout)
                        valid, dup, unknown, per = score(frames,reference)
                        rows.append(dict(channel=channel,snr_db=snr,seed=seed,equalizer=eq,signal_power=power,
                                         noise_power=npower,snr_measured_db=measured,tx=N_TX,signal=signal,crc_valid=len(frames),
                                         rx_matched=valid,duplicates=dup,unknown=unknown,per_pct=per))
                        write_csv(out/'runs.csv',rows,run_fields)
                        print(f'[{len(rows)}/{total}] {channel} {eq} {label} seed={seed} | SIGNAL={signal} CRC={len(frames)} RX={valid}/{N_TX} PER={per:.2f}%',flush=True)
    groups = collections.defaultdict(list)
    for r in rows: groups[r['channel'],r['snr_db'],r['equalizer']].append(r)
    summary=[]
    for (ch,snr,eq),g in groups.items():
        tx=sum(r['tx'] for r in g); rx=sum(r['rx_matched'] for r in g)
        summary.append(dict(channel=ch,snr_db=snr,equalizer=eq,n_runs=len(g),tx=tx,rx_matched=rx,
                            per_pct=100*(tx-rx)/tx,per_sd_pct=statistics.stdev(r['per_pct'] for r in g) if len(g)>1 else None))
    write_csv(out/'summary.csv',summary,['channel','snr_db','equalizer','n_runs','tx','rx_matched','per_pct','per_sd_pct'])
    for ch in channels: plot(out/f'{ch}_per.svg',summary,ch)
    manifest['completed_runs']=len(rows)
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print(f'\nFicheiros guardados em: {out}',flush=True)


if __name__ == '__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--capture':
        _,_,fg,iq,eq,freq,n,result = sys.argv
        capture_worker(Path(fg),Path(iq),eq,int(freq),int(n),Path(result))
    else:
        try: main()
        except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as exc:
            sys.exit(f'ERRO: {exc}')
