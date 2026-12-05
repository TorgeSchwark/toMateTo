#!/usr/bin/env bash
# Einmalige Einrichtung auf dem Raspberry Pi (Raspberry Pi OS 64-bit):
#
#     bash website/deploy/install_pi.sh [--port 8080]
#
# Installiert die Werkzeuge, baut Zuggenerator und klassische Engine und
# richtet den Dienst "tomateto-web" ein, der beim Booten startet. Erneutes
# Ausfuehren ist unschaedlich (Passwort und Engine-Versionen bleiben).
set -euo pipefail

WEBSITE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT=8080
while [[ $# -gt 0 ]]; do
    case "$1" in
        --port) PORT="${2:?--port braucht eine Zahl}"; shift 2 ;;
        *) echo "Unbekannte Option: $1" >&2; exit 1 ;;
    esac
done
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "Ungueltiger Port: $PORT" >&2; exit 1; }
if [[ $EUID -eq 0 ]]; then
    echo "Bitte als normaler Benutzer starten (sudo wird nur wo noetig benutzt)." >&2
    exit 1
fi
if [[ "$WEBSITE" =~ [[:space:]\|] ]]; then
    echo "Der Ordnerpfad darf keine Leerzeichen enthalten: $WEBSITE" >&2
    exit 1
fi
if [[ "$(uname -m)" != "aarch64" ]]; then
    echo "Hinweis: empfohlen ist das 64-bit Raspberry Pi OS (gefunden: $(uname -m))."
fi

echo "== Pakete =="
sudo apt-get update
sudo apt-get install -y g++ cmake make python3 rsync

cd "$WEBSITE"
echo "== Zuggenerator bauen und testen =="
python3 deploy_engine.py movegen --quick --jobs 2

if python3 deploy_engine.py list | grep -q '^\*'; then
    echo "Eine Engine-Version ist schon aktiv - bleibt so."
else
    echo "== Klassische Engine bauen =="
    python3 deploy_engine.py classic --jobs 2 --note "erste Installation" --activate
fi

echo "== Computergegner fuer eigene Spiele =="
python3 deploy_engine.py variants --jobs 2

if [[ "$(uname -m)" == "aarch64" && -f ../nnue-chess/tests/run_simd_arm.sh ]]; then
    echo "== NEON-Rechenkerne gegen den Skalar-Code pruefen =="
    bash ../nnue-chess/tests/run_simd_arm.sh
fi

echo "== Admin-Passwort =="
if sudo test -f /etc/tomateto.env; then
    echo "/etc/tomateto.env gibt es schon - bleibt so."
else
    read -r -s -p "Passwort fuer die Admin-Seite (leer = Seite gesperrt): " PASSWORD
    echo
    if [[ "$PASSWORD" == *'"'* || "$PASSWORD" == *'\'* ]]; then
        echo 'Bitte ein Passwort ohne " und \ waehlen.' >&2
        exit 1
    fi
    # Erst mit Rechten 600 anlegen, dann fuellen - nie fuer andere lesbar.
    sudo install -m 600 /dev/null /etc/tomateto.env
    printf 'TOMATETO_ADMIN_PASSWORD="%s"\n' "$PASSWORD" | sudo tee /etc/tomateto.env > /dev/null
    # Bei wenig RAM nur eine Suche gleichzeitig (150-300 MB je Engine-Prozess).
    if (( $(awk '/MemTotal/ {print $2}' /proc/meminfo) < 3000000 )); then
        echo 'TOMATETO_MAX_SEARCHES=1' | sudo tee -a /etc/tomateto.env > /dev/null
    fi
fi

# Der Pi stellt nur die Webseite bereit: trainiert wird auf dem PC. Auf dem Pi
# ist Training gesperrt. Vorausrechnen ist aus; einschalten kann man es auf der
# Admin-Seite (nur mit aktivem Kuehler). Schon gesetzte Werte bleiben.
# TRUST_PROXY gilt nur fuer Verbindungen von diesem Rechner selbst, also fuer
# einen Tunnel (cloudflared). Aus dem Heimnetz aendert sich dadurch nichts.
for SETTING in TOMATETO_TRAINING_ALLOWED=0 TOMATETO_PONDER=0 TOMATETO_IDLE_TRAINING=0 TOMATETO_TRUST_PROXY=1; do
    sudo grep -q "^${SETTING%%=*}=" /etc/tomateto.env \
        || echo "$SETTING" | sudo tee -a /etc/tomateto.env > /dev/null
done

echo "== Version der Website vorbereiten =="
# Laeuft der Dienst schon, schaltet deploy_site.py ohne Ausfall um (nach den
# schnellen Tests). Beim ersten Mal wird die Version nur vorgemerkt.
python3 deploy_site.py --quick

echo "== Dienst einrichten =="
sed -e "s|@USER@|$(id -un)|g" -e "s|@WEBSITE@|$WEBSITE|g" -e "s|@PORT@|$PORT|g" \
    deploy/tomateto-web.service.template | sudo tee /etc/systemd/system/tomateto-web.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable tomateto-web
# mit Komma: sonst passte auch "serve.py: laeuft nicht" und der Dienst bliebe aus
if python3 deploy_site.py --status | grep -q '^serve.py: laeuft,'; then
    echo "Der Dienst laeuft schon - er bleibt an."
else
    sudo systemctl restart tomateto-web
fi
sleep 3
sudo systemctl --no-pager --lines=10 status tomateto-web || true

echo
echo "Fertig:  http://$(hostname).local:$PORT   (Admin: /admin, Benutzer admin)"
echo "Logs:    journalctl -u tomateto-web -f"
echo "Updates: Code mit push_to_pi.sh uebertragen, dann hier: cd $WEBSITE && python3 deploy_site.py"
