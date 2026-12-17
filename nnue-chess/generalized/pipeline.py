#!/usr/bin/env python3
"""Trainings-Pipeline durch Self-Play - fuer jedes beliebige Spiel.

Jede Runde:
  1. Self-Play   das beste Netz spielt viele Partien dieses Spiels gegen sich selbst
  2. Training    das beste Netz wird mit den neuen (und den letzten) Partien weitertrainiert
  3. Pruefung    das neue Netz muss das beste im direkten Duell schlagen, sonst bleibt das alte
  4. Messung     Fortschritt gegen die Bewertung "nach Regeln" und gegen das Startnetz

Das Startnetz ist das generalisierte NNUE (nets/round1.gnn), das auf zufaelligen
Spielen trainiert wurde. Alles ist fortsetzbar: derselbe Aufruf macht weiter.

  ./pipeline.py --list                          Spiele auf der Website
  ./pipeline.py --site-game BlizzardChess       ein Spiel von der Website (Nummer oder Name)
  ./pipeline.py --game meinspiel.txt            eine Spieldatei (Format von vmg_cli)
  ./pipeline.py --standard                      Standardschach
  ./pipeline.py --watch                         jedes neu erstellte Website-Spiel nacheinander trainieren
  ./pipeline.py --status                        Stand aller Trainingslaeufe
  ./pipeline.py --site-game X --insights        nur die Einblicke (Info-Seite) neu berechnen

Wichtige Optionen: --iterations N (Runden je Aufruf), --hours H (Zeitgrenze),
--threads N, --quick (winzige Runden, nur zum Ausprobieren).
Ergebnis je Spiel: runs/<name>-<regel-hash>/best.gnn, history.csv, piece_values.txt
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
RUNS = HERE / "runs"
START_NET = HERE / "nets" / "round1.gnn"
START_POLICY = HERE / "nets" / "start.pol"     # allgemeines Fokus-Netz
WEBSITE = HERE.parent.parent / "website"
SEARCH_VERSION = 3  # bei geaenderter Suche sind alte Staerke-Messungen nicht vergleichbar
# Die Regel-Bewertung rechnet doppelt so schnell wie ein Netz; bei gleicher Zeit
# kostete das Netz gemessen etwa 70 Elo (README.md, "Sofort-Gegner"). Ein
# trainiertes Netz lohnt sich erst, wenn es das bei gleicher Knotenzahl aufholt.
NET_SPEED_PENALTY_ELO = 70

DEFAULTS = {
    "positions": 150_000,      # neue Stellungen je Runde
    "nodes": 4_000,            # Suchknoten je Zug im Self-Play
    # Suche, die die Lerndaten erzeugt. Gemessen (README.md, "Womit die Daten
    # erzeugt werden"): mit "classic" gelernte Netze sind staerker als mit der
    # neuen Spiel-Suche "standard" erzeugte. Gespielt wird mit "standard".
    "selfplay_search": "classic",
    "random_move": 0.05,
    # Self-Play-Partie werten, sobald 5 Halbzuege lang |Wert| darueber liegt
    # (0: immer ausspielen). Gemessen (README.md, "Entschiedene Partien"):
    # 1000 statt 2500 spart Zeit, die Netze waren gleich stark.
    "adjudicate": 1_000,
    "window": 4,               # so viele letzte Runden werden mittrainiert
    "epochs": 8,
    "lr": 3e-4,
    # Anteil des Suchwerts im Lernziel (Rest: Partieergebnis). Gemessen in
    # Standardschach (README.md, "Lernziel"): 0,75 bis 1,0 gleich gut, 0,5 etwas
    # schwaecher; bei Spielen mit flacher Suche zaehlt das Ergebnis eher mehr.
    "target_share": 0.75,
    "moves": 24,               # Lehrerzuege je Partie fuers Fokus-Netz (0 = nicht trainieren)
    "policy_epochs": 3,
    "policy_lr": 1e-3,
    "gate_games": 200,         # Duell neu gegen bisher bestes Netz
    "gate_nodes": 4_000,
    "gate_score": 0.52,        # so viele Punkte muss das neue Netz holen
    "reference_games": 200,    # Messung gegen Regel-Bewertung und Startnetz
    # Duell und Messungen hoeren auf, sobald das Ergebnis um so viele
    # Standardfehler von der Schwelle entfernt ist (0: immer alle Partien).
    # Die Entscheidung bleibt dieselbe, bei klaren Faellen reichen 60 Partien.
    "decide_sigmas": 3.0,
}
QUICK = {"positions": 3_000, "nodes": 600, "epochs": 2, "gate_games": 20, "gate_nodes": 600, "reference_games": 20,
         "window": 2, "moves": 8, "policy_epochs": 1}

HISTORY_COLUMNS = ["round", "positions", "games", "white_wins", "draws", "black_wins", "avg_plies",
                   "loss_before", "loss_after", "gate_wins", "gate_draws", "gate_losses", "gate_score", "promoted",
                   "vs_rules_elo", "vs_rules_low", "vs_rules_high", "vs_start_elo", "vs_start_low",
                   "vs_start_high", "seconds", "policy_top1", "policy_rank"]

# Was zu einem Trainingsstand gehoert und zwischen Rechnern uebertragen wird
# (train_top3.py): Netze, Verlauf und die Regeln - keine Partiedaten.
BUNDLE_FILES = ["state.json", "game.txt", "game.names", "history.csv", "best.gnn", "best.pol",
                "nets/start.gnn", "nets/start.pol", "insights.json"]
RUN_NAME = re.compile(r"[A-Za-z0-9_]{1,60}-[0-9a-f]{10}")


class PipelineError(Exception):
    pass


# ------------------------------------------------------------------ Spiele

def website_games(runtime: Path) -> list:
    """[(nummer, name, regeltext, figurennamen)] - liest nur die Spielregeln."""
    database = runtime / "data" / "tomateto.db"
    if not database.exists():
        raise PipelineError(f"keine Website-Datenbank: {database}")
    sys.path.insert(0, str(WEBSITE))
    import variants  # dieselbe Pruefung und Uebersetzung wie auf der Website

    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        rows = connection.execute("SELECT id, definition FROM variants ORDER BY id").fetchall()
    finally:
        connection.close()
    games = []
    for number, text in rows:
        definition = variants.normalize(json.loads(text))
        names = [p["name"].replace(",", " ") for p in definition["pieces"]]
        games.append((number, definition["name"], variants.to_protocol(definition), names))
    return games


def canonical_rules(rules: str) -> str:
    """Gleiche Bedeutung, gleicher Text: Gleitweiten ueber das Brett hinaus
    zaehlen wie bis zum Rand (frueher hiess "unbegrenzt" 15, jetzt 19)."""
    words = rules.split()
    if len(words) < 5 or words[0] != "variant":
        return " ".join(words)
    limit = max(int(words[1]), int(words[2])) - 1
    at = 5
    for _ in range(int(words[4])):
        at += 7  # "type" und sechs Schalter
        for k in range(at, at + 16):
            words[k] = str(min(int(words[k]), limit))
        at += 16
        at += 1 + 4 * int(words[at])
    return " ".join(words)


def trained_twin(rules: str, own: Path) -> Path | None:
    """Ein trainierter Lauf desselben Spiels unter einem anderen Regeltext."""
    wanted, best, rounds = canonical_rules(rules), None, 0
    for state_file in RUNS.glob("*/state.json"):
        directory = state_file.parent
        if directory == own or directory.name.endswith("-quick") or directory.name.startswith("_"):
            continue
        state = read_state(state_file)
        if state and int(state.get("round", 0)) > rounds and canonical_rules(state.get("rules", "")) == wanted:
            best, rounds = directory, int(state["round"])
    return best


class Game:
    def __init__(self, name: str, rules: str, piece_names: list):
        self.name = name
        self.rules = " ".join(rules.split())
        self.piece_names = piece_names
        # Der Ordner haengt an den REGELN: wird ein Spiel geaendert, beginnt ein neuer Lauf.
        digest = hashlib.sha1(self.rules.encode()).hexdigest()[:10]
        slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")[:40] or "spiel"
        self.directory = RUNS / f"{slug}-{digest}"


def chosen_game(args) -> Game:
    if args.standard:
        return Game("Standardschach", "standard", ["König", "Dame", "Turm", "Läufer", "Springer", "Bauer"])
    if args.game:
        path = Path(args.game).resolve()
        names_file = path.with_suffix(".names")
        names = names_file.read_text(encoding="utf-8").strip().split(",") if names_file.exists() else []
        return Game(path.stem, path.read_text(encoding="utf-8"), names)
    wanted = args.site_game.strip().casefold()
    games = website_games(args.runtime)
    matches = [g for g in games if str(g[0]) == wanted or g[1].casefold() == wanted]
    if not matches:
        raise PipelineError(f"kein Website-Spiel '{args.site_game}'. Vorhanden: "
                            + ", ".join(f"{n}: {name}" for n, name, *_ in games))
    if len(matches) > 1:
        raise PipelineError("mehrere Spiele mit diesem Namen - bitte die Nummer angeben: "
                            + ", ".join(str(g[0]) for g in matches))
    _, name, rules, names = matches[0]
    return Game(name, rules, names)


# ------------------------------------------------------------------ Werkzeuge

TOOLS = ["selfplay", "train", "train_policy", "match", "gnnue", "insights"]  # nur diese braucht die Pipeline


def build_tools(threads: int) -> None:
    BUILD.mkdir(exist_ok=True)
    for command in (["cmake", "-S", str(HERE), "-B", str(BUILD)],
                    ["cmake", "--build", str(BUILD), "--target", *TOOLS, "-j", str(threads)]):
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode:
            raise PipelineError("Bauen fehlgeschlagen:\n" + (done.stdout + done.stderr)[-4000:])


def read_state(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def history_positions(path: Path) -> int:
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return sum(int(row.get("positions") or 0) for row in csv.DictReader(f))
    except (OSError, ValueError):
        return 0


def net_worth_publishing(state: dict) -> bool:
    """Spielt die Website besser mit dem trainierten Netz dieses Stands oder mit
    der Bewertung nach Regeln? (Das Fokus-Netz kommt in beiden Faellen mit.)"""
    measured = state.get("vs_rules")
    return state.get("best") != "nets/start.gnn" and bool(measured) and measured[0] >= NET_SPEED_PENALTY_ELO


def trained_positions(state: dict, history: Path) -> int:
    """Wie viel Training in einem Stand steckt - danach entscheidet sich, welcher
    Stand weiter ist (alte Laeufe zaehlen ihren Verlauf)."""
    if "trained_positions" in state:
        return int(state["trained_positions"])
    return history_positions(history)


def run_tool(arguments: list, log: Path, marker: str, show_progress: bool = False) -> dict:
    """Startet ein Werkzeug, protokolliert alles und liefert die Werte seiner Zeile `marker k=v ...`."""
    with open(log, "a", encoding="utf-8") as out:
        out.write(f"\n$ {' '.join(map(str, arguments))}\n")
        out.flush()
        process = subprocess.Popen([str(a) for a in arguments], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, bufsize=1)
        result = None
        last_lines = []
        try:
            for line in process.stdout:
                out.write(line)
                out.flush()
                last_lines = (last_lines + [line.rstrip()])[-8:]
                if line.startswith(marker + " "):
                    result = {k: float(v) for k, v in re.findall(r"(\w+)=(-?[\d.]+)", line)}
                elif show_progress and line.startswith("  self-play:"):
                    print(line.rstrip(), flush=True)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    if process.returncode or result is None:
        raise PipelineError(f"{Path(str(arguments[0])).name} fehlgeschlagen (Code {process.returncode}):\n"
                            + "\n".join(last_lines))
    return result


def elo_range(wins: float, draws: float, losses: float) -> tuple:
    games = wins + draws + losses
    score = (wins + draws / 2) / games
    # Fuer die Streuung zaehlt ein gedachter halber Sieg und eine halbe
    # Niederlage mit - sonst behaupteten 20 Remis eine Unsicherheit von null.
    w, l, n = wins + 0.5, losses + 0.5, games + 1
    mean = (w + draws / 2) / n
    variance = (w * (1 - mean) ** 2 + draws * (0.5 - mean) ** 2 + l * mean ** 2) / n
    margin = 1.96 * math.sqrt(variance / games)

    def elo(p):
        p = min(0.999, max(0.001, p))
        return round(-400 * math.log10(1 / p - 1))

    return elo(score), elo(score - margin), elo(score + margin)


# ------------------------------------------------------------------ ein Lauf

class Run:
    publish = False  # --publish: nach dem Training als Computergegner auf die Website

    def __init__(self, game: Game, overrides: dict, threads: int, quick: bool = False):
        self.game = game
        # Probelaeufe bekommen einen eigenen Ordner: ihre winzigen Daten duerfen
        # nie in einen echten Lauf geraten.
        self.dir = game.directory.with_name(game.directory.name + "-quick") if quick else game.directory
        # Einstellungen gelten immer nur fuer diesen Aufruf.
        self.config = {**DEFAULTS, **(QUICK if quick else {}), **overrides}
        self.threads = threads
        (self.dir / "data").mkdir(parents=True, exist_ok=True)
        (self.dir / "nets").mkdir(exist_ok=True)
        self.game_file = self.dir / "game.txt"
        self.log = self.dir / "log.txt"
        self.state_file = self.dir / "state.json"
        self.lock = open(self.dir / "lock", "w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise PipelineError(f"fuer dieses Spiel laeuft schon eine Pipeline ({self.dir.name})")
        if not quick:
            self.adopt_twin()
        if self.state_file.exists():
            self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
        else:
            if not START_NET.exists():
                raise PipelineError(f"Startnetz fehlt: {START_NET}")
            self.game_file.write_text(game.rules + "\n", encoding="utf-8")
            (self.dir / "game.names").write_text(",".join(game.piece_names) + "\n", encoding="utf-8")
            # eigene Kopie: ein spaeter neu trainiertes Startnetz aendert alte Laeufe nicht
            shutil.copy2(START_NET, self.dir / "nets" / "start.gnn")
            shutil.copy2(START_NET, self.dir / "best.gnn")
            self.state = {"name": game.name, "rules": game.rules, "round": 0, "best": "nets/start.gnn",
                          "data_rounds": [], "rejected_in_a_row": 0, "vs_rules": None, "vs_start": None,
                          "trained_positions": 0, "policy": None, "search_version": SEARCH_VERSION}
        self.upgrade_state()
        self.adopt_incoming()

    def adopt_twin(self) -> None:
        """Noch nichts trainiert, aber dasselbe Spiel unter anderem Regeltext
        schon: dessen Stand kopieren (das Original bleibt)."""
        own = read_state(self.state_file)
        if own and int(own.get("round", 0)) > 0:
            return
        twin = trained_twin(self.game.rules, self.dir)
        if twin is None:
            return
        shutil.copytree(twin, self.dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns("lock", "*.tmp"))
        state = read_state(self.state_file)
        state.update(rules=self.game.rules, name=self.game.name)
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self.state_file)
        self.game_file.write_text(self.game.rules + "\n", encoding="utf-8")
        print(f"    Trainingsstand desselben Spiels uebernommen aus {twin.name} ({state['round']} Runden)")

    def upgrade_state(self) -> None:
        """Aeltere Laeufe bekommen das Fokus-Netz und messen ihre Staerke neu,
        wenn sich die Suche geaendert hat."""
        state = self.state
        state.setdefault("trained_positions", history_positions(self.dir / "history.csv"))
        if not state.get("policy") and START_POLICY.exists():
            shutil.copy2(START_POLICY, self.dir / "nets" / "start.pol")
            shutil.copy2(START_POLICY, self.dir / "best.pol")
            state["policy"] = "nets/start.pol"
            state["vs_rules"] = state["vs_start"] = None
        state.setdefault("policy", None)
        if state.get("search_version") != SEARCH_VERSION:
            state["search_version"] = SEARCH_VERSION
            state["vs_rules"] = state["vs_start"] = None
            state["rejected_in_a_row"] = 0
        self.save()

    def adopt_incoming(self) -> bool:
        """Liegt unter incoming/ ein Stand von einem anderen Rechner, in dem mehr
        Training steckt, wird hier weitertrainiert. Aufrufen nur mit Sperre."""
        incoming = self.dir / "incoming"
        theirs = read_state(incoming / "state.json")
        if theirs is None:
            return False
        if " ".join(theirs.get("rules", "").split()) != self.game.rules:
            print(f"    Stand unter {incoming} gehoert zu anderen Regeln - ignoriert")
            return False
        ahead = trained_positions(theirs, incoming / "history.csv") - self.state["trained_positions"]
        if ahead <= 0 or not (incoming / "best.gnn").is_file():
            return False
        stamp = trained_positions(theirs, incoming / "history.csv")
        net = self.dir / "nets" / f"adopted_{stamp}.gnn"
        shutil.copy2(incoming / "best.gnn", net)
        shutil.copy2(incoming / "best.gnn", self.dir / "best.gnn")
        policy = None
        if (incoming / "best.pol").is_file():
            policy_file = self.dir / "nets" / f"adopted_{stamp}.pol"
            shutil.copy2(incoming / "best.pol", policy_file)
            shutil.copy2(incoming / "best.pol", self.dir / "best.pol")
            policy = f"nets/{policy_file.name}"
        for start in ("start.gnn", "start.pol"):  # dieselben Vergleichsnetze wie dort
            if (incoming / "nets" / start).is_file():
                shutil.copy2(incoming / "nets" / start, self.dir / "nets" / start)
        if (incoming / "history.csv").is_file():
            shutil.copy2(incoming / "history.csv", self.dir / "history.csv")
        # Die Einblicke gehoeren zum Netz. Ohne sie verschwaende die Info-Seite, bis
        # hier eine eigene Runde (mit eigenen Partiedaten) neue berechnet hat.
        if (incoming / "insights.json").is_file():
            shutil.copy2(incoming / "insights.json", self.dir / "insights.json")
        else:
            (self.dir / "insights.json").unlink(missing_ok=True)  # passten zum alten Netz
        # eigene Partiedaten bleiben nutzbar, soweit es sie hier gibt
        rounds = [r for r in self.state["data_rounds"] if (self.dir / "data" / f"round_{r:03d}.bin").exists()]
        self.state.update(round=int(theirs["round"]), best=f"nets/{net.name}", policy=policy or self.state["policy"],
                          trained_positions=stamp, vs_rules=theirs.get("vs_rules"), vs_start=theirs.get("vs_start"),
                          rejected_in_a_row=0, data_rounds=[r for r in rounds if r <= int(theirs["round"])],
                          search_version=theirs.get("search_version", SEARCH_VERSION))
        self.save()
        # damit derselbe Stand nicht noch einmal geprueft wird
        os.replace(incoming / "state.json", incoming / "state.adopted.json")
        print(f"    Stand vom anderen Rechner uebernommen: Runde {self.state['round']}, "
              f"{stamp:,} Stellungen trainiert", flush=True)
        return True

    def policy(self) -> Path | None:
        return self.dir / self.state["policy"] if self.state.get("policy") else None

    def close(self) -> None:
        self.lock.close()  # gibt die Sperre frei

    def save(self) -> None:
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self.state_file)

    def match(self, net: Path, against, games: int, nodes: int, first_seed: int, policy: Path | None = None,
              policy_other: Path | None = None, decide: float | None = None) -> dict:
        arguments = [BUILD / "match", "--net", net, "--against", against, "--game", self.game_file,
                     "--pairs", max(1, games // 2), "--nodes", nodes, "--threads", self.threads,
                     "--first-seed", first_seed]
        if policy:
            arguments += ["--policy", policy]
        if policy_other:
            arguments += ["--policy-other", policy_other]
        if decide is not None and self.config["decide_sigmas"] > 0:
            arguments += ["--decide", round(decide, 4), "--sigmas", self.config["decide_sigmas"]]
        return run_tool(arguments, self.log, "SCORE")

    def reference(self, best: Path) -> None:
        """Fortschritt des besten Netzes (samt Fokus-Netz), immer mit denselben
        Eroeffnungen (vergleichbar). Die Gegner: die Bewertung nach Regeln mit
        DEMSELBEN Fokus-Netz (so spielt die Website ohne Netz - danach
        entscheidet sich, ob das Netz veroeffentlicht wird) und der
        Ausgangsstand."""
        config = self.config
        start_policy = self.dir / "nets" / "start.pol"
        start_policy = start_policy if start_policy.exists() else None
        unchanged = best.name == "start.gnn" and (self.state.get("policy") in (None, "nets/start.pol"))
        for key, opponent, other in (("vs_rules", "hand", self.policy()),
                                     ("vs_start", self.dir / "nets" / "start.gnn", start_policy)):
            if key == "vs_start" and unchanged:
                self.state[key] = [0, 0, 0]
                continue
            # gegen die Regel-Bewertung entscheidet die Schwelle zum Veroeffentlichen
            line = 1 / (1 + 10 ** (-NET_SPEED_PENALTY_ELO / 400)) if key == "vs_rules" else 0.5
            r = self.match(best, opponent, config["reference_games"], config["gate_nodes"], 3_000_000_000,
                           policy=self.policy(), policy_other=other, decide=line)
            self.state[key] = list(elo_range(r["wins"], r["draws"], r["losses"]))

    # Ab so vielen Remis in der letzten Runde (Anteil) wechselt das Self-Play zur Regel-Bewertung
    HAND_DRAW_SHARE = 0.8

    def hand_selfplay_reason(self) -> str:
        """Warum diese Runde mit der Regel-Bewertung gespielt wird ("" = mit dem Netz).
        Ein Netz, das das Spiel noch nicht versteht (Startnetz auf einem Spiel mit vielen
        fremden Figuren), schlaegt kaum etwas: fast alle Partien enden remis, und es lernt
        nur "alles ist remis". Die Regel-Bewertung kennt den Materialwert jeder Figur und
        liefert entschiedene Partien, aus denen das Netz lernt."""
        rules = self.state.get("vs_rules")
        if rules and rules[2] < 0:
            return (f"das Netz spielt klar schlechter als die Regel-Bewertung ({rules[0]:+} Elo) - "
                    "sie liefert die Lernpartien")
        share = self.state.get("last_draw_share")
        if share is not None and share > self.HAND_DRAW_SHARE and not self.state.get("last_was_hand"):
            return f"die letzte Runde endete zu {share:.0%} remis - die Regel-Bewertung liefert entschiedenere Partien"
        return ""

    def one_round(self) -> bool:
        config = self.config
        number = self.state["round"] + 1
        started = time.monotonic()
        best = self.dir / self.state["best"]
        print(f"\n== {self.game.name}: Runde {number} ==", flush=True)
        if self.state["vs_rules"] is None:
            print("Ausgangsstand wird gemessen ...", flush=True)
            self.reference(best)
            self.save()
            self.print_strength("Start")

        prefix = self.dir / "data" / f"round_{number:03d}"
        hand_reason = self.hand_selfplay_reason()
        teacher = "der Regel-Bewertung" if hand_reason else best.name
        print(f"1/3 Self-Play: {config['positions']:,} Stellungen mit {teacher}", flush=True)
        if hand_reason:
            print(f"    ({hand_reason})", flush=True)
        arguments = [BUILD / "selfplay", "--game", self.game_file, *(["--hand"] if hand_reason else ["--net", best]),
                     "--out", prefix,
                     "--positions", config["positions"], "--nodes", config["nodes"],
                     "--search", config["selfplay_search"],
                     "--random-move", config["random_move"], "--threads", self.threads,
                     # die grobe Regel-Bewertung ist dafuer nicht gemessen: nur mit Netz frueher werten
                     "--adjudicate", 2500 if hand_reason else config["adjudicate"],
                     "--opening-max", config.get("opening_max", 10), "--seed", number]
        use_policy = config["moves"] > 0 and self.policy() is not None
        if use_policy:
            arguments += ["--moves", config["moves"]]  # Lehrerzuege fuers Fokus-Netz
            if config["selfplay_search"] != "classic":
                arguments += ["--policy", self.policy()]
        play = run_tool(arguments, self.log, "SELFPLAY", show_progress=True)
        if play["val_positions"] < 50:
            raise PipelineError("zu wenige Pruefstellungen - mehr Stellungen je Runde noetig")
        games = play["games"]
        draw_share, one_side = play["draws"] / games, max(play["white_wins"], play["black_wins"]) / games
        print(f"    {games:.0f} Partien (Weiss {play['white_wins']:.0f}, Remis {play['draws']:.0f}, "
              f"Schwarz {play['black_wins']:.0f}), im Schnitt {play['avg_plies']:.0f} Halbzuege")
        self.state["last_draw_share"] = round(draw_share, 3)
        self.state["last_was_hand"] = bool(hand_reason)
        if draw_share > 0.9:
            print("    Hinweis: fast alles Remis - aus solchen Partien lernt ein Netz wenig ueber Gewinnen"
                  + ("." if hand_reason else " (naechste Runde spielt die Regel-Bewertung)."))
        if one_side > 0.85:
            print("    Hinweis: eine Farbe gewinnt fast immer - das Spiel ist vermutlich sehr einseitig.")
        self.state["data_rounds"] = [r for r in self.state["data_rounds"] if r != number] + [number]

        window = self.state["data_rounds"][-config["window"]:]
        candidate = self.dir / "nets" / f"round_{number:03d}.gnn"
        # --keep-last: der Prueffehler sagt die Spielstaerke schlecht voraus
        # (gemessen: Netze mit hoeherem Prueffehler spielten ~100 Elo staerker),
        # deshalb entscheidet allein das Duell
        arguments = [BUILD / "train", "--init", best, "--out", candidate, "--epochs", config["epochs"],
                     "--lr", config["lr"], "--lambda", config["target_share"], "--keep-last", 1,
                     "--threads", self.threads]
        for r in window:
            arguments += ["--data", self.dir / "data" / f"round_{r:03d}",
                          "--val", self.dir / "data" / f"round_{r:03d}_val"]
        print(f"2/3 Training mit den Partien der Runden {window}", flush=True)
        trained = run_tool(arguments, self.log, "TRAIN")
        print(f"    Prueffehler vorher {trained['initial']:.5f}, bester Durchgang {trained['best']:.5f} "
              "(entscheidend ist das Duell)")
        policy_result = self.train_policy(number, window) if use_policy else None

        print(f"3/3 Duell neues gegen bisher bestes Netz ({config['gate_games']} Partien)", flush=True)
        # in jeder Runde andere Eroeffnungen, damit sich nichts auf sie einschiesst;
        # beide Seiten mit demselben (neuesten) Fokus-Netz
        gate = self.match(candidate, best, config["gate_games"], config["gate_nodes"],
                          2_000_000_000 + number * 100_000, policy=self.policy(), policy_other=self.policy(),
                          decide=config["gate_score"])
        score = (gate["wins"] + gate["draws"] / 2) / (gate["wins"] + gate["draws"] + gate["losses"])
        promoted = score >= config["gate_score"]

        if promoted:
            self.state["best"] = f"nets/{candidate.name}"
            self.state["rejected_in_a_row"] = 0
            shutil.copy2(candidate, self.dir / "best.gnn")
            print(f"    neues bestes Netz ({score:.0%} im Duell)")
        else:
            self.state["rejected_in_a_row"] += 1
            print(f"    nicht uebernommen ({score:.0%} im Duell, noetig {config['gate_score']:.0%})")
        if promoted or (policy_result and policy_result["epoch"] > 0):
            self.reference(self.dir / self.state["best"])
        self.state["round"] = number
        self.state["trained_positions"] += int(play["positions"] + play["val_positions"])
        self.save()
        self.print_strength(f"nach Runde {number}")
        self.append_history({
            "round": number, "positions": int(play["positions"] + play["val_positions"]), "games": int(games),
            "white_wins": int(play["white_wins"]), "draws": int(play["draws"]),
            "black_wins": int(play["black_wins"]), "avg_plies": play["avg_plies"],
            "loss_before": trained["initial"], "loss_after": trained["best"], "gate_wins": int(gate["wins"]),
            "gate_draws": int(gate["draws"]), "gate_losses": int(gate["losses"]), "gate_score": round(score, 3),
            "promoted": int(promoted), "vs_rules_elo": self.state["vs_rules"][0],
            "vs_rules_low": self.state["vs_rules"][1], "vs_rules_high": self.state["vs_rules"][2],
            "vs_start_elo": self.state["vs_start"][0], "vs_start_low": self.state["vs_start"][1],
            "vs_start_high": self.state["vs_start"][2], "seconds": round(time.monotonic() - started),
            "policy_top1": policy_result["top1"] if policy_result else "",
            "policy_rank": policy_result["rank"] if policy_result else ""})
        return promoted

    def train_policy(self, number: int, window: list) -> dict | None:
        """Das Fokus-Netz lernt die Zuege, die die Suche in den Partien gewaehlt
        hat. Es ersetzt das bisherige, wenn es auf nicht trainierten Partien
        dieser Runde besser vorhersagt."""
        data = [self.dir / "data" / f"round_{r:03d}" for r in window]
        data = [prefix for prefix in data if Path(f"{prefix}.moves").exists()]
        validation = self.dir / "data" / f"round_{number:03d}_val"
        if not data or not Path(f"{validation}.moves").exists():
            return None
        candidate = self.dir / "nets" / f"round_{number:03d}.pol"
        arguments = [BUILD / "train_policy", "--init", self.policy(), "--out", candidate,
                     "--epochs", self.config["policy_epochs"], "--lr", self.config["policy_lr"],
                     "--threads", self.threads, "--val", validation]
        for prefix in data:
            arguments += ["--data", prefix]
        result = run_tool(arguments, self.log, "POLICY")
        print(f"    Fokus-Netz: Zug der Suche auf Platz {result['rank']:.2f} (ohne Netz {result['simple']:.2f}), "
              f"an erster Stelle in {result['top1']:.0f} %")
        if result["epoch"] > 0:
            self.state["policy"] = f"nets/{candidate.name}"
            shutil.copy2(candidate, self.dir / "best.pol")
        return result

    def print_strength(self, when: str) -> None:
        rules, start = self.state["vs_rules"], self.state["vs_start"]
        unchanged = self.state["best"] == "nets/start.gnn" and self.state.get("policy") in (None, "nets/start.pol")
        against_start = ("noch das Startnetz selbst" if unchanged
                         else f"gegen Startnetz {start[0]:+} Elo ({start[1]:+} .. {start[2]:+})")
        used = ("die Website spielt mit diesem Netz" if net_worth_publishing(self.state) else
                f"die Website spielt noch mit der Regel-Bewertung (Netz erst ab +{NET_SPEED_PENALTY_ELO} Elo)")
        print(f"Staerke {when}: gegen Regel-Bewertung {rules[0]:+} Elo ({rules[1]:+} .. {rules[2]:+}), "
              f"{against_start} - {used}", flush=True)

    def append_history(self, row: dict) -> None:
        path = self.dir / "history.csv"
        old_rows = []
        if path.exists():
            with open(path, newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                if reader.fieldnames == HISTORY_COLUMNS:
                    old_rows = None
                else:  # aelterer Lauf: mit den neuen Spalten neu schreiben
                    old_rows = list(reader)
        with open(path, "a" if old_rows is None else "w", newline="", encoding="utf-8") as out:
            writer = csv.DictWriter(out, fieldnames=HISTORY_COLUMNS, extrasaction="ignore")
            if old_rows is not None:
                writer.writeheader()
                writer.writerows(old_rows)
            writer.writerow(row)

    # ------------------------------------------------------------ Einblicke

    def history_rows(self) -> list:
        try:
            with open(self.dir / "history.csv", newline="", encoding="utf-8") as f:
                return list(csv.DictReader(f))
        except OSError:
            return []

    def write_insights(self) -> bool:
        """Fuer die Info-Seite: Figurenwerte, Feldwerte und Statistik aus dem
        besten Netz und den Partien der letzten Runden (insights.json)."""
        rounds = self.state["data_rounds"][-self.config["window"]:]
        data = [self.dir / "data" / f"round_{r:03d}{part}" for r in rounds for part in ("", "_val")]
        data = [prefix for prefix in data if Path(f"{prefix}.bin").exists()]
        if not data:
            print("    keine Partiedaten fuer die Einblicke")
            return False
        target = self.dir / "insights.new.json"
        arguments = [BUILD / "insights", "--game", self.game_file, "--net", self.dir / self.state["best"],
                     "--out", target]
        for prefix in data:
            arguments += ["--data", prefix]
        try:
            run_tool(arguments, self.log, "INSIGHTS")
            report = json.loads(target.read_text(encoding="utf-8"))
        except (PipelineError, OSError, ValueError) as error:  # das Training haengt nicht daran
            print(f"    Einblicke nicht berechnet: {error}")
            return False
        history = self.history_rows()

        def number(row, key):
            try:
                return float(row.get(key) or 0)
            except ValueError:
                return 0.0

        recent = [row for row in history if int(number(row, "round")) in rounds]
        games = sum(number(row, "games") for row in recent)
        balance = None
        if games:
            balance = {key: int(sum(number(row, key) for row in recent))
                       for key in ("games", "white_wins", "draws", "black_wins")}
            balance["avg_plies"] = round(sum(number(r, "avg_plies") * number(r, "games") for r in recent) / games, 1)
        report["training"] = {
            "rounds": self.state["round"], "positions": self.state["trained_positions"],
            "vs_rules": self.state.get("vs_rules"), "net_is_start": self.state["best"] == "nets/start.gnn",
            "website_uses_net": net_worth_publishing(self.state), "balance": balance,
            "history": [{"round": int(number(r, "round")), "gate_score": number(r, "gate_score"),
                         "promoted": int(number(r, "promoted")), "vs_rules": [number(r, "vs_rules_elo"),
                         number(r, "vs_rules_low"), number(r, "vs_rules_high")]} for r in history]}
        target.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        os.replace(target, self.dir / "insights.json")
        return True

    def piece_values(self) -> None:
        done = subprocess.run([str(BUILD / "gnnue"), "--net", str(self.dir / "best.gnn"), "--game",
                               str(self.game_file), "--names", ",".join(self.game.piece_names),
                               "--movetime-ms", "1000"] if self.game.rules != "standard" else
                              [str(BUILD / "gnnue"), "--net", str(self.dir / "best.gnn"), "--standard"],
                              capture_output=True, text=True)
        if done.returncode == 0:
            (self.dir / "piece_values.txt").write_text(done.stdout, encoding="utf-8")
            print(done.stdout.rstrip())

    def train(self, rounds: int, hours: float, patience: int, newer_waiting=None) -> bool:
        """True: unterbrochen, weil ein neueres Spiel wartet (--watch)."""
        started = time.monotonic()
        longest = 0.0
        interrupted = False
        for number in range(rounds):
            if hours and time.monotonic() - started + longest > hours * 3600:
                print("Zeitgrenze erreicht.")
                break
            begin = time.monotonic()
            self.adopt_incoming()
            promoted = self.one_round()
            longest = max(longest, time.monotonic() - begin)
            # Nicht erst am Ende zeigen: nach der ersten Runde und bei jedem besseren Netz
            if self.publish and number < rounds - 1 and (promoted or self.state["round"] == 1):
                self.write_insights()
                self.publish_now()
            if newer_waiting and number < rounds - 1 and newer_waiting():
                print("Ein neueres Spiel wartet - das kommt jetzt dran.", flush=True)
                interrupted = True
                break
            if self.state["rejected_in_a_row"] >= patience:
                print(f"{patience} Runden ohne Fortschritt. Mehr Stellungen je Runde (--positions) oder "
                      "mehr Suchknoten (--nodes) koennen helfen.")
                break
        self.adopt_incoming()
        print(f"\nBestes Netz: {self.dir / 'best.gnn'}  (Verlauf: {self.dir / 'history.csv'})")
        self.piece_values()
        if self.state["round"]:
            self.write_insights()
        self.publish_now()
        return interrupted

    def publish_now(self) -> None:
        if self.publish and not self.dir.name.endswith("-quick"):
            # die Website bietet danach dieses Netz als Computergegner an (ohne Neustart)
            subprocess.run([sys.executable, "-B", str(WEBSITE / "deploy_engine.py"), "variants", "--nets-only"],
                           cwd=str(WEBSITE))


# ------------------------------------------------------------------ Aufruf

def print_status() -> None:
    if not RUNS.exists():
        print("Noch keine Trainingslaeufe.")
        return
    for state_file in sorted(RUNS.glob("*/state.json")):
        state = json.loads(state_file.read_text(encoding="utf-8"))
        rules = state["vs_rules"] or [0, 0, 0]
        start = state["vs_start"] or [0, 0, 0]
        print(f"{state_file.parent.name:<52} Runde {state['round']:>3}  gegen Regeln {rules[0]:+5} Elo  "
              f"gegen Startnetz {start[0]:+5} Elo  bestes: {state['best']}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--site-game", help="Spiel von der Website: Nummer oder Name")
    what.add_argument("--game", help="Spieldatei")
    what.add_argument("--standard", action="store_true")
    what.add_argument("--list", action="store_true")
    what.add_argument("--status", action="store_true")
    what.add_argument("--watch", action="store_true",
                      help="alle Website-Spiele nacheinander trainieren, auch neu erstellte")
    ap.add_argument("--runtime", type=Path, default=WEBSITE / "runtime", help="Daten der Website")
    ap.add_argument("--iterations", type=int, default=10, help="Runden (bei --watch: Ziel je Spiel)")
    ap.add_argument("--hours", type=float, default=0.0, help="Zeitgrenze je Aufruf bzw. je Spiel")
    ap.add_argument("--patience", type=int, default=4, help="Abbruch nach so vielen Runden ohne Fortschritt")
    ap.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--quick", action="store_true", help="winzige Runden (nur zum Ausprobieren)")
    ap.add_argument("--insights", action="store_true", help="nur die Einblicke fuer die Info-Seite berechnen")
    ap.add_argument("--publish", action="store_true",
                    help="das beste Netz danach auf der Website als Computergegner anbieten")
    for key, value in DEFAULTS.items():
        ap.add_argument("--" + key.replace("_", "-"), type=type(value), dest=key)
    ap.add_argument("--opening-max", type=int, dest="opening_max", help="hoechstens so viele Zufallszuege zu Beginn")
    ap.add_argument("--watch-interval", type=float, default=300, help="Sekunden zwischen zwei Blicken auf neue Spiele")
    args = ap.parse_args()

    if args.status:
        print_status()
        return
    if args.list:
        for number, name, rules, names in website_games(args.runtime):
            run = Game(name, rules, names).directory
            done = ""
            if (run / "state.json").exists():
                done = f"  (trainiert: {json.loads((run / 'state.json').read_text())['round']} Runden)"
            print(f"{number:>4}: {name}  [{', '.join(names)}]{done}")
        return

    overrides = {k: getattr(args, k) for k in [*DEFAULTS, "opening_max"] if getattr(args, k) is not None}
    build_tools(args.threads)
    Run.publish = args.publish

    if not args.watch:
        run = Run(chosen_game(args), overrides, args.threads, args.quick)
        if args.insights:
            if run.write_insights():
                print(f"Einblicke: {run.dir / 'insights.json'}")
                run.publish_now()
            return
        run.train(args.iterations, args.hours, args.patience)
        return

    print(f"Beobachte die Website-Spiele ({args.runtime}). Beenden mit Strg+C.", flush=True)
    given_up: set = set()
    while True:
        worked = False
        waiting = open_games(args, given_up)
        if waiting:
            number, game = waiting[0]

            def newer_waiting(current: int = number) -> bool:
                try:
                    return any(other > current for other, _ in open_games(args, given_up))
                except (PipelineError, OSError, ValueError, sqlite3.Error):
                    return False  # die Liste ist gerade nicht lesbar: weiter wie bisher

            run = None
            try:
                run = Run(game, overrides, args.threads, args.quick)
                stopped = run.train(args.iterations - run.state["round"], args.hours, args.patience, newer_waiting)
                if args.hours and not stopped:
                    given_up.add(game.directory)  # Zeitbudget fuer dieses Spiel verbraucht
            except PipelineError as error:
                print(f"{game.name}: {error}", file=sys.stderr, flush=True)
                given_up.add(game.directory)  # ein kaputtes Spiel darf die anderen nicht aufhalten
            finally:
                if run:
                    run.close()
            worked = True  # danach die Liste neu lesen: vielleicht gibt es neue Spiele
        if not worked:
            time.sleep(args.watch_interval)


def open_games(args, given_up: set) -> list:
    """[(Nummer, Spiel)] mit offenen Runden, das neueste zuerst: Ein gerade
    angelegtes Spiel ist am wichtigsten, es hat noch gar kein Netz."""
    waiting = []
    for number, name, rules, names in sorted(website_games(args.runtime), reverse=True):
        game = Game(name, rules, names)
        if game.directory in given_up:
            continue
        directory = game.directory.with_name(game.directory.name + "-quick") if args.quick else game.directory
        state = read_state(directory / "state.json")
        if state and (state.get("round", 0) >= args.iterations
                      or state.get("rejected_in_a_row", 0) >= args.patience):
            continue
        waiting.append((number, game))
    return waiting


def stop_cleanly(*_) -> None:
    raise KeyboardInterrupt  # "pkill -f pipeline.py" beendet so auch das laufende Werkzeug


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop_cleanly)
    try:
        main()
    except PipelineError as error:
        sys.exit(f"Fehler: {error}")
    except KeyboardInterrupt:
        sys.exit("\nAbgebrochen - derselbe Aufruf macht beim letzten fertigen Schritt weiter.")
