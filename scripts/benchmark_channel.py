"""Varredura de ruido e multipercurso para os equalizadores WiFi.
Requer benchmark_equalizers.py na mesma pasta. Apenas biblioteca standard.
"""
import argparse
import collections
import datetime as dt
import itertools
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
import time
from xml.sax.saxutils import escape

from benchmark_equalizers import EQUALIZERS, RATES, MODS, parse_log, ratio, sha256, write_csv

LEVELS = [0, .01, .05, .1, .2, .3, .4, .5, .6, .7, .8, 1]
SEEDS = [42, 43, 44]
CHANNELS = {'plano': '1', 'multipercurso': '1,0,0,0.5'}
COLORS = dict(zip(EQUALIZERS, ['#2465a4', '#d08020', '#b94153', '#16816c']))
RUN_FIELDS = ['channel','taps','noise_voltage','noise_seed','equalizer','signal','crc_valid','crc_ratio_pct','wall_seconds','status','returncode','log']
RATE_FIELDS = ['channel','taps','noise_voltage','noise_seed','equalizer','encoding','rate_mbps','modulation','signal','crc_valid','crc_ratio_pct','status']
SUMMARY_FIELDS = ['channel','taps','noise_voltage','equalizer','n_expected','n_valid','n_no_signal','n_failed','signal_mean','signal_sd','crc_valid_mean','crc_valid_sd','crc_min','crc_max','crc_ratio_pooled_pct']
GOOD = {'ok', 'no_signal'}


def summarize(rows):
    groups = collections.defaultdict(list)
    for r in rows:
        groups[(r['channel'],r['noise_voltage'],r['equalizer'])].append(r)
    result = []
    for (channel, level, eq), group in groups.items():
        valid = [r for r in group if r['status'] in GOOD]
        sig = [r['signal'] for r in valid]
        crc = [r['crc_valid'] for r in valid]
        result.append(dict(channel=channel,taps=CHANNELS[channel],noise_voltage=level,equalizer=eq,
                           n_expected=len(group), n_valid=len(valid),
                           n_no_signal=sum(r['status']=='no_signal' for r in valid),
                           n_failed=len(group)-len(valid),
                           signal_mean=round(statistics.mean(sig),4) if sig else None,
                           signal_sd=round(statistics.stdev(sig),4) if len(sig)>1 else None,
                           crc_valid_mean=round(statistics.mean(crc),4) if crc else None,
                           crc_valid_sd=round(statistics.stdev(crc),4) if len(crc)>1 else None,
                           crc_min=min(crc) if crc else None,crc_max=max(crc) if crc else None,
                           crc_ratio_pooled_pct=ratio(sum(crc),sum(sig)) if sig else None))
    return result


def plot_svg(path, rows, channel, field, title, ymax=None):
    data=[r for r in rows if r['channel']==channel and r['n_valid']==r['n_expected']]
    if not data:
        return
    xmax=max(r['noise_voltage'] for r in data) or 1
    if ymax is None:
        vmax=max((r[field] or 0) for r in data)
        step=max(1,math.ceil(vmax/5))
        ymax=step*5
    x0,x1,y0,y1=80,785,350,68
    x=lambda v: x0+(x1-x0)*v/xmax
    y=lambda v: y0-(y0-y1)*v/ymax
    lines=['<svg xmlns="http://www.w3.org/2000/svg" width="850" height="440" viewBox="0 0 850 440">',
           '<rect width="850" height="440" fill="white"/>','<g font-family="Arial,sans-serif" fill="#172335">',
           f'<text x="425" y="28" font-size="19" text-anchor="middle" font-weight="bold">{escape(title)} — {channel}</text>',
           f'<text x="425" y="48" font-size="12" text-anchor="middle">Taps: {escape(CHANNELS[channel])}</text>']
    for i in range(6):
        v=ymax*i/5; yy=y(v); xx=x(xmax*i/5)
        lines.extend([f'<path d="M{x0} {yy} H{x1}" stroke="#dde3eb"/>',
                      f'<text x="70" y="{yy+4}" font-size="12" text-anchor="end">{v:g}</text>',
                      f'<text x="{xx}" y="370" font-size="12" text-anchor="middle">{xmax*i/5:.2g}</text>'])
    lines.append(f'<path d="M{x0} {y1} V{y0} H{x1}" fill="none" stroke="#172335"/>')
    for i,eq in enumerate(EQUALIZERS):
        points=sorted((r['noise_voltage'],r[field]) for r in data if r['equalizer']==eq)
        # Do not join across undefined ratio values.
        previous=None
        for nv,v in points:
            if v is None:
                previous=None; continue
            xx,yy=x(nv),y(v)
            if previous is not None:
                lines.append(f'<path d="M{previous[0]} {previous[1]} L{xx} {yy}" stroke="{COLORS[eq]}" stroke-width="2" fill="none"/>')
            lines.append(f'<circle cx="{xx}" cy="{yy}" r="3" fill="{COLORS[eq]}"/>')
            previous=(xx,yy)
        lx=235+i*100
        lines.append(f'<path d="M{lx} 410 h20" stroke="{COLORS[eq]}" stroke-width="3"/><text x="{lx+26}" y="414" font-size="13">{eq}</text>')
    lines.extend(['<text x="430" y="391" text-anchor="middle" font-size="13">Noise Voltage (amplitude configurada, não SNR em dB)</text>','</g></svg>'])
    path.write_text('\n'.join(lines),encoding='utf-8')


def main(argv=None):
    root=Path(__file__).resolve().parent.parent
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--iq-path',type=Path,default=root.parent/'dados'/'semana2_wifi_gerado.bin')
    p.add_argument('--flowgraph',type=Path,default=root/'grc'/'melhorias_equalizadores_offline.py')
    p.add_argument('--n-samples',type=int,default=200000)
    p.add_argument('--freq',type=int,default=5500000000)
    p.add_argument('--out-dir',type=Path)
    p.add_argument('--timeout',type=float,default=60)
    p.add_argument('--quick',action='store_true',help='Teste curto: 0, 0.01, 0.5; seed 42')
    args=p.parse_args(argv)
    iq,fg=args.iq_path.resolve(),args.flowgraph.resolve()
    if not iq.is_file() or not fg.is_file():
        p.error(f'Ficheiro em falta: IQ={iq} ou flowgraph={fg}.')
    if args.n_samples<=0 or args.freq<=0 or not math.isfinite(args.timeout) or args.timeout<=0:
        p.error('Parametros numericos invalidos.')
    size=iq.stat().st_size
    if size%8 or size<args.n_samples*8:
        p.error('Ficheiro complex64 demasiado curto ou tamanho invalido.')
    levels=[0,.01,.5] if args.quick else LEVELS
    seeds=[42] if args.quick else SEEDS
    try:
        help_result=subprocess.run([sys.executable,str(fg),'--help'],cwd=fg.parent,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=args.timeout,check=True)
    except (OSError,subprocess.SubprocessError) as exc:
        p.error(f'Falha no --help do flowgraph: {exc}')
    required=['--eq-name','--freq','--iq-path','--n-samples','--noise-voltage','--noise-seed','--taps-text']
    if any(flag.encode() not in help_result.stdout for flag in required):
        p.error('Flowgraph sem todos os parametros. Regenera com F5.')
    parent=args.out_dir.resolve() if args.out_dir else iq.parent
    out=parent/f'benchmark_channel_{dt.datetime.now():%Y%m%d_%H%M%S_%f}'
    out.mkdir(parents=True,exist_ok=False)
    manifest=dict(iq_path=str(iq),iq_bytes=size,iq_sha256=sha256(iq),flowgraph=str(fg),flowgraph_sha256=sha256(fg),
                  n_samples=args.n_samples,freq_hz=args.freq,sample_rate_hz_assumed=20000000,
                  levels=levels,seeds=seeds,channels=CHANNELS,equalizers=EQUALIZERS,quick=args.quick,
                  python=sys.executable,started=dt.datetime.now().isoformat(),
                  notes='Zero noise: one run per channel/equalizer. Absolute noise voltage, not SNR. CRC/SIGNAL is not PER. Channel taps not energy-normalized. Zero-SIGNAL runs included only after a successful flat/no-noise baseline for that equalizer; inspect logs if unexpected.')
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    plan=[(channel,taps,nv,seed,eq) for channel,taps in CHANNELS.items() for nv in levels for seed in (seeds[:1] if nv==0 else seeds) for eq in EQUALIZERS]
    rows,rates=[],[]; baseline=set()
    print(f'IQ: {iq}\nResultados: {out}\nEnsaios: {len(plan)}',flush=True)
    for i,(channel,taps,nv,seed,eq) in enumerate(plan,1):
        log=out/f'{channel}_{eq}_n{nv:g}_s{seed}.log'
        cmd=[sys.executable,'-u',str(fg),'--eq-name',eq,'--freq',str(args.freq),'--iq-path',str(iq),'--n-samples',str(args.n_samples),'--noise-voltage',str(nv),'--noise-seed',str(seed),'--taps-text',taps]
        t0=time.perf_counter(); code=None; status='ok'
        with log.open('wb') as f:
            try:
                cp=subprocess.run(cmd,cwd=fg.parent,stdout=f,stderr=subprocess.STDOUT,timeout=args.timeout,check=False)
                code=cp.returncode
                if code: status='error'
            except subprocess.TimeoutExpired: status='timeout'
            except OSError as exc:
                f.write(str(exc).encode('utf-8',errors='replace')); status='launch_error'
        c=parse_log(log)
        sig=sum(v for (k,_),v in c.items() if k=='frame_equalizer')
        crc=sum(v for (k,_),v in c.items() if k=='decode_mac')
        if status=='ok':
            if crc>sig or any(e not in range(8) for _,e in c) or any(c['decode_mac',e]>c['frame_equalizer',e] for e in range(8)):
                status='check_logs'
            elif sig==0:
                status='no_signal' if eq in baseline else 'check_logs'
        if channel=='plano' and nv==0 and status=='ok' and crc>0:
            baseline.add(eq)
        row=dict(channel=channel,taps=taps,noise_voltage=nv,noise_seed=seed,equalizer=eq,signal=sig,crc_valid=crc,
                 crc_ratio_pct=ratio(crc,sig) if status in GOOD else None,wall_seconds=round(time.perf_counter()-t0,3),status=status,returncode=code,log=log.name)
        rows.append(row)
        for e in range(8):
            a,b=c['frame_equalizer',e],c['decode_mac',e]
            rates.append(dict(channel=channel,taps=taps,noise_voltage=nv,noise_seed=seed,equalizer=eq,encoding=e,rate_mbps=RATES[e],modulation=MODS[e],signal=a,crc_valid=b,crc_ratio_pct=ratio(b,a) if status in GOOD else None,status=status))
        write_csv(out/'runs.csv',rows,RUN_FIELDS)
        write_csv(out/'by_rate.csv',rates,RATE_FIELDS)
        pct=f"{row['crc_ratio_pct']:.2f}%" if row['crc_ratio_pct'] is not None else 'N/A'
        print(f'[{i}/{len(plan)}] {channel:13} {eq:4} ruido={nv:g} seed={seed} | SIGNAL={sig} CRC={crc} ratio={pct} | {status}',flush=True)
        if status not in GOOD or (channel=='plano' and nv==0 and eq not in baseline):
            print(f'Ensaio invalido; consulta {log}. Varredura interrompida.',file=sys.stderr,flush=True)
            break
    summary=summarize(rows)
    write_csv(out/'summary.csv',summary,SUMMARY_FIELDS)
    for ch in CHANNELS:
        plot_svg(out/f'{ch}_crc.svg',summary,ch,'crc_valid_mean','Média de tramas CRC válidas')
        plot_svg(out/f'{ch}_ratio.svg',summary,ch,'crc_ratio_pooled_pct','Validação CRC / SIGNAL (%)',100)
    manifest['completed_runs']=len(rows);manifest['planned_runs']=len(plan);manifest['finished']=dt.datetime.now().isoformat()
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print(f'\nResultados: {out}',flush=True)
    return int(len(rows)!=len(plan) or any(r['status'] not in GOOD for r in rows) or len(baseline)!=len(EQUALIZERS))


if __name__=='__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('\nInterrompido. Os CSV runs e by_rate contêm os ensaios terminados.',file=sys.stderr)
        sys.exit(130)
