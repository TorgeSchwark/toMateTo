#!/usr/bin/env python3
"""Fortschrittsanzeige fuer eine laufende (oder fertige) Datenerzeugung.

    python3 gen_progress.py [NAME] [--once]

Liest nur gen_<NAME>.log: Man kann sie jederzeit starten und mit Strg+C
beenden, die Erzeugung merkt davon nichts. Ohne NAME: die zuletzt
beschriebene gen_*.log.
"""

import collections
import datetime
import os
import pathlib
import re
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
PROGRESS = re.compile(rb'\((\d+)/(\d+)\)\s+([\d.]+)ms/item')
WINDOW_SECONDS = 600     # die Geschwindigkeit der letzten 10 Minuten zaehlt


def last_progress(log):
    """(fertig, Ziel, Stellungen je Sekunde laut Log) oder None."""
    with open(log, 'rb') as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - 4000))
        found = PROGRESS.findall(f.read())
    if not found:
        return None
    done, total, ms = found[-1]
    return int(done), int(total), 1000.0 / max(float(ms), 1e-6)


def is_running(name):
    wanted = [b'--name', name.encode()]
    for entry in pathlib.Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            words = (entry / 'cmdline').read_bytes().split(b'\0')
        except OSError:
            continue
        if words[0].endswith(b'full_cycle') and wanted[0] in words and words[words.index(wanted[0]) + 1] == wanted[1]:
            return True
    return False


def number(n):
    return f'{n:,.0f}'.replace(',', '.')


def span(seconds):
    minutes = int(seconds // 60)
    return f'{minutes // 60} h {minutes % 60:02d} min' if minutes >= 60 else f'{minutes} min'


def clock(seconds_from_now):
    now = datetime.datetime.now()
    then = now + datetime.timedelta(seconds=seconds_from_now)
    days = (then.date() - now.date()).days
    day = {0: 'heute', 1: 'morgen', 2: 'übermorgen'}.get(days, then.strftime('am %d.%m.'))
    return f'{day} gegen {then:%H:%M} Uhr'


def lines(name, log, samples):
    state = last_progress(log)
    if state is None:
        return [f'{name}: noch kein Fortschritt im Log ({log.name})', '']
    done, total, rate = state
    now = time.monotonic()
    samples.append((now, done))
    while len(samples) > 2 and now - samples[0][0] > WINDOW_SECONDS:
        samples.popleft()
    first_time, first_done = samples[0]
    if now - first_time >= 60 and done > first_done:       # selbst gemessen ist aktueller
        rate = (done - first_done) / (now - first_time)
    share = done / total if total else 1.0
    width = 40
    bar = '█' * int(share * width) + '░' * (width - int(share * width))
    first = f'{name}  [{bar}]  {100 * share:5.1f} %'
    if done >= total:
        return [first, f'fertig: {number(done)} Stellungen']
    if not is_running(name):
        return [first, f'{number(done)} von {number(total)} – DIE ERZEUGUNG LÄUFT NICHT. '
                       f'Fortsetzen: ./gen_resume.sh {name} {total} 8 12']
    remaining = (total - done) / max(rate, 1e-6)
    return [first, f'{number(done)} von {number(total)} · {number(rate)}/s · noch etwa {span(remaining)} · '
                   f'fertig {clock(remaining)}']


def main():
    names = [a for a in sys.argv[1:] if not a.startswith('--')]
    once = '--once' in sys.argv
    if names:
        name = names[0]
    else:
        logs = sorted(HERE.glob('gen_*.log'), key=lambda p: p.stat().st_mtime)
        if not logs:
            sys.exit('keine gen_*.log gefunden')
        name = logs[-1].stem[len('gen_'):]
    log = HERE / f'gen_{name}.log'
    if not log.exists():
        sys.exit(f'{log} gibt es nicht')
    samples = collections.deque()
    if once:
        print('\n'.join(lines(name, log, samples)))
        return
    print('Anzeige beenden mit Strg+C (die Erzeugung läuft weiter).')
    shown = False
    try:
        while True:
            text = lines(name, log, samples)
            if shown:
                sys.stdout.write('\x1b[2A')                 # zwei Zeilen zurueck und neu schreiben
            sys.stdout.write(''.join(f'\x1b[2K{line}\n' for line in text))
            sys.stdout.flush()
            shown = True
            time.sleep(5)
    except KeyboardInterrupt:
        print()


if __name__ == '__main__':
    main()
