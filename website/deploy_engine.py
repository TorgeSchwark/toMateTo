#!/usr/bin/env python3
"""Neue Engine-Versionen bauen, pruefen und veroeffentlichen - bei laufender
Website.

  python3 deploy_engine.py movegen
  python3 deploy_engine.py variants [--nets-only]   Computergegner fuer eigene Spiele
  python3 deploy_engine.py analysis                 Analyse fuer Schach (NNUE)
  python3 deploy_engine.py classic --note "..." --activate
  python3 deploy_engine.py nnue --arch 512,64,32,32 \\
      --net-buckets "2-14:a.nnue,15-20:b.nnue,21-26:c.nnue,27-32:d.nnue" \\
      [--tablebases VERZEICHNIS] --activate
  python3 deploy_engine.py uci --binary /pfad/zu/einer/uci-engine
  python3 deploy_engine.py list
  python3 deploy_engine.py activate ID

Ablauf: bauen -> in ein verstecktes Zwischenverzeichnis kopieren -> starten
und Testzuege pruefen -> erst dann sichtbar machen (ein einziges Umbenennen)
-> mit --activate umschalten. Schlaegt ein Schritt fehl, aendert sich an der
Website nichts.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import config
import chess_analyst
from engine_pool import (ENGINE_ID, SMOKE_FENS, EngineError, EngineVersion, UciProcess, list_versions,
                         read_active, verify_engine, write_active)
from movegen import Movegen, MovegenError, MovegenUnavailable


def fail(message: str) -> None:
    sys.exit(f"Fehler: {message}")


def run(command: list) -> None:
    # Niedrige Prioritaet: die laufende Website (oder ein Training) geht vor.
    prefix = ["nice", "-n", "10"] if shutil.which("nice") else []
    print("  $ " + " ".join(command), flush=True)
    if subprocess.run(prefix + command).returncode != 0:
        fail("Befehl fehlgeschlagen - es wurde nichts veroeffentlicht.")


@contextlib.contextmanager
def deploy_lock(runtime: Path):
    """Zwei gleichzeitige Deployments wuerden sich Build-Verzeichnisse teilen."""
    runtime.mkdir(parents=True, exist_ok=True)
    with open(runtime / "deploy.lock", "w") as handle:
        try:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fail("Es laeuft bereits ein anderes Deployment.")
        yield


def build_movegen(runtime: Path, jobs: int, quick: bool) -> None:
    build = runtime / "build" / "movegen"
    run(["cmake", "-S", str(config.MOVEGEN_SOURCE_DIR), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release"])
    run(["cmake", "--build", str(build), "-j", str(jobs)])
    run([str(build / ("test_movegen" + config.EXE)), *(["--quick"] if quick else [])])
    target = config.movegen_binary(runtime)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".vmg_cli.{os.getpid()}"
    shutil.copy2(build / ("vmg_cli" + config.EXE), temporary)
    os.replace(temporary, target)  # laufende Aufrufe behalten die alte Datei
    print(f"Zuggenerator installiert: {target}")


def ensure_movegen(runtime: Path, jobs: int) -> Movegen:
    if not config.movegen_binary(runtime).exists():
        build_movegen(runtime, jobs, quick=True)
    return Movegen(config.movegen_binary(runtime))


def build_adapter(runtime: Path, jobs: int, name: str, defines: dict) -> Path:
    build = runtime / "build" / name
    run(["cmake", "-S", str(config.ADAPTER_SOURCE_DIR), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
         f"-DREPO={config.REPO_DIR}", *[f"-D{key}={value}" for key, value in defines.items()]])
    run(["cmake", "--build", str(build), "-j", str(jobs)])
    return build / "engine_uci"


GENERALIZED_DIR = config.REPO_DIR / "nnue-chess" / "generalized"


def _install(source: Path, target: Path) -> None:
    """Atomar ersetzen: laufende Suchen behalten die alte Datei."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".{target.name}.{os.getpid()}"
    shutil.copy2(source, temporary)
    os.replace(temporary, target)


def _install_net(source: Path, folder: Path, info: dict, policy: Path | None,
                 insights: Path | None = None) -> None:
    _install(source, folder / "net.gnn")
    if insights:
        _install(insights, folder / "insights.json")
    else:
        (folder / "insights.json").unlink(missing_ok=True)
    if policy:
        _install(policy, folder / "policy.pol")
    else:
        (folder / "policy.pol").unlink(missing_ok=True)  # kein veraltetes Fokus-Netz stehen lassen
    temporary = folder / f".info.json.{os.getpid()}"
    temporary.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, folder / "info.json")


def _remove_net(folder: Path) -> None:
    for name in ("net.gnn", "policy.pol", "insights.json"):
        (folder / name).unlink(missing_ok=True)


def run_candidate(directory: Path) -> tuple | None:
    """(Netz, Fokus-Netz, Info, Regeln) eines Trainingslaufs - der eigene Stand
    oder ein neuerer vom anderen Rechner unter incoming/ (train_top3.py),
    je nachdem, wo mehr trainiert wurde. None, wenn noch nichts trainiert ist."""
    sys.path.insert(0, str(GENERALIZED_DIR))
    import pipeline

    candidates = []
    for base in (directory, directory / "incoming"):
        state = pipeline.read_state(base / "state.json")
        if not state:
            continue
        stamp = pipeline.trained_positions(state, base / "history.csv")
        if base == directory:
            net = directory / state["best"]
            policy = directory / state["policy"] if state.get("policy") else None
            changed = state["best"] != "nets/start.gnn" or state.get("policy") not in (None, "nets/start.pol")
        else:
            net = base / "best.gnn"
            policy = base / "best.pol" if (base / "best.pol").is_file() else None
            changed = stamp > 0
        if not changed or not net.is_file() or (policy and not policy.is_file()):
            continue
        info = {"name": str(state.get("name", directory.name)), "rounds": int(state.get("round", 0)),
                "vs_rules": state.get("vs_rules"), "trained_positions": stamp,
                # False: die Website spielt mit der Regel-Bewertung, bis das Netz
                # deutlich staerker ist (das Fokus-Netz nutzt sie immer)
                "use_net": pipeline.net_worth_publishing(state)}
        candidates.append((stamp, base != directory, net, policy, info, state["rules"]))
    if not candidates:
        return None
    _, _, net, policy, info, rules = max(candidates, key=lambda c: (c[0], c[1]))
    return net, policy, info, rules


def command_variants(runtime: Path, movegen: Movegen, args) -> None:
    """Computergegner fuer eigene Spiele: Programm bauen und die Netze
    veroeffentlichen (Startnetze und alles, was die Self-Play-Pipeline trainiert
    hat). Jedes Netz muss vorher in seinem Spiel einen erlaubten Zug liefern.
    Ebenso wird geprueft, ob das Programm ohne Netz spielen kann - nur dann
    bekommen noch nicht trainierte Spiele die Bewertung nach den Regeln."""
    import variant_engine

    engine = variant_engine.VariantEngine(runtime)
    if not args.nets_only or not engine.binary.exists():
        build = runtime / "build" / "variant_engine"
        run(["cmake", "-S", str(GENERALIZED_DIR), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release"])
        run(["cmake", "--build", str(build), "--target", "play", "-j", str(args.jobs)])
        _install(build / ("play" + config.EXE), engine.binary)
        print(f"Computergegner installiert: {engine.binary}")

    start = GENERALIZED_DIR / "nets" / "round1.gnn"
    if not start.exists():
        fail(f"Startnetz fehlt: {start}")
    start_policy = GENERALIZED_DIR / "nets" / "start.pol"
    candidates = [("start", start, start_policy if start_policy.is_file() else None, {"name": "Startnetz"}, None)]
    directories = sorted(path for path in (GENERALIZED_DIR / "runs").glob("*") if path.is_dir())
    for directory in directories:
        if directory.name.endswith("-quick") or directory.name.startswith("_"):
            continue  # Probelaeufe werden nie veroeffentlicht
        found = run_candidate(directory)
        if found:
            net, policy, info, rules = found
            candidates.append((variant_engine.rules_key(rules), net, policy, info, rules))

    # kleines 5x5-Testspiel (Koenig und Turm) fuer das Startnetz
    test_game = ("variant 5 5 2 2 type 1 0 0 0 0 0 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 0 "
                 "type 0 0 0 0 0 0 4 0 4 0 4 0 4 0 4 0 4 0 4 0 4 0 0 start 2 0 2 0 1 0 0")
    def check_moves(net, policy: Path | None, protocol: str) -> dict:
        """Jede Spielstufe muss in diesem Spiel einen erlaubten Zug liefern."""
        state = movegen.variant_state(" ".join(protocol.split()), [])
        legal = [move[:4] for move in state["legal"]]
        for level in variant_engine.LEVELS:
            answer = engine.run(net, policy, protocol, [], 100, level)
            if answer["move"] not in legal:
                raise EngineError(f"verbotener Zug auf Stufe {level}: {answer['move']}")
        return answer

    # Ein aelteres Programm (--nets-only) kennt "--net hand" noch nicht: dann
    # spielen untrainierte Spiele wie bisher mit dem Startnetz.
    try:
        check_moves(variant_engine.RULES_ONLY, start_policy if start_policy.is_file() else None, test_game)
        rules_only = True
    except (EngineError, MovegenError) as error:
        rules_only = False
        print(f"Hinweis: ohne Netz kann dieses Programm nicht spielen ({error}) - es bleibt beim Startnetz.")
    candidates[0][3]["hand"] = rules_only
    try:  # kann das Programm analysieren und mit Abwechslung spielen?
        found = engine.run(candidates[0][1], None, test_game, [], 300, "stark", extra=("--analyse", "3"))
        state = movegen.variant_state(" ".join(test_game.split()), [])
        legal = [move[:4] for move in state["legal"]]
        if len(found["lines"]) != min(3, len(legal)) or not all(line["moves"][0] in legal for line in found["lines"]):
            raise EngineError(f"unerwartete Antwort {found}")
        varied = engine.run(candidates[0][1], None, test_game, [], 200, "stark", extra=("--variety", "30"))
        if varied["move"] not in legal:
            raise EngineError(f"verbotener Zug mit --variety: {varied['move']}")
        candidates[0][3]["analyse"] = True
    except (EngineError, MovegenError, KeyError) as error:
        candidates[0][3]["analyse"] = False
        print(f"Hinweis: dieses Programm kann nicht analysieren ({error})")
    try:  # kann das Programm mit mehreren Kernen rechnen?
        engine.run(candidates[0][1], None, test_game, [], 200, "stark", threads=2)
        candidates[0][3]["threads"] = True
        # Dauerlauf mit behaltener Merktabelle (vplay --serve)
        session = variant_engine.Session(engine._command(candidates[0][1], None, 2) + ["--serve"],
                                         " ".join(test_game.split()), ())
        try:
            first = session.ask("go 200 stark history 0", 30)
            session.ask(f"ponder 2 {variant_engine.history_text([first['move']])}", 10)
            time.sleep(0.5)
            candidates[0][3]["serve"] = (session.ask("ponder 1 history 0", 10).get("pondered", 0) > 0)
        finally:
            session.close()
    except (EngineError, MovegenError) as error:
        candidates[0][3]["threads"] = False
        print(f"Hinweis: mit mehreren Kernen rechnet dieses Programm nicht ({error})")

    for key, net, policy, info, rules in candidates:
        test_rules = rules or test_game
        folder = runtime / "variant_nets" / key
        # die Einblicke liegen neben dem Netz: im Lauf selbst oder unter incoming/
        base = net.parent.parent if net.parent.name == "nets" else net.parent
        insights = base / "insights.json" if rules and (base / "insights.json").is_file() else None
        _install_net(net, folder, info, policy, insights)
        unused = rules_only and info.get("use_net") is False
        try:
            # das Netz selbst pruefen, auch wenn die Website es noch nicht benutzt
            answer = check_moves(folder / "net.gnn", engine.policy_for(test_rules), test_rules)
            if unused:
                answer = check_moves(variant_engine.RULES_ONLY, engine.policy_for(test_rules), test_rules)
        except (EngineError, MovegenError) as error:
            _remove_net(folder)  # kaputtes Netz nicht anbieten
            fail(f"Netz {info['name']} bestand den Testzug nicht: {error}")
        rounds = f", {info['rounds']} Runden" if info.get("rounds") else ""
        focus = "" if policy else ", mit dem allgemeinen Fokus-Netz" if start_policy.is_file() else ", ohne Fokus-Netz"
        note = ""
        if unused:
            note = " - gespielt wird vorerst mit der Regel-Bewertung, das Netz ist noch nicht deutlich staerker"
        elif rules_only and key == "start":
            note = " - noch nicht trainierte Spiele nutzen die Regel-Bewertung"
        print(f"Netz veroeffentlicht: {info['name']}{rounds}{focus}{note}  (Tiefe {answer['depth']} im Testzug)")


def git_info() -> dict:
    def git(*args: str) -> str:
        done = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(config.REPO_DIR), *args],
                              capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else ""

    try:
        commit = git("rev-parse", "--short", "HEAD")
        dirty = bool(git("status", "--porcelain", "--", "toMateTo_engine", "nnue-chess/engine", "nnue-chess/include",
                         "website/engine_adapters"))
    except OSError:
        return {}
    return {"commit": commit, "dirty": dirty} if commit else {}


def publish(runtime: Path, movegen: Movegen, args, engine_type: str, files: dict, command: list,
            arch: str = "") -> None:
    engine_id = args.id or f"{engine_type}-{datetime.datetime.now():%Y%m%d-%H%M%S}"
    if not ENGINE_ID.fullmatch(engine_id):
        fail("ID darf nur Buchstaben, Ziffern, '.', '_' und '-' enthalten (max. 64 Zeichen).")
    engines = runtime / "engines"
    engines.mkdir(parents=True, exist_ok=True)
    final = engines / engine_id
    if final.exists():
        fail(f"Version '{engine_id}' gibt es schon. Versionen werden nie ueberschrieben.")

    staging = engines / f".staging-{engine_id}-{os.getpid()}"
    staging.mkdir()
    try:
        for destination, source in files.items():
            target = staging / destination
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        os.chmod(staging / command[0], 0o755)
        metadata = {
            "name": args.name or engine_id,
            "note": args.note or "",
            "type": engine_type,
            "arch": arch,
            "created": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "command": command,
            "git": git_info(),
        }
        (staging / "engine.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

        print("Pruefe die neue Version (Start + Testzuege) ...", flush=True)
        process = UciProcess(EngineVersion.load(staging, engine_id))
        try:
            verify_engine(process, movegen)
        finally:
            process.close()
        os.rename(staging, final)
    except (EngineError, MovegenError, MovegenUnavailable, OSError) as error:
        shutil.rmtree(staging, ignore_errors=True)
        fail(f"{error}\nEs wurde nichts veroeffentlicht.")
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    print(f"Veroeffentlicht: {engine_id}")
    if args.activate:
        write_active(runtime, engine_id)
        print("Aktiviert - eine laufende Website schaltet in wenigen Sekunden um.")
    else:
        print(f"Noch nicht aktiv. Umschalten: python3 deploy_engine.py activate {engine_id}  (oder Admin-Seite)")


def parse_arch(text: str) -> list:
    try:
        parts = [int(p) for p in text.split(",")]
    except ValueError:
        parts = []
    if len(parts) != 4 or any(p < 1 or p > 4096 for p in parts):
        fail("--arch erwartet vier Zahlen: ACC,H1,H2,H3 (z.B. 512,64,32,32)")
    return parts


def parse_buckets(spec: str) -> list:
    buckets = []
    for entry in spec.split(","):
        pieces, separator, path = entry.strip().partition(":")
        pieces, at, balance = pieces.partition("@")  # wahlweise Materialunterschied: @VON..BIS
        low, dash, high = pieces.partition("-")
        if (not separator or not dash or not low.isdigit() or not high.isdigit()
                or (at and not re.fullmatch(r"~?-?\d+\.\.-?\d+", balance))):
            fail(f"--net-buckets: '{entry}' hat nicht die Form MIN-MAX[@VON..BIS]:PFAD")
        buckets.append((int(low), int(high), at + balance, Path(path).expanduser()))
    return buckets


def command_nnue(runtime: Path, args) -> None:
    acc, h1, h2, h3 = parse_arch(args.arch)
    if bool(args.net) == bool(args.net_buckets):
        fail("Genau eines angeben: --net oder --net-buckets")
    buckets = parse_buckets(args.net_buckets) if args.net_buckets else [(2, 32, "", Path(args.net).expanduser())]
    for *_, path in buckets:
        if not path.is_file():
            fail(f"Netz nicht gefunden: {path}")
    tablebases = None
    if args.tablebases:
        tablebases = Path(args.tablebases).expanduser().resolve()
        if not tablebases.is_dir() or not any(tablebases.glob("*.rtbw")):
            fail(f"Keine Syzygy-Dateien (*.rtbw) in {tablebases}")

    movegen = ensure_movegen(runtime, args.jobs)
    binary = build_adapter(runtime, args.jobs, f"nnue-{acc}-{h1}-{h2}-{h3}",
                           {"ENGINE": "nnue", "NNUE_ACC_SIZE": acc, "NNUE_H1": h1, "NNUE_H2": h2, "NNUE_H3": h3})
    # Netze werden in die Version kopiert: weiteres Training kann die Originale
    # ueberschreiben, ohne eine veroeffentlichte Version zu veraendern.
    files = {"engine_uci": binary}
    spec = []
    for number, (low, high, balance, path) in enumerate(buckets):
        # mit Materialunterschied teilen sich mehrere Netze dieselbe Figurenzahl
        destination = f"nets/bucket_{low}_{high}{f'_{number}' if balance else ''}.nnue"
        files[destination] = path
        spec.append(f"{low}-{high}{balance}:{destination}")
    command = ["engine_uci", "--net-buckets", ",".join(spec)]
    if tablebases:
        command += ["--tablebase-dir", str(tablebases)]  # gross, deshalb nicht kopiert
    publish(runtime, movegen, args, "nnue", files, command, arch=args.arch)


def command_analysis(runtime: Path, args) -> None:
    """Das Analyseprogramm fuer Schach bauen: derselbe Adapter wie die NNUE-
    Version, mit deren Netzen. Die spielenden Versionen bleiben unveraendert."""
    nnue = {key: v for key, v in list_versions(runtime / "engines").items() if v.type == "nnue"}
    active = read_active(runtime)
    chosen = args.version or (active if active in nnue else "")
    if not chosen and nnue:
        chosen = sorted(nnue.values(), key=lambda v: (v.created, v.id))[-1].id
    if chosen not in nnue:
        fail("Keine passende NNUE-Version installiert (python3 deploy_engine.py nnue ...).")
    version = nnue[chosen]
    acc, h1, h2, h3 = parse_arch(version.arch)
    movegen = ensure_movegen(runtime, args.jobs)
    binary = build_adapter(runtime, args.jobs, f"analyse-{acc}-{h1}-{h2}-{h3}",
                           {"ENGINE": "nnue", "NNUE_ACC_SIZE": acc, "NNUE_H1": h1, "NNUE_H2": h2, "NNUE_H3": h3})
    print(f"Pruefe die Analyse mit den Netzen von {chosen} ...", flush=True)
    try:
        process = UciProcess(chess_analyst.analyst_version(version, binary.resolve()))
        try:
            for fen in SMOKE_FENS:
                legal = movegen.position(fen)["legal_uci"]
                found = process.analyse(fen, 150, 3)
                if len(found) != min(3, len(legal)):
                    fail(f"Analyse liefert {len(found)} statt {min(3, len(legal))} Zuege: {fen}")
                if len({line["moves"][0] for line in found}) != len(found):
                    fail(f"Analyse nennt einen Zug doppelt: {fen}")
                for line in found:  # jede Variante muss spielbar sein
                    position = fen
                    for move in line["moves"]:
                        position = movegen.position(position, move)["fen"]
        finally:
            process.close()
    except (EngineError, MovegenError) as error:
        fail(f"{error}\nEs wurde nichts installiert.")
    _install(binary, runtime / "bin" / "analyse_uci")
    temporary = runtime / "bin" / f".analyse_uci.json.{os.getpid()}"
    temporary.write_text(json.dumps({"arch": version.arch, "tested_with": chosen}), encoding="utf-8")
    os.replace(temporary, runtime / "bin" / "analyse_uci.json")
    print(f"Analyse fuer Schach installiert (Netze wie die aktive NNUE-Version, geprueft mit {chosen})")


def command_classic(runtime: Path, args) -> None:
    movegen = ensure_movegen(runtime, args.jobs)
    binary = build_adapter(runtime, args.jobs, "classic", {"ENGINE": "classic"})
    publish(runtime, movegen, args, "classic", {"engine_uci": binary}, ["engine_uci"])


def command_uci(runtime: Path, args) -> None:
    binary = Path(args.binary).expanduser().resolve()
    if not binary.is_file():
        fail(f"Programm nicht gefunden: {binary}")
    movegen = ensure_movegen(runtime, args.jobs)
    files = {"engine_uci": binary}
    for extra in args.file:
        path = Path(extra).expanduser()
        if not path.is_file():
            fail(f"Datei nicht gefunden: {path}")
        files[path.name] = path
    publish(runtime, movegen, args, "uci", files, ["engine_uci", *args.arg])


def command_list(runtime: Path) -> None:
    versions = sorted(list_versions(runtime / "engines").values(), key=lambda v: (v.created, v.id))
    active = read_active(runtime)
    if not versions:
        print("Noch keine Versionen.")
    for version in versions:
        marker = "*" if version.id == active else " "
        print(f"{marker} {version.id:32} {version.type:8} {version.arch:14} {version.created:21} {version.note}")


def command_activate(runtime: Path, args) -> None:
    versions = list_versions(runtime / "engines")
    if args.engine_id not in versions:
        fail(f"Unbekannte Version: {args.engine_id}")
    try:
        process = UciProcess(versions[args.engine_id])
        try:
            verify_engine(process, ensure_movegen(runtime, args.jobs))
        finally:
            process.close()
    except (EngineError, MovegenUnavailable) as error:
        fail(f"{error}\nNicht umgeschaltet.")
    write_active(runtime, args.engine_id)
    print(f"{args.engine_id} ist aktiv.")


def main() -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                        help="parallele Compiler-Prozesse")
    release = argparse.ArgumentParser(add_help=False)
    release.add_argument("--id", help="eigene Versions-ID (sonst Typ + Zeitstempel)")
    release.add_argument("--name", help="Anzeigename auf der Website")
    release.add_argument("--note", help="Notiz, z.B. womit trainiert wurde")
    release.add_argument("--activate", action="store_true", help="nach bestandener Pruefung umschalten")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    movegen = commands.add_parser("movegen", parents=[common], help="Zuggenerator bauen, testen, installieren")
    movegen.add_argument("--quick", action="store_true", help="kuerzere Tests (z.B. auf dem Pi)")
    variant_cmd = commands.add_parser("variants", parents=[common],
                                      help="Computergegner fuer eigene Spiele und trainierte Netze installieren")
    variant_cmd.add_argument("--nets-only", action="store_true", help="nur neu trainierte Netze veroeffentlichen")
    analysis = commands.add_parser("analysis", parents=[common], help="Analyse fuer Schach bauen")
    analysis.add_argument("--version", help="NNUE-Version (sonst die aktive bzw. neueste)")
    commands.add_parser("classic", parents=[common, release], help="klassische Engine aus toMateTo_engine/")
    nnue = commands.add_parser("nnue", parents=[common, release], help="NNUE-Engine aus nnue-chess/")
    nnue.add_argument("--arch", required=True, help="ACC,H1,H2,H3 - wie beim Training")
    nnue.add_argument("--net", help="ein Netz fuer alle Stellungen")
    nnue.add_argument("--net-buckets", help="MIN-MAX:PFAD,... (muss 2..32 lueckenlos abdecken)")
    nnue.add_argument("--tablebases", help="Verzeichnis mit Syzygy-Dateien")
    other = commands.add_parser("uci", parents=[common, release], help="beliebiges fertiges UCI-Programm")
    other.add_argument("--binary", required=True)
    other.add_argument("--arg", action="append", default=[], help="Startargument (mehrfach moeglich)")
    other.add_argument("--file", action="append", default=[], help="Zusatzdatei (mehrfach moeglich)")
    commands.add_parser("list", parents=[common], help="Versionen anzeigen")
    activate = commands.add_parser("activate", parents=[common], help="Version pruefen und aktivieren")
    activate.add_argument("engine_id")

    args = parser.parse_args()
    runtime = config.runtime_dir()
    if args.command == "list":
        command_list(runtime)
        return
    with deploy_lock(runtime):
        if args.command == "movegen":
            build_movegen(runtime, args.jobs, args.quick)
        elif args.command == "variants":
            command_variants(runtime, ensure_movegen(runtime, args.jobs), args)
        elif args.command == "analysis":
            command_analysis(runtime, args)
        elif args.command == "classic":
            command_classic(runtime, args)
        elif args.command == "nnue":
            command_nnue(runtime, args)
        elif args.command == "uci":
            command_uci(runtime, args)
        elif args.command == "activate":
            command_activate(runtime, args)


if __name__ == "__main__":
    main()
