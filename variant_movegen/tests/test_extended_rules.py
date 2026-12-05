#!/usr/bin/env python3
"""Gegenprobe fuer den Zuggenerator, besonders fuer die erweiterten Regeln.

    python3 test_extended_rules.py PFAD/vmg_cli [--games 600] [--seed 1]

Hier stehen die Regeln ein zweites Mal, absichtlich einfach und unabhaengig
vom C++-Code direkt aus der Beschreibung umgesetzt. Auf zufaelligen Brettern
mit zufaelligen Figuren (auch Sperr- und Abwehrfeldern, Verwandlungen - auch
"beliebig" -, eigene Figuren schlagen) werden zufaellige Partien gespielt, und in JEDER Stellung muessen
beide Umsetzungen dieselben erlaubten Zuege, dieselben Koenige im Schach und
dasselbe Spielende liefern.

--mutate NAME baut absichtlich einen Fehler in die Python-Seite ein. Dann
MUESSEN Abweichungen auftreten - so prueft sich der Test selbst.
"""

import argparse
import json
import random
import subprocess
import sys

DIRS = [(0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1)]
NORMAL, DOUBLE, EN_PASSANT, CASTLE, EVOLVE = 0, 1, 2, 3, 4
NEVER, OPTIONAL, FORCED = 0, 1, 2
ANY = -2  # beim Zug gewaehlt
MUTATE = set()


# ---------------------------------------------------------------- Regeln

class Game:
    def __init__(self, width, height, castle_step, types, start):
        self.w, self.h, self.step, self.types, self.start = width, height, castle_step, types, start

    def on(self, x, y):
        return 0 <= x < self.w and 0 <= y < self.h

    def protocol(self):
        words = ['variant', self.w, self.h, self.step, len(self.types)]
        for t in self.types:
            words += ['type', t['royal'], t['partner'], t['pawn'], t['double'], t['ep'], t['promo']]
            words += [s[0] for s in t['slides']] + [s[1] for s in t['slides']]
            words.append(len(t['jumps']))
            for j in t['jumps']:
                words += list(j)
        words += ['start', len(self.start)]
        for s in self.start:
            words += list(s)
        extended = [(i, t) for i, t in enumerate(self.types)
                    if t['own'] or t['on_capture'][0] or t['on_move'][0] or t['blocks']]
        warding = [(i, t) for i, t in enumerate(self.types) if t['wards']]
        if extended:
            words += ['extend', len(extended)]
            for i, t in extended:
                words += [i, t['own'], *t['on_capture'], *t['on_move'], len(t['blocks'])]
                for offset in t['blocks']:
                    words += list(offset)
        if warding:
            words += ['ward', len(warding)]
            for i, t in warding:
                words += [i, len(t['wards'])]
                for offset in t['wards']:
                    words += list(offset)
        evolving = [(i, t) for i, t in enumerate(self.types) if t['evolve'][0]]
        if evolving:
            words += ['evolve', len(evolving)]
            for i, t in evolving:
                words += [i, t['evolve'][1]]
        return ' '.join(str(int(w)) if not isinstance(w, str) else w for w in words)

    def initial(self):
        board = {}
        for kind, x, y in self.start:
            board[y * self.w + x] = (kind, 0, False)
            board[(self.h - 1 - y) * self.w + x] = (kind, 1, False)
        return board, 0, None                       # Brett, am Zug, (en-passant-Feld, Opfer)

    # -- Sperrfelder
    def zone(self, board, sq):
        kind, colour, _ = board[sq]
        forward = 1 if colour == 0 else -1
        out = set()
        for dx, dy in self.types[kind]['blocks']:
            x, y = sq % self.w + dx, sq // self.w + dy * forward
            if self.on(x, y):
                out.add(y * self.w + x)
        return out

    def ward_zone(self, board, sq):
        kind, colour, _ = board[sq]
        forward = 1 if colour == 0 else -1
        out = set()
        for dx, dy in self.types[kind]['wards']:
            x, y = sq % self.w + dx, sq // self.w + dy * forward
            if self.on(x, y):
                out.add(y * self.w + x)
        return out

    # leer und von einer GEGNERISCHEN Figur abgewehrt
    def walled(self, board, sq, mover, also=None):
        if sq in board or 'ignore-wards' in MUTATE:
            return False
        colour = board[mover][1]
        return any(self.types[board[other][0]]['wards'] and sq in self.ward_zone(board, other)
                   and (board[other][1] != colour or 'own-wards' in MUTATE)
                   for other in board if other != mover and other != also)

    # wie walled, aber auch fuer Felder, die beim Rochieren gerade frei werden
    def walled_for(self, board, sq, mover, also):
        if 'ignore-wards' in MUTATE:
            return False
        colour = board[mover][1]
        return any(self.types[board[other][0]]['wards'] and sq in self.ward_zone(board, other)
                   and (board[other][1] != colour or 'own-wards' in MUTATE)
                   for other in board if other != mover and other != also)

    # leer und im Sperrfeld irgendeiner anderen Figur
    def blocked(self, board, sq, mover, also=None, vacated=False):
        if 'ignore-blocks' in MUTATE or (sq in board and not vacated and 'protect-occupied' not in MUTATE):
            return False
        return any(sq in self.zone(board, other) for other in board
                   if other != mover and other != also and self.types[board[other][0]]['blocks'])

    # dorthin darf niemand, und dort endet die Linie
    def solid(self, board, sq, mover, also=None):
        return self.blocked(board, sq, mover, also) or self.walled(board, sq, mover, also)

    # -- wohin eine Figur von ihrem Feld aus schlagen koennte (ohne Sperrfelder)
    def reach_to_capture(self, board, sq):
        kind, colour, _ = board[sq]
        t = self.types[kind]
        forward = 1 if colour == 0 else -1
        out = set()
        for d, (dx, dy) in enumerate(DIRS):
            for k in range(1, t['slides'][d][1] + 1):
                x, y = sq % self.w + k * dx, sq // self.w + k * dy * forward
                if not self.on(x, y) or self.solid(board, y * self.w + x, sq):
                    break
                out.add(y * self.w + x)
                if y * self.w + x in board:
                    break
        for dx, dy, _, capture in t['jumps']:
            x, y = sq % self.w + dx, sq // self.w + dy * forward
            if capture and self.on(x, y) and not self.solid(board, y * self.w + x, sq):
                out.add(y * self.w + x)
        return out

    def attacked(self, board, sq, by):
        return any(piece[1] == by and sq in self.reach_to_capture(board, at)
                   for at, piece in board.items())

    def royals_in_check(self, board, colour=None):
        return sorted(sq for sq, (kind, c, _) in board.items()
                      if self.types[kind]['royal'] and (colour is None or c == colour)
                      and self.attacked(board, sq, 1 - c))

    # -- "beliebig": nie Koenig, Bauer, sie selbst oder etwas, das ueber seine
    # Verwandlungen wieder zu einer "beliebig"-Figur fuehrt
    def chooser(self, kind):
        t = self.types[kind]
        return any(when != NEVER and to == ANY for when, to in (t['on_capture'], t['on_move'], t['evolve']))

    def leads_to_chooser(self, kind, seen=()):
        if self.chooser(kind):
            return True
        t = self.types[kind]
        return any(when != NEVER and to >= 0 and to not in seen and self.leads_to_chooser(to, (*seen, kind))
                   for when, to in (t['on_capture'], t['on_move'], t['evolve']))

    def targets_of(self, kind, to):
        if to != ANY:
            return [to]
        return [j for j, other in enumerate(self.types)
                if j != kind and not other['royal'] and not other['pawn'] and not self.leads_to_chooser(j)]

    # -- als was die Figur ankommen darf
    def arrivals(self, kind, colour, to, capture):
        t = self.types[kind]
        last = self.h - 1 if colour == 0 else 0
        targets = [i for i, other in enumerate(self.types) if not other['royal'] and not other['pawn']]
        if t['pawn'] and t['promo'] and to // self.w == last and targets:
            return targets
        capture_when, capture_to = t['on_capture']
        move_when, move_to = t['on_move']
        if capture and capture_when == FORCED and 'forced-optional' not in MUTATE:
            return sorted(set(self.targets_of(kind, capture_to)))
        results = []
        if move_when != FORCED:
            results.append(-1)
        if move_when != NEVER:
            results += self.targets_of(kind, move_to)
        if capture and capture_when != NEVER:
            results += self.targets_of(kind, capture_to)
        return sorted(set(results))

    def pseudo(self, board, side, passant, sq):
        kind, colour, moved = board[sq]
        t = self.types[kind]
        forward = 1 if colour == 0 else -1
        x, y = sq % self.w, sq // self.w

        def takeable(target):
            other_kind, other_colour, _ = board[target]
            if other_colour != colour:
                return True
            return bool(t['own']) and not self.types[other_kind]['royal'] and 'no-own-capture' not in MUTATE

        doubles = set()
        if t['pawn'] and t['double'] and not moved:
            for sx in (-1, 0, 1):
                d = DIRS.index((sx, 1))
                step = t['slides'][d][0] >= 1 or any(j[0] == sx and j[1] == 1 and j[2] for j in t['jumps'])
                mx, my, nx, ny = x + sx, y + forward, x + 2 * sx, y + 2 * forward
                if step and self.on(mx, my) and self.on(nx, ny) and my * self.w + mx not in board \
                        and ny * self.w + nx not in board and not self.solid(board, my * self.w + mx, sq) \
                        and not self.solid(board, ny * self.w + nx, sq):
                    doubles.add(ny * self.w + nx)

        normal, passing = set(), set()
        ep_square = passant[0] if passant else None
        for d, (dx, dy) in enumerate(DIRS):
            move_range, capture_range = t['slides'][d]
            for k in range(1, max(move_range, capture_range) + 1):
                nx, ny = x + k * dx, y + k * dy * forward
                if not self.on(nx, ny):
                    break
                to = ny * self.w + nx
                if self.solid(board, to, sq):
                    break
                if to not in board:
                    if k <= move_range:
                        normal.add(to)
                    if k <= capture_range and to == ep_square:
                        passing.add(to)
                    continue
                if k <= capture_range and takeable(to):
                    normal.add(to)
                break
        for dx, dy, may_move, may_capture in t['jumps']:
            nx, ny = x + dx, y + dy * forward
            if not self.on(nx, ny):
                continue
            to = ny * self.w + nx
            if self.solid(board, to, sq):
                continue
            if to not in board:
                if may_move:
                    normal.add(to)
                if may_capture and to == ep_square:
                    passing.add(to)
            elif may_capture and takeable(to):
                normal.add(to)

        moves = []
        if t['evolve'][0] and 'no-evolve' not in MUTATE:
            moves += [(sq, sq, target, EVOLVE, -1, -1) for target in sorted(set(self.targets_of(kind, t['evolve'][1])))]
        for to, how in [(to, DOUBLE) for to in doubles] + [(to, NORMAL) for to in normal - doubles]:
            if True:
                for result in self.arrivals(kind, colour, to, to in board):
                    moves.append((sq, to, result, how, -1, -1))
        if passing and t['pawn'] and t['ep']:
            to = ep_square
            victim = passant[1]
            if victim in board and board[victim][1] != colour and not self.solid(board, to, sq):
                for result in self.arrivals(kind, colour, to, True):
                    moves.append((sq, to, result, EN_PASSANT, -1, -1))
        if t['royal'] and not moved:
            for d in (-1, 1):
                rx = x + d
                while 0 <= rx < self.w and y * self.w + rx not in board:
                    rx += d
                if not 0 <= rx < self.w:
                    continue
                partner = y * self.w + rx
                p_kind, p_colour, p_moved = board[partner]
                if p_colour != colour or p_moved or not self.types[p_kind]['partner'] or abs(rx - x) < self.step:
                    continue
                if any(self.attacked(board, y * self.w + x + k * d, 1 - colour) for k in range(0, self.step + 1)):
                    continue
                to = y * self.w + x + self.step * d
                partner_to = to - d
                # Weg und Zielfelder muessen offen sein; Koenig und Partner zaehlen nicht mit
                if any(self.blocked(board, at, sq, partner, vacated=True) or self.walled_for(board, at, sq, partner)
                       for at in [to, partner_to] + [y * self.w + s for s in range(x + d, rx, d)]):
                    continue
                moves.append((sq, to, -1, CASTLE, partner, partner_to))
        return moves

    def apply(self, board, side, passant, move):
        source, to, result, how, partner, partner_to = move
        board = dict(board)
        kind, colour, _ = board.pop(source)
        if how == EVOLVE:
            board[source] = (result, colour, True)
            return board, 1 - side, None
        if how == EN_PASSANT:
            del board[passant[1]]
        if how == CASTLE:
            p_kind, p_colour, _ = board.pop(partner)
            board[partner_to] = (p_kind, p_colour, True)
        board[to] = (result if result >= 0 else kind, colour, True)
        new_passant = None
        if how == DOUBLE and result < 0:
            new_passant = (((source // self.w + to // self.w) // 2) * self.w + (source % self.w + to % self.w) // 2, to)
        return board, 1 - side, new_passant

    def legal(self, board, side, passant):
        moves = []
        for sq, piece in board.items():
            if piece[1] != side:
                continue
            for move in self.pseudo(board, side, passant, sq):
                after = self.apply(board, side, passant, move)[0]
                if not self.royals_in_check(after, side):
                    moves.append(move)
        return moves


def circle(game):
    """Fuehrt irgendeine Kette von Verwandlungen im Kreis?"""
    def edges(i):
        t = game.types[i]
        return [j for when, to in (t['on_capture'], t['on_move'], t['evolve']) if when != NEVER for j in game.targets_of(i, to)]

    state = {}

    def walk(i):
        state[i] = 1
        for j in edges(i):
            if state.get(j) == 1 or (j not in state and walk(j)):
                return True
        state[i] = 2
        return False

    return any(i not in state and walk(i) for i in range(len(game.types)))


# ---------------------------------------------------------------- Zufallsspiele

def random_game(rng):
    if rng.random() < 0.03:   # grosse Bretter bis 20x20 (selten: die Python-Regeln sind langsam)
        w, h = rng.randint(17, 20), rng.randint(17, 20)
    else:
        w, h = rng.randint(4, 8), rng.randint(4, 8)
    count = rng.randint(3, 6)
    types = []
    for i in range(count):
        royal = i == 0 and rng.random() < 0.85
        pawn = not royal and rng.random() < 0.3
        slides = [[0, 0] for _ in range(8)]
        for d in range(8):
            if rng.random() < (0.55 if royal else 0.3):
                reach = 1 if royal else rng.choice([1, 1, 2, 3, 15])
                how = rng.random()
                slides[d] = [reach if how < 0.85 else 0, reach if how > 0.15 else 0]
        if pawn:
            slides[0] = [1, 0]
            slides[1] = slides[7] = [0, 1]
        jumps = {}
        for _ in range(rng.choice([0, 0, 1, 2, 4])):
            dx, dy = rng.randint(-2, 2), rng.randint(-2, 2)
            if (dx, dy) != (0, 0):
                jumps[(dx, dy)] = (dx, dy, *rng.choice([(1, 1), (1, 1), (1, 0), (0, 1)]))
        partner = not royal and not pawn and rng.random() < 0.3
        types.append({'royal': int(royal), 'partner': int(partner), 'pawn': int(pawn),
                      'double': int(pawn and rng.random() < 0.8), 'ep': int(pawn and rng.random() < 0.8),
                      'promo': int(pawn and rng.random() < 0.7), 'slides': slides, 'jumps': list(jumps.values()),
                      'own': 0, 'on_capture': (NEVER, -1), 'on_move': (NEVER, -1), 'blocks': [], 'wards': [], 'evolve': (NEVER, -1)})
    if not any(not t['royal'] and not t['pawn'] for t in types):
        for t in types:
            t['promo'] = 0
    for i, t in enumerate(types):
        if rng.random() < 0.3:
            t['own'] = 1
        # Ziele nur mit hoeherer Nummer: so fuehrt nie eine Verwandlung zurueck
        later = [j for j in range(i + 1, count) if not types[j]['royal']]
        if not t['royal'] and later:
            if rng.random() < 0.35:
                t['on_capture'] = (rng.choice([OPTIONAL, FORCED]), rng.choice(later))
            if rng.random() < 0.25:
                t['on_move'] = (rng.choice([OPTIONAL, FORCED]), rng.choice(later))
            if rng.random() < 0.25:
                t['evolve'] = (OPTIONAL, rng.choice(later))
        if rng.random() < 0.25:
            near = [(dx, dy) for dx in range(-2, 3) for dy in range(-2, 3) if (dx, dy) != (0, 0)]
            ring = [(dx, dy) for dx, dy in near if max(abs(dx), abs(dy)) == 1]
            t['blocks'] = ring if rng.random() < 0.4 else rng.sample(near, rng.randint(1, 6))
        if rng.random() < 0.25:
            near = [(dx, dy) for dx in range(-3, 4) for dy in range(-3, 4) if (dx, dy) != (0, 0)]
            t['wards'] = rng.sample(near, rng.randint(1, 10))
    # "beliebig" erst jetzt, mit allen festen Verwandlungen: nur wo es etwas zu
    # waehlen gibt und nichts im Kreis fuehrt
    game = Game(w, h, 2, types, [])
    for i, t in enumerate(types):
        if t['royal'] or rng.random() >= 0.15:
            continue
        key = rng.choice(['on_move', 'on_move', 'on_capture', 'evolve'])
        before = t[key]
        t[key] = (OPTIONAL if key == 'evolve' else rng.choice([OPTIONAL, FORCED]), ANY)
        choosers = [j for j in range(count) if game.chooser(j)]
        if any(not game.targets_of(j, ANY) for j in choosers) or circle(game):
            t[key] = before
    start, used = [], set()
    for _ in range(100):
        if len(start) >= rng.randint(4, 2 * w):
            break
        x, y = rng.randrange(w), rng.randrange(max(1, h // 2 - 1))
        kind = rng.randrange(count)
        mirrored = (x, h - 1 - y)
        if (x, y) in used or mirrored in used or y == h - 1 - y:
            continue
        if types[kind]['royal'] and sum(1 for s in start if types[s[0]]['royal']) >= 1:
            continue
        used |= {(x, y), mirrored}
        start.append((kind, x, y))
    if types[0]['royal'] and not any(s[0] == 0 for s in start):
        for y in range(h // 2):
            free = [x for x in range(w) if (x, y) not in used]
            if free:
                x = rng.choice(free)
                used |= {(x, y), (x, h - 1 - y)}
                start.append((0, x, y))
                break
    return Game(w, h, 2, types, start)


# ---------------------------------------------------------------- Vergleich

def ask(binary, request):
    done = subprocess.run([binary], input=request + ' go\n', capture_output=True, text=True, timeout=60)
    answer = json.loads(done.stdout)
    if not answer.get('ok'):
        raise AssertionError(f'vmg_cli: {answer.get("error")}\n{request}')
    return answer


def play(binary, game, rng, max_plies, seen):
    board, side, passant = game.initial()
    history = []
    for ply in range(max_plies + 1):
        request = game.protocol() + f' history {len(history)} ' + ' '.join(
            f'{m[0]} {m[1]} {m[2]} {m[3]}' for m in history)
        answer = ask(binary, request)
        expected = game.legal(board, side, passant)
        got = sorted(tuple(m) for m in answer['legal'])
        wanted = sorted(set(expected))
        check_squares = game.royals_in_check(board)
        in_check = bool(game.royals_in_check(board, side))
        if wanted:
            status = 'ongoing'
        elif not any(p[1] == side for p in board.values()):
            status = 'no_pieces'
        else:
            status = 'checkmate' if in_check else 'stalemate'
        cells = [None if sq not in board else [board[sq][0], board[sq][1], int(board[sq][2])]
                 for sq in range(game.w * game.h)]
        problems = []
        if got != wanted:
            problems.append(f'moves differ: only C++ {sorted(set(got) - set(wanted))}, '
                            f'only Python {sorted(set(wanted) - set(got))}')
        if len(got) != len(set(got)):
            problems.append('C++ lists a move twice')
        if answer['cells'] != cells:
            problems.append('boards differ')
        if sorted(answer['royals_in_check']) != check_squares:
            problems.append(f'kings in check differ: {answer["royals_in_check"]} / {check_squares}')
        if answer['status'] != status:
            problems.append(f'status differs: {answer["status"]} / {status}')
        zones = {str(sq): sorted(game.zone(board, sq)) for sq in board if game.zone(board, sq)}
        if {k: sorted(v) for k, v in answer['zones'].items()} != zones:
            problems.append('blocked squares shown differ')
        wards = {str(sq): sorted(game.ward_zone(board, sq)) for sq in board if game.ward_zone(board, sq)}
        if {k: sorted(v) for k, v in answer['wards'].items()} != wards:
            problems.append('defence squares shown differ')
        for sq in board:                          # leere zugemachte Felder sind nie bedroht
            if any(game.solid(board, to, sq) for to in answer['attacks'].get(str(sq), [])):
                problems.append(f'attack display of {sq} contains a closed square')
                break
        if problems:
            return f'ply {ply}: ' + '; '.join(problems) + f'\n{request}'

        # was kam alles vor? (damit der Test nicht nur Gewoehnliches prueft)
        seen['positions'] += 1
        for m in wanted:
            kind = board[m[0]][0]
            t = game.types[kind]
            target = None if m[3] == EVOLVE else board.get(m[1])
            if m[3] == EVOLVE:
                seen['evolutions offered'] += 1
                continue
            if target and target[1] == side:
                seen['own captures offered'] += 1
            if m[2] >= 0 and not (t['pawn'] and t['promo'] and m[1] // game.w in (0, game.h - 1)):
                seen['transformations on capture offered' if target or m[3] == EN_PASSANT
                     else 'transformations on a quiet move offered'] += 1
            if m[3] == CASTLE:
                seen['castlings offered'] += 1
            if m[3] == EN_PASSANT:
                seen['en passant offered'] += 1
        if any(t['wards'] for t in game.types):
            saved = set(MUTATE)
            MUTATE.add('ignore-wards')
            if sorted(set(game.legal(board, side, passant))) != wanted:
                seen['positions where defence squares change the legal moves'] += 1
            MUTATE.clear()
            MUTATE.update(saved)
        if any(game.chooser(board[m[0]][0]) and m[2] >= 0 for m in wanted):
            seen['positions with a free-choice transformation'] += 1
        if any(t['wards'] and board[m[1]][1] != side
               for m in wanted if m[1] in board for t in [game.types[board[m[0]][0]]]):
            seen['positions where a defender captures'] += 1
        if any(t['blocks'] for t in game.types):
            blockers = {sq for sq in board if game.types[board[sq][0]]['blocks']}
            if blockers:
                saved = set(MUTATE)
                MUTATE.add('ignore-blocks')
                if sorted(set(game.legal(board, side, passant))) != wanted:
                    seen['positions where closed squares change the legal moves'] += 1
                MUTATE.clear()
                MUTATE.update(saved)
        if not wanted:
            seen['games ending in ' + status] += 1
            return None
        if ply == max_plies:
            return None
        # Schlaege und Besonderheiten etwas oefter waehlen
        weights = [4 if (m[3] != EVOLVE and m[1] in board or m[2] >= 0 or m[3] != NORMAL) else 1 for m in wanted]
        move = rng.choices(wanted, weights)[0]
        history.append(move)
        board, side, passant = game.apply(board, side, passant, move)
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('binary')
    ap.add_argument('--games', type=int, default=600)
    ap.add_argument('--plies', type=int, default=50)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--mutate', action='append', default=[],
                    choices=['no-evolve', 'ignore-blocks', 'ignore-wards', 'own-wards', 'protect-occupied', 'forced-optional',
                             'no-own-capture'])
    args = ap.parse_args()
    MUTATE.update(args.mutate)
    seen = __import__('collections').Counter()
    failures, played, skipped = [], 0, 0
    number = 0
    while played < args.games and number < args.games * 3:
        number += 1
        rng = random.Random(args.seed * 100003 + number)
        game = random_game(rng)
        start = game.initial()
        # nur Spiele, deren Anfang erlaubt ist (kein Schach, Weiss kann ziehen)
        if not game.start or game.royals_in_check(start[0]) or not game.legal(*start):
            skipped += 1
            continue
        played += 1
        problem = play(args.binary, game, rng, args.plies, seen)
        if problem:
            failures.append(f'game {number}: {problem}')
            if len(failures) >= 5:
                break
    print(f'{played} random games ({skipped} start positions skipped), {seen.pop("positions", 0)} positions compared')
    for key, value in sorted(seen.items()):
        print(f'  {key}: {value}')
    for failure in failures:
        print('FAIL', failure[:1500])
    print(f'{len(failures)} failing games')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
