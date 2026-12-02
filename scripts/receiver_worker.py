"""Run the generated GNU Radio top block with a cooperative stdin stop command."""
import argparse
import importlib.util
import inspect
from pathlib import Path
import sys


def main():
    # Match the GUI decoder even on Windows with redirected stdout.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--flowgraph', type=Path, required=True)
    p.add_argument('--freq', type=int, required=True)
    p.add_argument('--rx-gain', type=int, required=True)
    p.add_argument('--pcap-path', type=Path, required=True)
    p.add_argument('--equalizer', choices=('LS','LMS','COMB','STA'), default='LS')
    args = p.parse_args()
    graph = args.flowgraph.resolve()
    sys.path.insert(0, str(graph.parent))
    spec = importlib.util.spec_from_file_location('generated_receiver', graph)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = getattr(module, 'melhorias_pluto_monitor')
    kwargs = dict(freq=args.freq, rx_gain=args.rx_gain, pcap_path=str(args.pcap_path.resolve()))
    if 'eq_name' in inspect.signature(cls).parameters:
        kwargs['eq_name'] = args.equalizer
    elif args.equalizer != 'LS':
        raise RuntimeError('Gera novamente o GRC com o Parameter eq_name antes de selecionar outro equalizador.')
    print(f'[MONITOR] Frequência: {args.freq} Hz; ganho: {args.rx_gain} dB; equalizador: {args.equalizer}', flush=True)
    tb = cls(**kwargs)
    try:
        tb.start()
        print('\n[MONITOR] Recetor iniciado.', flush=True)
        # GUI owns stdin. EOF also stops the receiver if the parent exits.
        for line in sys.stdin:
            if line.strip() == 'STOP':
                break
    except KeyboardInterrupt:
        pass
    finally:
        tb.stop()
        tb.wait()
        print('\n[MONITOR] Recetor terminado.', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
