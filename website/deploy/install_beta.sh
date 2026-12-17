#!/usr/bin/env bash
# Passwortgeschuetzte Vorschau (Beta) NEBEN der echten Seite auf dem Pi einrichten.
#
#     cd ~/tomateto-beta && bash website/deploy/install_beta.sh [--password-stdin] [--name tomateto-beta] [--port 8081]
#
# Die Vorschau bekommt einen eigenen Ordner (den Code dorthin: push_to_pi.sh benutzer@pi tomateto-beta),
# eigene Daten (website/runtime), einen eigenen Dienst und einen eigenen Port. Die echte Seite (Dienst
# tomateto-web, Port 8080, /etc/tomateto.env) und der Tunnel werden nicht angefasst. Jede Anfrage braucht
# erst das Vorschau-Passwort (preview_gate.py); Konten und Partien der echten Seite gibt es hier nicht.
#
# Vorher muessen in diesem Ordner gebaut sein (wie bei install_pi.sh):
#     cd website && python3 deploy_engine.py movegen --quick && python3 deploy_engine.py variants
# und es muss eine Engine geben (website/runtime/engines + runtime/active), z.B. aus der echten Seite:
#     cp -a ~/toMateTo/website/runtime/engines ~/toMateTo/website/runtime/active website/runtime/
#
# Ohne --password-stdin fragt das Skript nach dem Passwort. Erneutes Ausfuehren setzt das Passwort neu
# und schaltet die aktuelle Version ein.
set -euo pipefail

WEBSITE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME=tomateto-beta
PORT=8081
FROM_STDIN=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --name) NAME="${2:?--name braucht einen Namen}"; shift 2 ;;
        --port) PORT="${2:?--port braucht eine Zahl}"; shift 2 ;;
        --password-stdin) FROM_STDIN=1; shift ;;
        *) echo "Unbekannte Option: $1" >&2; exit 1 ;;
    esac
done
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "Ungueltiger Port: $PORT" >&2; exit 1; }
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "Ungueltiger Name: $NAME" >&2; exit 1; }
if [[ "$NAME" == "tomateto-web" || "$PORT" == "8080" ]]; then
    echo "Name und Port der echten Seite (tomateto-web, 8080) sind tabu." >&2
    exit 1
fi
if [[ $EUID -eq 0 ]]; then
    echo "Bitte als normaler Benutzer starten (sudo wird nur wo noetig benutzt)." >&2
    exit 1
fi
if [[ "$WEBSITE" =~ [[:space:]\|] ]]; then
    echo "Der Ordnerpfad darf keine Leerzeichen enthalten: $WEBSITE" >&2
    exit 1
fi
cd "$WEBSITE"
[[ -f preview_gate.py ]] || { echo "preview_gate.py fehlt - falsche Version des Codes?" >&2; exit 1; }
[[ -x runtime/bin/vmg_cli ]] || { echo "Zuggenerator fehlt: python3 deploy_engine.py movegen --quick" >&2; exit 1; }
[[ -f runtime/active ]] || { echo "Keine aktive Engine in runtime/ (siehe Kopfzeilen dieses Skripts)." >&2; exit 1; }
# der Port darf nicht schon belegt sein - ausser von dieser Vorschau selbst
if ss -ltn "( sport = :$PORT )" | grep -q LISTEN && ! systemctl is-active --quiet "$NAME"; then
    echo "Port $PORT ist schon belegt." >&2
    exit 1
fi

echo "== Passwort"
if (( FROM_STDIN )); then
    IFS= read -r PASSWORD
    PASSWORD="${PASSWORD%$'\r'}"   # aus Windows kommt oft ein Zeilenende mit
else
    read -r -s -p "Passwort der Vorschau: " PASSWORD
    echo
fi
HASHLINE=$(printf '%s\n' "$PASSWORD" | python3 -B preview_password.py --stdin)
unset PASSWORD
sudo install -m 600 /dev/null "/etc/$NAME.env"
{
    echo "TOMATETO_PREVIEW=1"
    echo "$HASHLINE"
    # Die Vorschau stellt nur die Seite bereit: nie trainieren, nicht vorausrechnen, hoechstens eine Suche.
    echo "TOMATETO_TRAINING_ALLOWED=0"
    echo "TOMATETO_PONDER=0"
    echo "TOMATETO_IDLE_TRAINING=0"
    echo "TOMATETO_MAX_SEARCHES=1"
    echo "TOMATETO_MAX_ENGINE_GAMES=1"
    # Die Raetsel liest die Seite beim Start aus diesem Ordner (die eingefrorene Version enthaelt ihn nicht).
    echo "TOMATETO_PUZZLES_DIR=$WEBSITE/puzzles"
    # Der Tunnel (cloudflared) laeuft auf diesem Rechner: nur seine Angaben gelten (Absender, https).
    echo "TOMATETO_TRUST_PROXY=1"
} | sudo tee "/etc/$NAME.env" > /dev/null

echo "== Version der Website vorbereiten"
# Wie deploy_site.py, aber ohne Tests (die laufen beim Entwickeln auf dem PC): Kopie einfrieren und vormerken.
python3 -B - <<'PY'
import config, releases
runtime = config.runtime_dir()
release = releases.make_release(runtime)
previous = releases.read_pointer(runtime)
if previous:
    releases.write_pointer(runtime, "previous", previous)
releases.write_pointer(runtime, "current", release)
print("Version", release, "vorgemerkt")
PY

echo "== Dienst einrichten"
sed -e "s|@NAME@|$NAME|g" -e "s|@USER@|$(id -un)|g" -e "s|@WEBSITE@|$WEBSITE|g" -e "s|@PORT@|$PORT|g" \
    deploy/tomateto-beta.service.template | sudo tee "/etc/systemd/system/$NAME.service" > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable "$NAME" > /dev/null 2>&1
sudo systemctl restart "$NAME"
echo "gestartet; warte, bis die Seite antwortet (beim ersten Mal liest sie die Raetsel ein) ..."
code=000
for _ in $(seq 1 90); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" || true)
    [[ "$code" == "401" ]] && break
    sleep 2
done
echo "Antwort ohne Passwort: HTTP $code (soll 401 sein)"
sudo systemctl --no-pager --lines=8 status "$NAME" || true
echo
echo "Fertig:  http://$(hostname):$PORT   (Passwort wie eingegeben)"
echo "Logs:    journalctl -u $NAME -f"
echo "Passwort aendern: dieses Skript noch einmal ausfuehren."
echo "Oeffentlich wird die Vorschau erst durch den Tunnel (Regel fuer Port $PORT in /etc/cloudflared/config.yml, siehe README)."
