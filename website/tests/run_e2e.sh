#!/usr/bin/env bash
# Startet die Black-Box-Tests der Website (Playwright + pytest).
# Richtet beim ersten Aufruf alles selbst ein: venv, Chromium, Laufzeit (Zuggenerator, Engine).
#
#   website/tests/run_e2e.sh                 # alle schnellen Tests (wie im Pre-Commit-Hook)
#   website/tests/run_e2e.sh -m ""           # alle Tests, auch die langsamen
#   website/tests/run_e2e.sh -k rochade      # nur passende Tests
#   website/tests/run_e2e.sh --headed        # Browser sichtbar
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WEBSITE="$(dirname "$HERE")"
VENV="$HERE/.venv"
E2E="$HERE/e2e"

if [ ! -x "$VENV/bin/python" ]; then
    echo "[e2e] lege $VENV an …"
    python3 -m venv "$VENV"
    "$VENV/bin/pip" install -q --upgrade pip
fi
if ! cmp -s "$E2E/requirements.txt" "$VENV/.requirements.installed" 2>/dev/null; then
    echo "[e2e] installiere Testpakete …"
    "$VENV/bin/pip" install -q -r "$E2E/requirements.txt"
    cp "$E2E/requirements.txt" "$VENV/.requirements.installed"
fi
if ! ls "${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}" 2>/dev/null | grep -q chromium_headless_shell; then
    echo "[e2e] lade Chromium …"
    "$VENV/bin/python" -m playwright install chromium-headless-shell
fi

# Laufzeit der Website (nicht in git) – wie in der README beschrieben
if [ ! -x "$WEBSITE/runtime/bin/vmg_cli" ]; then
    echo "[e2e] baue Zuggenerator …"
    (cd "$WEBSITE" && python3 deploy_engine.py movegen)
fi
if [ ! -s "$WEBSITE/runtime/active" ]; then
    echo "[e2e] baue klassische Engine …"
    (cd "$WEBSITE" && python3 deploy_engine.py classic --activate)
fi

cd "$E2E"
if [ "$#" -eq 0 ]; then
    set -- -m "not slow"
fi
exec "$VENV/bin/python" -m pytest -q -p no:cacheprovider "$@"
