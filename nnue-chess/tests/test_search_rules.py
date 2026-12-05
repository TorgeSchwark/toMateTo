#!/usr/bin/env python3
"""Does the search know the drawing rules? Talks UCI to a built nnue_uci.

  python3 tests/test_search_rules.py PATH/TO/nnue_uci --net-buckets "..."
"""
import subprocess
import sys


def ask(command, position, depth=9):
    script = f'uci\nucinewgame\n{position}\ngo depth {depth}\nquit\n'
    out = subprocess.run(command, input=script, capture_output=True, text=True, timeout=300).stdout
    info = [line.split() for line in out.split('\n') if line.startswith('info depth')]
    best = [line.split()[1] for line in out.split('\n') if line.startswith('bestmove')][-1]
    words = info[-1] if info else []
    score = int(words[words.index('cp') + 1]) if 'cp' in words else None
    return best, score


def main():
    # no tablebases: they would answer these small positions without a search
    command = sys.argv[1:] + ['--tablebase-dir', '']
    failures = 0

    def check(what, condition, detail):
        nonlocal failures
        print(f'{"ok  " if condition else "FAIL"} {what}  ({detail})')
        failures += not condition

    # White has a bare king against a queen. The moves bring the position after
    # "a2a1" to its third appearance: the losing side must take that draw.
    shuffle = 'c7c8 a1a2 c8c7 a2a1 c7c8 a1a2 c8c7'
    best, score = ask(command, f'position fen 7k/2q5/8/8/8/8/8/K7 b - - 0 1 moves {shuffle}')
    check('the losing side takes a threefold repetition', best == 'a2a1' and score == 0, f'{best}, score {score}')
    best, score = ask(command, 'position fen 7k/2q5/8/8/8/8/K7/8 w - - 0 1')
    check('... without the history it knows it is lost', score is not None and score < -500, f'{best}, score {score}')

    # The same shuffle one half move earlier: now Black (winning) could repeat.
    shuffle = 'a1a2 c7c8 a2a1 c8c7 a1a2 c7c8 a2a1'
    best, score = ask(command, f'position fen 7k/2q5/8/8/8/8/8/K7 w - - 0 1 moves {shuffle}')
    check('the winning side does not repeat a third time', best != 'c8c7' and score is not None and score > 500,
          f'{best}, score {score}')

    # 99 half moves without capture or pawn move: any quiet move ends the game.
    best, score = ask(command, 'position fen 4k3/8/8/8/8/8/8/Q3K3 w - - 99 80')
    check('the 50-move rule turns a won queen ending into a draw', score == 0, f'{best}, score {score}')
    best, score = ask(command, 'position fen 4k3/8/8/8/8/8/8/Q3K3 w - - 0 80')
    check('... and does not with a fresh counter', score is not None and score > 500, f'{best}, score {score}')

    # Mate in 2 must be reported as a mate score and found.
    best, score = ask(command, 'position fen 7k/8/5K2/8/8/8/8/6R1 w - - 0 1', depth=10)
    check('finds a forced mate', score is not None and score > 99000, f'{best}, score {score}')

    print('ALL PASS' if not failures else f'{failures} FAILURES')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
