# ToMateTo-Website

Konten, Spiele gegeneinander mit Elo, Spiel gegen die Engine, eigene Spiele mit
frei definierten Figuren und eine Admin-Seite. Nur Python-Standardbibliothek
und C++, ohne SFML. Die alte C++-Website in `engine_server/` bleibt
unverändert.

## Aufbau

```
server.py          Website, API, Zugriffsrechte
accounts.py        Konten, Passwörter (scrypt), Anmeldung
matches.py         Einladungen und Partien gegeneinander
engine_games.py    Partien gegen die Engine mit begrenzten Plätzen
rules.py           Elo-Formel und Spielende
storage.py, db.py  gespeicherte Spiele, Protokoll, Datenbank
donate.py          Prüfung des PayPal-Links
engine_pool.py     Engine-Versionen, UCI-Prozesse, Umschalten im Betrieb
brain.py           Vorausrechnen und Training im Leerlauf
variant_engine*.py Computergegner für eigene Spiele (Spielstufen)
ratings.py         Bewertungen und Bestenliste „Schach 2.0“
export_top.py      Top-Spiele (nur Regeln) für das Nachttraining
static/i18n.js     Sprachwahl; lang-en.js: Englisch; levy.js: Levy-Modus
deploy_engine.py   neue Versionen bauen, prüfen, veröffentlichen
deploy/            Raspberry Pi einrichten, Code übertragen, train_top3
engine_adapters/   UCI-Programme um die klassische und die NNUE-Engine
../variant_movegen/  allgemeiner Zuggenerator (auch die Schachregeln der Website)
runtime/           (nicht in git) engines/, active, bin/vmg_cli, data/tomateto.db
```

## Lokal starten (WSL)

```bash
cd website
python3 deploy_engine.py movegen
python3 deploy_engine.py classic --activate
python3 admin_password.py          # Passwort der Admin-Seite (wirkt sofort)
python3 serve.py --port 8080       # hält die Seite online, siehe unten
```

Dann http://localhost:8080 öffnen. Admin: `/admin`, Benutzer `admin`. Dort
stehen auch die **Statistik** (Konten, Zeit auf der Seite, Besuche, Partien und
Ergebnisse, erstellte und meistgespielte Spiele, Tage im Verlauf) und der
Schalter für den **Levy-Modus**. Die Zeit zählt nur sichtbare Tabs und nur als
Summe je Tag, nie je Person; IP-Adressen werden nicht gespeichert (`stats.py`).

## Aufbau der Seiten

Eine grüne Leiste oben auf jeder Seite (`site.js`) mit fünf Einträgen:
**Gegen die Engine** (`/play`: Spielauswahl mit Standardschach und allen Custom
Games; Schach selbst spielt man unter `/chess`), **Gegen Spieler** (`/lobby`),
**Engine-Duelle** (`/`, die Startseite), **Neues Spiel erstellen** (`/editor`,
als einziger Eintrag rot) und **Account**. Ein Klick auf „ToMateTo“ führt zur
Startseite. Unten stehen Info-Seite (`/about`), Impressum, Datenschutz und ggf.
der Spendenknopf. Alle Seiten sind gleich breit (`.wrap`, 1280 px); lange
Listen scrollen in sich (`.scroll-list`).

* **Startseite = Engine-Turnier.** Vier benannte Engines spielen zehn Partien
  auf dem 10x10-Spiel. Sie werden **einmal auf dem Laptop** gespielt und
  analysiert (`python3 tournament_build.py`, etwa zwei Stunden auf allen
  Kernen) und liegen als Dateien in `runtime/tournament/` (`index.json`,
  `game-N.json`). Die Website rechnet dafür nichts, sie liefert die Dateien
  gepackt aus (`tournament.py`). Der Browser spielt sie jedem Besucher von vorn
  vor, mit zufälliger Pause von 4 bis 10 s je Zug, und fängt nach der letzten
  Partie wieder an. Gezählt werden alle Halbzüge aller Partien. Die Analyse
  (drei beste Züge mit je zwei Folgezügen) erscheint nur, wenn man mit „◀“
  zurückgeht. Auf den Pi kommen die Dateien per `scp` (Ordner
  `runtime/tournament/`), nicht über die Seite.
* **Info-Seite** (`/about`): Text und Bild stellt der Betreiber auf `/admin`
  unter „Info-Seite“ ein (`about.py`; das Bild wird im Browser auf höchstens
  720 Pixel verkleinert).
* **Figuren entdecken** (`/info?game=N`): Figurenstärken, Zugmuster und
  Heatmaps eines geübten Spiels, nichts zum Training selbst.

## Updates ohne Ausfall

Die laufende Seite kommt aus einer eingefrorenen Kopie
(`runtime/releases/<Nummer>/`). Am Code arbeiten ändert also nichts an der
Seite. Eine neue Version geht so online:

```bash
python3 deploy_site.py            # alle Tests (einige Minuten), dann umschalten
python3 deploy_site.py --quick    # dringender Fix: nur die schnellen Tests (< 1 min)
python3 deploy_site.py --rollback # zurück zur Version davor
python3 deploy_site.py --status
```

Getestet wird eine Kopie mit eigenen Testdaten, **die Seite bleibt dabei
online**. Nur wenn alles besteht, startet `serve.py` die neue Version auf
demselben Port, wartet, bis sie bereit ist, und lässt die alte ihre laufenden
Anfragen beenden – ohne abgewiesene Anfrage. Scheitern Tests oder Start,
läuft die alte Version weiter. Stürzt der Server ab, startet `serve.py` ihn neu.
Neu gestartet werden muss nur, wenn sich `serve.py` selbst ändert.

Damit alt und neu kurz nebeneinander laufen können, dürfen Änderungen an der
Datenbank nur **hinzufügen** (neue Tabellen, neue Spalten mit Standardwert).
Zuggenerator, Engines und Netze veröffentlicht weiterhin `deploy_engine.py`,
ebenfalls ohne Neustart.

## Raspberry Pi

Empfohlen: Pi 4 oder 5 mit 64-bit Raspberry Pi OS.

1. Auf dem PC: `bash website/deploy/push_to_pi.sh pi@raspberrypi.local`
2. Auf dem Pi: `cd toMateTo && bash website/deploy/install_pi.sh`

Spätere Updates: Schritt 1, dann auf dem Pi
`cd toMateTo/website && python3 deploy_site.py` (ohne Ausfall).
Admin-Passwort ändern: `python3 admin_password.py`.

Danach läuft der Dienst `tomateto-web` auch nach einem Neustart.
Logs: `journalctl -u tomateto-web -f`.

**Der Pi stellt nur die Webseite bereit.** Trainiert wird auf dem PC:
`install_pi.sh` sperrt das Training dort (`TOMATETO_TRAINING_ALLOWED=0`), auch für
die Admin-Seite. Vorausrechnen ist aus und lässt sich im Admin einschalten, aber
nur mit aktivem Kühler. Ohne Kühler erreicht ein Pi 5 unter Volllast etwa 85 °C
und drosselt.

## Betrieb über die Admin-Seite

`/admin` (Benutzer `admin`, Passwort: `python3 admin_password.py`):

* **Zustand:** Temperatur, Last, Arbeitsspeicher, Speicherplatz, Warnungen zu
  Unterspannung oder Drosselung, fehlgeschlagene Admin-Anmeldungen, zurück zur
  vorigen Version.
* **Betrieb:** Registrierung an oder aus, gleichzeitige Engine-Partien, Verfall
  ohne Zug, Frist für „Sieg beanspruchen“, Vorausrechnen, Training (wo erlaubt),
  Hinweisbanner. Alles gilt sofort.
* **Impressum und Datenschutz:** reiner Text mit Vorlagen (Entwürfe, keine
  Rechtsberatung), öffentlich unter `/impressum` und `/datenschutz`.
* **Sicherungen:** täglich automatisch (die letzten 14 bleiben) oder von Hand.
  Sie lassen sich als zip herunterladen.
* **Konten:** sperren, entsperren, löschen, vorläufiges Passwort. Nutzer löschen
  ihr Konto selbst unter „Konto“. Zurück bleibt eine namenlose Hülle, damit die
  Partien anderer lesbar bleiben.

Nach 5 verschiedenen falschen Admin-Passwörtern ist der Absender 15 Minuten
gesperrt (`admin_guard.py`).

## Öffentlich über einen Cloudflare-Tunnel

Vorher: Admin-Passwort setzen, Impressum und Datenschutz ausfüllen. Dann in
Cloudflare Zero Trust einen Tunnel anlegen, dessen Installationsbefehl auf dem
Pi ausführen (das Token gehört in kein Protokoll und keinen Chat) und zuletzt den
„Public Hostname“ auf `HTTP → localhost:8080` setzen. **Erst dieser letzte
Schritt macht die Seite öffentlich.** `TOMATETO_TRUST_PROXY=1` setzt
`install_pi.sh` schon: Es gilt nur für Verbindungen vom Pi selbst, also für den
Tunnel. Dann zählt dessen `X-Forwarded-For`, das Anmelde-Cookie wird bei HTTPS
„Secure“, und wer über `http` kommt, wird auf `https` umgeleitet (dazu HSTS).
„Always Use HTTPS“ in Cloudflare schadet zusätzlich nicht. Im Heimnetz bleibt die
Seite wie vorher unter `http://…:8080` erreichbar.

## Vorschau mit Passwort (Beta neben der echten Seite)

Eine neue Version lässt sich auf dem Pi zeigen, ohne die echte Seite anzufassen: eigener Ordner
(`~/tomateto-beta`), eigener Dienst `tomateto-beta`, eigener Port 8081 und eine eigene, zunächst leere
Datenbank. Jede Anfrage braucht erst das Vorschau-Passwort (`preview_gate.py`: Anmeldeseite, danach ein
signiertes Cookie für 7 Tage; 5 verschiedene falsche Passwörter sperren den Absender 15 Minuten). Ohne
gesetztes Passwort bleibt alles gesperrt, und Suchmaschinen sind ausgesperrt (`X-Robots-Tag`). Die Vorschau
läuft nachrangig (`nice 15`, höchstens ein Kern, eine Suche, eine Engine-Partie), trainiert nie und rechnet
nicht voraus. Ihre Konten und Partien gibt es nur dort.

1. Code übertragen: `bash website/deploy/push_to_pi.sh benutzer@pi tomateto-beta`
2. Auf dem Pi bauen und eine Engine bereitstellen (siehe Kopfzeilen von `deploy/install_beta.sh`):
   `python3 deploy_engine.py movegen --quick && python3 deploy_engine.py variants` und die Engine aus der
   echten Seite kopieren (`cp -a ~/toMateTo/website/runtime/engines ~/toMateTo/website/runtime/active website/runtime/`).
3. `cd ~/tomateto-beta && bash website/deploy/install_beta.sh` fragt nach dem Passwort, legt
   `/etc/tomateto-beta.env` an (nur der Hash, Modus 600) und startet den Dienst. Dieselbe Zeile noch einmal
   ändert das Passwort und schaltet den neuen Code ein (nur die Vorschau startet dabei neu).
4. Spiele und Turniere vom PC (Dienst vorher stoppen): `python3 deploy/seed_beta.py --export <Laufzeit> > spiele.json`,
   dazu die Ordner `tournament*` aus der Laufzeit; auf dem Pi `python3 deploy/seed_beta.py spiele.json`.
5. Von außen: im lokal verwalteten Tunnel (`/etc/cloudflared/config.yml`) vor `http_status:404` die Regel
   `hostname: beta.<Domain>` → `service: http://127.0.0.1:8081` ergänzen, `cloudflared` neu starten (der Tunnel
   ist dabei einige Sekunden unterbrochen) und in Cloudflare unter DNS einen CNAME `beta` auf
   `<Tunnel-ID>.cfargotunnel.com` anlegen (proxied). Eine eigene Adresse statt eines Unterpfads ist
   Absicht: Cookies und Browserdaten der Vorschau und der echten Seite bleiben getrennt.

Grenze: Der Pi-Kernel hat `cgroup_disable=memory`, `MemoryMax` in der Einheit wirkt dort nicht. Darum steht
`OOMScoreAdjust=500`: Wird der Speicher knapp, trifft es zuerst die Vorschau.

## Konten, Mitspieler und Elo

* Zwei Wege hinein: **als Gast** mit nur einem Namen (ohne Passwort), oder mit
  **Konto** aus Name und Passwort (mindestens 8 Zeichen). Namen sind eindeutig,
  Groß- und Kleinschreibung zählt nicht.
* **Es gibt keine E-Mail-Adressen**, weder gespeichert noch als Fingerabdruck.
  Eine ältere Datenbank wird beim Start umgebaut (Spalte `email_hash` und
  Tabelle `usage_users` fallen weg, die Datei wird neu geschrieben); die Datei
  `mail.key` wird nicht mehr gebraucht und kann gelöscht werden.
* **Gäste** spielen ohne Wertung (auch die Gegner gegen einen Gast bekommen
  keine), geben keine Stimmen ab und legen keine Spiele an. Sie verschwinden
  samt allem nach einem Tag ohne Besuch (`Accounts.cleanup_guests`); wer Partien
  gegen andere hatte, bleibt als namenlose Hülle „Gast“. Aus einem Gast lässt
  sich unter „Account“ ein Konto machen (Passwort wählen, Name und Partien
  bleiben).
* **Die Zeit auf der Seite** wird nur noch als Summe je Tag gezählt, nie je
  Konto. Der Admin sieht weder Registrierungs- noch Besuchszeiten einzelner
  Personen.
* Es gibt keine Passwort-Mail. Auf `/admin` kann man ein vorläufiges Passwort
  erzeugen.
* Passwörter liegen nur als scrypt-Hash in der Datenbank.
* **Mitspieler** (`/lobby`): Liste aller Konten mit Elo und Online-Punkt.
  Spieltyp (Standardschach oder ein gespeichertes Spiel) und Farbe wählen und
  einladen. Der andere bekommt die Anfrage (Zähler in der Kopfleiste) und nimmt
  an oder lehnt ab. **Man kann immer nur eine Anfrage gleichzeitig offen
  haben.** Sie wird frei durch Annehmen, Ablehnen, Zurückziehen oder nach 7
  Tagen. Eingegangene Anfragen zählen nicht dazu.
* **Elo**: Start 1000, K = 32.
  `erwartet = 1 / (1 + 10^((Gegner − ich) / 400))`,
  `neu = alt + 32 · (Ergebnis − erwartet)`, Sieg 1, Remis 0,5, Niederlage 0.
  Gewertet werden **alle Partien zwischen Konten**, auch eigene Spiele.
  Partien gegen die Engine zählen nicht.
* Während einer Partie: Remis anbieten (ein Zug des Gegners lehnt ab),
  Aufgeben, Abbrechen ohne Wertung (nur bevor beide gezogen haben). Zieht der
  Gegner 3 Tage nicht, kann man den Sieg beanspruchen.
* Standardschach endet auch bei dreifacher Stellungswiederholung, nach 50
  Zügen ohne Fortschritt und bei zu wenig Material. In eigenen Spielen gibt es
  diese drei Regeln nicht (Remis dort durch Einigung, Patt oder nach 1000
  Halbzügen).

**Grenze für Partien zwischen Spielern:** höchstens 100 laufende, je Konto 5. Als
laufend zählt eine Partie mit einem Zug in den letzten 30 Minuten. Liegengebliebene
laufen weiter, belegen aber keinen Platz. Ist die Grenze erreicht, lässt sich eine
Einladung gerade nicht annehmen. Sie bleibt offen. Gemessen auf einem Pi 5, Server
auf einem Kern, nachgestellte Browser, Standardschach und 12×12-Spiele gemischt:

| Partien | Anfragen/s | 95 % der Antworten | Last des Kerns |
|---|---|---|---|
| 50 | 70 | 13 ms | 23 % |
| 100 | 141 | 16 ms | 43 % |
| 150 | 212 | 33 ms | 64 % |
| 200 | 281 | 115 ms | 84 % |

Netz und Cloudflare sind dabei nicht mitgemessen.

## Partien gegen die Engine

* Nur angemeldet. **Auf der ganzen Website höchstens 3 gleichzeitig.** Die
  Kopfleiste zeigt, wie viele laufen.
* Jedes Konto belegt höchstens einen Platz; eine neue Partie ersetzt die
  eigene alte.
* Ein Platz wird frei bei Spielende, Aufgeben oder nach 15 Minuten ohne Zug.
  Die Spielseite zählt dafür sichtbar herunter, in den letzten 2 Minuten
  rot. Sind alle Plätze belegt, steht dort, wann ohne weitere Züge einer frei
  wird. Das gilt auch für Partien in eigenen Spielen gegen den Computer. In
  Partien gegeneinander steht dort, wie lange noch, bis der Sieg beansprucht
  werden kann.
* Die Stellung liegt beim Server. Ergebnisse im Admin-Protokoll sind deshalb
  nicht vom Browser erfindbar.

## Dauerhaft rechnen (Vorausrechnen und Training)

Ohne Vorgabe läuft beides auf Rechnern mit mindestens 4 Kernen und 3 GB. Auf dem
Pi ist es aus (siehe *Raspberry Pi*), und Training ist dort gesperrt. Beides ist
sonst auf der Admin-Seite umschaltbar.

* **Vorausrechnen:** Denkt ein Mensch in einer Schachpartie gegen die Engine
  nach, rechnet die Engine in Abschnitten von 0,5 s voraus. Jede Partie behält
  dafür ihren eigenen Engine-Prozess mit gefüllter Suchtabelle. Zuerst sucht
  sie in der Stellung des Menschen und rät so seinen Zug, danach vor allem die
  Antwort darauf. Nach 120 s je Stellung hört sie auf. Zieht der Mensch,
  antwortet derselbe Prozess, spätestens nach einem Abschnitt.
  Gemessen mit der NNUE-Engine auf dem PC (500 ms Antwortzeit, 40 Stellungen):
  bei richtig geratenem Zug im Schnitt etwa 3 Halbzüge tiefer, sonst etwa
  gleich tief. Geraten wurde dabei in 8 von 40 Fällen. Auf dem Pi und gegen
  Menschen ist das noch nicht gemessen.
* Für **eigene Spiele** wird noch nicht vorausgerechnet: Ihr Computergegner
  ist noch ein Programm, das für jeden Zug neu startet.
* **Training im Leerlauf:** Die Self-Play-Pipeline trainiert alle
  gespeicherten Spiele nacheinander (`pipeline.py --watch --publish`). Neue
  Netze spielt die Website sofort. Sie läuft mit `SCHED_IDLE`, bekommt also
  nur Rechenzeit, die sonst niemand will, und wird angehalten, solange jemand
  auf eine Antwort wartet. Ausgabe: `runtime/training.log`. Nach 30 Runden je
  Spiel (oder wenn sich 6 Runden lang nichts verbessert) wartet sie auf neue
  Spiele. Das Training der **Schach**-Netze gehört nicht auf den Pi: Es braucht
  die Grafikkarte des PCs.
* Auf `/admin` steht unter „Engine-Versionen“, was gerade passiert.
* Auf dem Pi bedeutet das Dauerlast auf allen Kernen. **Dafür braucht er einen
  aktiven Kühler** und ein ausreichendes Netzteil, sonst drosselt er sich.
  Speicher: je Partie ein Engine-Prozess (klassisch etwa 150 MB), mit 8 GB
  reicht das.

## Custom Games

**Jedes Konto kann 3 Spiele gespeichert haben, zusammen höchstens 60**
(Standardschach zählt nicht). Wer eines seiner Spiele löscht, hat wieder Platz.
Alle sehen die Liste und können jedes Spiel ausprobieren (beide Farben an einem
Gerät, ohne Wertung) oder jemanden dazu einladen. Laufende Partien haben eine
eigene Kopie der Regeln und bleiben spielbar, wenn das Spiel gelöscht wird.

Unter *Neues Spiel erstellen*: Brettgröße 3–16, bis zu 20 Figuren mit eigenem
Bild. Weiß stellt man auf, Schwarz wird gespiegelt.

Die Bewegung wählt man in einem Zugfeld mit doppelter Brettgröße, in dem die
Figur in der Mitte steht. Das helle Feld innen ist so groß wie das Brett, darum
liegt ein halb so breiter, verblasster Rand (8×8: je 4 Felder, zusammen 16×16).
Im Rand liegen weite Züge, die im Spiel nur vom Brettrand aus gehen, etwa 7
Felder nach links. Bei gerader Brettgröße sind die oberste Reihe und die rechte
Spalte nicht anklickbar, weil keine Figur so weit kommt.

| Einstellung | Bedeutung |
|---|---|
| Gleiten | in 8 Richtungen, je Richtung eigene Weite oder unbegrenzt; wird blockiert |
| Springen | beliebiges Feld, ignoriert Figuren dazwischen |
| Ziehen / Schlagen | beides getrennt einstellbar |
| König | darf nie im Schach stehen; bei mehreren Königen keiner |
| Rochade | König zieht N Felder (Standard 2) Richtung Partner, dieser springt daneben. Der Partner darf auch genau auf dem Zielfeld des Königs stehen. Beide ungezogen, dazwischen frei, König nie auf bedrohtem Feld |
| Bauer: Doppelschritt | solange nie gezogen; beide Felder frei |
| Bauer: En passant | schlägt direkt nach einem Doppelschritt auf das übersprungene Feld (mit seiner normalen Schlagbewegung) |
| Bauer: Promotion | auf der letzten Reihe in jede Figur, die weder König noch Bauer ist |

Spielende: Matt, Patt oder eine Seite ohne Figuren. Die Engine von „Gegen die
Engine“ spielt nur Standardschach; eigene Spiele haben ihren eigenen
Computergegner (unten).

### Erweiterte Regeln

Der Regler **„Erweiterte Regeln“** im Editor blendet weitere Einstellungen
je Figur ein. Ist er aus, sind sie unsichtbar und werden nicht gespeichert
(beim Wiedereinschalten sind sie noch da).

| Einstellung | Bedeutung |
|---|---|
| Eigene Figuren schlagen | darf auf das Feld einer eigenen Figur ziehen und schlägt sie dabei, überall dort, wo sie auch Gegner schlagen darf. Nie den eigenen König |
| Verwandeln beim Schlagen | kommt nach einem Schlag (auch einer eigenen Figur oder en passant) als die gewählte Figur an; freiwillig oder Pflicht |
| Verwandeln beim Ziehen | ebenso bei jedem Zug |
| … „beliebig“ | statt einer festen Zielfigur wählt man beim Zug, wie bei der Umwandlung. Zur Wahl stehen alle Figuren außer König, Bauern, der Figur selbst und solchen, die selbst „beliebig“ wählen |
| Evolution | statt zu ziehen verwandelt sich die Figur auf ihrem Feld in die gewählte Figur (oder „beliebig“). Das ist der ganze Zug; danach zieht sie normal. Nie Pflicht |
| Sperrfelder | frei wählbare Felder rund um die Figur (oben = vorwärts, für Schwarz gespiegelt). Sie wirken nur, solange das Feld **leer** ist: Dann darf **keine** andere Figur, auch keine eigene, darauf ziehen oder hindurchgleiten |
| Abwehrfelder | wie Sperrfelder, aber parteiisch: Figuren des **eigenen Teams** dürfen hindurchgleiten und darauf ziehen, Gegner nicht |

Für beide gilt: Darüber springen geht. Wer auf einem solchen Feld steht, ist **nicht** geschützt und kann ganz
normal geschlagen werden. Die Figur, zu der die Felder gehören, ist selbst nie betroffen.

Genauer:

* Freiwillig heißt: Beim Zug fragt das Brett „Verwandeln?“. Bei Pflicht
  verwandelt sich die Figur ohne Rückfrage. Passen beide Verwandlungen auf
  einen Zug und ist die beim Schlagen Pflicht, gilt diese.
* Verwandlungen sind endgültig. Sie dürfen nie im Kreis führen (A → B → A ist
  verboten, auch über mehrere Figuren). Ein König verwandelt sich nie, und
  keine Figur wird zum König.
* Auf der letzten Reihe geht die Bauernumwandlung vor.
* Eine Verwandlung zählt wie ein Bauernzug als unumkehrbar: Die Zählung für
  die 50-Züge-Regel beginnt neu.
* Ein leeres gesperrtes Feld ist eine **Wand**: nicht hinziehen, **nicht
  hindurchgleiten**, auch kein Doppelschritt hindurch. Die Felder ziehen mit
  ihrer Figur. Bei der Rochade darf weder der Weg noch ein Zielfeld
  geschlossen sein. En passant geht nicht, wenn das Zielfeld geschlossen ist.
  (Bis 3.12. waren auch besetzte Sperrfelder geschützt.)
* Zum Schlagen einer eigenen Figur fragt das Brett immer nach, weil man sie
  vielleicht nur anklicken wollte.

**Der Computergegner** spielt diese Regeln fehlerfrei. Er prüft jeden Zug mit
demselben Zuggenerator. Auch seine **Bewertung** (nach den Regeln oder per
Netz) berücksichtigt die Zusatzregeln beim Wert jeder Figur. Die Zuschläge sind
gesetzte Schätzungen, kein Messergebnis; Training verfeinert sie
(`nnue-chess/generalized/README.md`, *Erweiterte Regeln in der Bewertung*).

Prüfen: `variant_movegen/tests/test_movegen.cpp` (benannte Fälle) und
`variant_movegen/tests/test_extended_rules.py PFAD/vmg_cli` (zweite,
unabhängige Umsetzung der Regeln in Python; in zufälligen Spielen müssen beide
in jeder Stellung dieselben Züge liefern).

### Prüfung beim Speichern

Es gibt **genau einen König** je Seite. In der Startstellung darf keine Figur den
gegnerischen König schlagen können. Der Editor prüft das schon beim Bauen
(`/api/variants/check`) und nennt die angreifende Figur. Dazu kommen Hinweise,
etwa bei einem Matt im ersten Zug. Matt heißt: Der König ist angegriffen, und
kein Zug hilft.

### Zurückblättern und Tipps zum Spiel

In Partien gegen den Computer, gegen Mitspieler und gegen die Engine blättert
die Leiste ⏮ ◀ ▶ ⏭ (auch mit den Pfeiltasten) durch den Verlauf. Das ist nur
zum Ansehen: Währenddessen wird nicht gezogen.

Jedes trainierte Spiel hat unter „Custom Games“ den Knopf **„Tipps zum
Spiel“** (`/info?game=…`): gelernte Figurenstärken, Feld-Karten für Eröffnung,
Mittel- und Endspiel, Hinweise, Partiestatistik, beste erste Züge und
Trainingsverlauf. Zeigt man auf eine Figur, erscheint ihr Zugbild. Untrainierte
Spiele sind als **„Untrainiert“** gekennzeichnet und trotzdem sofort gegen den
Computer spielbar.

### Anzeige beim Spielen

Beim Ausprobieren und in Partien gegen andere zeigt ein Klick auf eine Figur:

* **Auf dem Brett:** **Rot** (hell/dunkel) sind ihre Schlaglinien, also wo sie
  von ihrem Feld aus grundsätzlich schlagen kann. Eigene Figuren halten die
  Linien nicht auf, gegnerische schon. Die Punkte zeigen, wohin sie wirklich
  ziehen darf, ein dunkler Ring, was sie jetzt schlagen kann.
* **Darunter:** was sie jetzt kann und was sie grundsätzlich darf, als Zugbild
  (so ausgerichtet wie das Brett, rot = schlagen) und in Worten, mit den
  Sonderregeln.

Die Seite „Gegen die Engine“ hat diese Anzeige nicht.

## Computergegner für eigene Spiele

**Jedes neue Spiel ist sofort spielbar**, ohne Training. Installiert bzw.
aktualisiert wird mit `python3 deploy_engine.py variants` (auch im laufenden
Betrieb). Man wählt eine Stufe:

| Stufe | so spielt sie | grobe Patzer | gegen Zufallszüge | gegen „nimmt alles Material“ | gegen Materialsuche (2 Halbzüge) |
|---|---|---|---|---|---|
| Anfänger | schaut 1 Halbzug und alle Schläge weit, wählt oft nur einen guten Zug | 12 % | 81 % | 75 % | 18 % |
| Mittel (Standard) | 3 Halbzüge, kaum Zufall | 2 % | 94 % | 88 % | 69 % |
| Stark | volle Suche, 5 s je Zug | 0 % (bei 10 000 Knoten) | 94 % | 94 % | 83 % |

Gemessen an Standardschach, BlizzardChess und 6 Zufallsspielen (Punkte aus je
48 Partien; „grober Patzer“ = Zug, der laut einer viel tieferen Suche
mindestens 2 Bauern verschenkt, 136 Stellungen; Schiedsrichter ist die
Regel-Bewertung, das begünstigt Spieler mit derselben Bewertung etwas). Ob das
für Menschen wirklich „Anfänger“ und „Mittel“ ist, ist **nicht** an Menschen
getestet. Details: `nnue-chess/generalized/README.md`.

**Womit er rechnet:** Ein untrainiertes Spiel nutzt die Bewertung nach den
Spielregeln. Bei gleicher Rechenzeit ist sie stärker als das allgemeine
Startnetz (gemessen 72 Elo) und rechnet doppelt so schnell. Welche Züge sich
zuerst lohnen, sagt ein kleines Fokus-Netz. Nach dem Training nutzt die Website
immer das trainierte Fokus-Netz, das trainierte Bewertungsnetz aber nur, wenn
es die Regel-Bewertung um mindestens 70 Elo schlägt (ungefähr der Nachteil
seiner langsameren Rechnung). `deploy_engine.py` prüft beim Installieren, ob
das Programm ohne Netz spielen kann. Ältere Programme bleiben deshalb beim
Startnetz.

**Ein Prozess je Partie:** Während einer Partie bleibt ein `vplay --serve` offen und behält seine Merktabelle
(rund 55 MB). Höchstens so viele Prozesse bleiben offen, wie Engine-Partien gleichzeitig erlaubt sind
(`TOMATETO_MAX_ENGINE_GAMES`). Eine Sitzung, die 15 Minuten nicht gebraucht wurde (beendete, abgelaufene oder
liegengelassene Partie), wird beendet: `session_idle_seconds` in `variant_engine.py`, ein Hintergrundfaden sieht
jede Minute nach. Wird die Partie doch noch gespielt, startet die Sitzung beim nächsten Zug neu (die bisherigen
Züge werden mitgeschickt, nur die Merktabelle ist weg).

## Engine-Duelle und Analyse (nur mit Recht)

Auf der Admin-Seite unter **Konten** gibt es je Konto zwei Haken. Ohne Haken
sind die Seiten und ihre Schnittstellen gesperrt, mit Haken erscheinen die
Knöpfe in der Kopfleiste.

**Duelle** (`/duels`): Engine gegen Engine zuschauen. Schach: zwei installierte
Engine-Versionen; Custom Games: je Seite eine Spielstufe, bei trainierten
Spielen auch „Stark ohne Training“. Die Pause zwischen zwei Zügen (3, 5, 8 oder
15 s) erzwingt der Server. Gerechnet wird nur, wenn der Zuschauer den nächsten
Zug holt, und nur auf einem gerade freien Rechenplatz – Partien von Menschen
warten nie darauf. Etwas Zufall: Schach beginnt mit einer zufälligen
Eröffnung; NNUE und die Stufe „Stark“ eigener Spiele wählen ab und zu einen Zug,
der höchstens 0,2 (Schach) bzw. 0,3 Bauern schlechter ist (nie bei Matt). Die
klassische Engine kennt keine Alternativen. Je Konto läuft ein Duell; die
letzten 20 bleiben zum Ansehen und Analysieren.

**Analyse** (`/analyse`): zu jeder Stellung die 3 besten Züge mit je 2
Folgezügen, Bewertung aus Sicht von Weiß; Züge der Variante anklicken zeigt sie
auf dem Brett. Analysierbar sind nur eigene **beendete** Partien (gegen
Menschen oder die Engine) und eigene Duelle. Eine Stellung, die gerade in einer
eigenen laufenden Partie gegen Menschen auf dem Brett steht, wird nie
analysiert (auch nicht nachgespielt gegen die Engine).

Installieren:

```bash
python3 deploy_engine.py variants    # kann danach Custom Games analysieren
python3 deploy_engine.py analysis    # Analyse für Schach, Netze der NNUE-Version
```

Die Analyse für Schach ist ein eigenes Programm (`runtime/bin/analyse_uci`);
die spielenden Engine-Versionen bleiben unverändert. Die normale Suche rechnet
mit dem Analysemodus nachweislich dieselben Züge, Werte und Knoten wie vorher.

## Sprachen: Deutsch, English, Levy

Oben rechts wählt man die Sprache. Ohne Wahl gilt die Browsersprache (Deutsch
oder sonst English). `?lang=levy` (oder `en`, `de`) im Link stellt sie ein,
zum Verschicken: `https://deine-seite/?lang=levy`. Die Admin-Seite bleibt
deutsch. Namen eigener Spiele und Figuren bleiben, wie sie sind; nur das
eingebaute Standardschach wird übersetzt.

**Technik:** Deutsch steht im Code, `t('…')` liefert die gewählte Sprache
(`static/i18n.js`). Die englischen Sätze stehen in `static/lang-en.js`, auch
die für Meldungen des Servers (der selbst deutsch bleibt). Neuer Text braucht
dort einen Eintrag: `python3 tests/test_i18n.py` meldet jeden, der fehlt.

**Levy-Modus** (`static/levy.js`): Englisch mit Meme-Texten, Einblendungen und
Sprachausgabe. **Standardmäßig gibt es ihn nicht** (auch nicht über
`?lang=levy`); eingeschaltet wird er auf der Admin-Seite.

* Zieht ein Turm (auch bei der Rochade; in eigenen Spielen jede Figur mit
  Turm-Bild oder „Turm“/„Rook“ im Namen): **THEEE ROOOOOK!!!**
* Matt gesetzt: „You will be mated from the back!“
* Verloren (auch durch Aufgabe): „You want advice on the third game? Win the
  first and second game first. No one likes you.“
* „Buy me a coffee“: erst „But first, a thanks to our sponsor… NOBODY.“, danach
  steht klar da, dass das Geld an den Betreiber der Seite geht und **nicht** an
  Levy. Der Knopf erscheint in diesem Modus auch ohne PayPal-Link.
* Dazu Sprüche zu Schach, Damenverlust, en passant, Bongcloud, Verwandlungen,
  Remis, Sieg und langem Nachdenken. Oben schaltet „Voice on/off“ den Ton ab.

Es ist ein **inoffizieller Fan-Spaß** ohne Verbindung zu Levy Rozman
(GothamChess), das steht auch auf jeder Seite. Es gibt keine Aufnahmen von ihm
und keine nachgeahmte Stimme: Gesprochen wird mit der Vorlese-Stimme des
Browsers (sie klingt je nach Gerät anders; Ton gibt es erst nach dem ersten
Klick auf der Seite, so wollen es die Browser).

**Eigene Aufnahmen** statt der Vorlese-Stimme, nur wenn du sie benutzen darfst
(z. B. selbst aufgenommen oder mit seiner Erlaubnis): Dateien nach
`runtime/sounds/` legen, ohne Neustart. Namen: `rook`, `mate`, `loss`,
`sponsor`, `start`, `check`, `win`, jeweils `.mp3`, `.ogg`, `.wav` oder `.m4a`,
höchstens 4 MB. `sponsor` ersetzt beide Sätze des Sponsor-Witzes.

## Schach 2.0: Bewerten und Bestenliste

Die Idee der Seite: Spieler erfinden Spiele, spielen sie und bewerten sie. Die
besten stehen auf `/top`. Wer ein Spiel gespielt hat, gibt ihm 1 bis 5 Sterne
(auf `/variants` oder `/top`). Damit sich die Liste nicht leicht fälschen
lässt (Zahlen in `ratings.py`):

| Regel | wogegen |
|---|---|
| je Konto und Spiel **eine** Stimme (änderbar) | mehrfach abstimmen |
| keine Stimme fürs eigene Spiel; Standardschach läuft außer Konkurrenz | sich selbst hochstufen |
| nur wer das Spiel **gespielt** hat: eine Partie gegen Computer oder Mitspieler mit **6 eigenen Zügen**, oder eine zu Ende gespielte (Matt, Patt …) mit 2 | Stimmen ohne Spielen; „Allein ausprobieren“ zählt nicht |
| eine Stimme zählt erst, wenn das Konto **24 Stunden** alt ist | schnell angelegte Zweitkonten |
| **gedämpfter Durchschnitt**: (Summe + 5 · 3) / (Stimmen + 5) | „eine einzige 5-Sterne-Stimme gewinnt“: sie ergibt nur 3,33 |
| Top 3 nur mit mindestens **3** zählenden Stimmen; bei Gleichstand mehr Stimmen, dann das ältere Spiel | Zufallstreffer |

Alle Regeln werden beim **Zählen** geprüft, nicht nur beim Abgeben. Auf
`/admin` sieht man jede Stimme samt Grund, falls sie nicht zählt, und kann alle
Stimmen eines Kontos entfernen.

**Was das nicht verhindert:** Konten brauchen keine bestätigte Adresse. Wer sich
die Mühe macht, mehrere Konten anzulegen, mit jedem zu spielen und einen Tag zu
warten, kann mitstimmen. Gäste stimmen nie mit. Dagegen hilft nur der Admin.

## Nachttraining der Top 3 (Laptop ↔ Pi)

Der Pi spielt, der Laptop trainiert. Auf dem **Laptop** (in WSL), ein Befehl:

```bash
bash website/deploy/train_top3.sh pi@raspberrypi.local            # 8 Stunden
bash website/deploy/train_top3.sh pi@192.168.1.20 --hours 6       # kürzer
bash website/deploy/train_top3.sh --status                        # Zwischenstand
```

1. Er verbindet sich per SSH. Ein Passwort muss man höchstens einmal tippen
   (die Verbindung bleibt die Nacht über offen); bequemer ist ein Schlüssel
   (`ssh-copy-id`).
2. Er holt die Top 3 (`export_top.py` auf dem Pi). **Übertragen werden nur die
   Spielregeln** mit Spiel- und Figurennamen – keine Konten, keine Stimmen,
   keine Partien. Haben noch keine drei Spiele genug Stimmen, füllt er mit den
   nächstbesten auf (abschaltbar mit `--strict`).
3. Hat der Pi eines der Spiele schon weiter trainiert (Training im Leerlauf),
   macht er von dort weiter.
4. Die drei Spiele bekommen abwechselnd je eine Runde. Nach jeder Runde gehen
   die Netze nach `generalized/runs/<Spiel>/incoming/` auf dem Pi und werden dort
   sofort veröffentlicht – die Website spielt sie ohne Neustart. Die Pipeline
   des Pi übernimmt einen eingegangenen Stand nur, wenn darin **mehr Training**
   steckt als in ihrem eigenen.
5. Eine Runde beginnt nur, wenn sie voraussichtlich noch in die Zeit passt.
   Abbrechen mit Strg+C; derselbe Befehl macht weiter. Ist der Pi nicht
   erreichbar, wird trotzdem trainiert und später übertragen.

Fortschritt: auf dem Bildschirm und in
`nnue-chess/generalized/transfer/status.txt`. Voraussetzung: der Pi hat den
aktuellen Code (`push_to_pi.sh`). Den Laptop dafür nicht schlafen legen
(Windows → Netzbetrieb und Energie → Energiesparmodus: nie). In WSL findet man
den Pi oft nur über seine IP-Adresse statt über `raspberrypi.local`.

## „Buy me a coffee“

Auf `/admin` den eigenen PayPal.me-Namen (oder einen https-Link zu paypal.me
bzw. paypal.com, z. B. von einem PayPal-Spendenbutton) eintragen. Dann steht
der gelbe Knopf in der Kopfleiste jeder Seite. Ohne Eintrag gibt es keinen
Knopf. Die Zahlung läuft vollständig bei PayPal.

## Neue Engine-Version einbauen, ohne die Website zu stoppen

Immer **auf dem Rechner bauen, auf dem die Website läuft** (per SSH auf dem
Pi), weil für dessen CPU optimiert wird. Bei geändertem Code vorher wieder
`push_to_pi.sh` ausführen.

Netze (und bei Bedarf einmalig die Tablebases) auf den Pi kopieren:

```bash
ssh pi@raspberrypi.local mkdir -p toMateTo/nets
scp nnue-chess/*.nnue pi@raspberrypi.local:toMateTo/nets/
rsync -av nnue-chess/tablebases/3-4-5/ pi@raspberrypi.local:toMateTo/tablebases/
```

Dann in `toMateTo/website`:

```bash
# NNUE mit Buckets. --arch wie beim Training; neue Architekturen brauchen nur andere Zahlen.
python3 deploy_engine.py nnue --arch 512,64,32,32 \
  --net-buckets "2-14:../nets/run.nnue,15-20:../nets/ToMateTo5_15_20_4.nnue,21-26:../nets/ToMateTo5_21_26_2.nnue,27-32:../nets/ToMateTo5_27_32_2.nnue" \
  --tablebases ../tablebases --note "ToMateTo5 Buckets" --activate

# ein einzelnes Netz
python3 deploy_engine.py nnue --arch 256,32,32,32 --net ../nets/mein_netz.nnue

# klassische Engine nach Änderungen in toMateTo_engine/
python3 deploy_engine.py classic --note "neue Suche" --activate

# jede andere fertige UCI-Engine
python3 deploy_engine.py uci --binary /pfad/zur/engine
```

Was passiert: Die Version wird gebaut, in ein verstecktes Verzeichnis gelegt
und mit Testzügen aus Eröffnung bis Endspiel geprüft (alle Buckets). Erst dann
wird sie sichtbar. Mit `--activate` schaltet die laufende Website nach etwa
einer Sekunde um; vorher prüft sie die Version selbst noch einmal.

* Schlägt etwas fehl (falsche Architektur, Absturz, illegaler Zug), ändert sich
  nichts. Die alte Version läuft weiter.
* Laufende Partien bleiben bis zum Ende bei ihrer Version, neue Partien nehmen
  die neue. (Nach einem Neustart des Servers gilt für alle die aktive.)
* Veröffentlichte Versionen werden nie überschrieben. Die Netze werden
  hineinkopiert, weiteres Training ändert also keine Version.
* Zurück zur alten Version: auf `/admin` „Aktivieren“ klicken oder
  `python3 deploy_engine.py activate ID`. Liste: `python3 deploy_engine.py list`.
* Alte Versionen kann man löschen, indem man ihren Ordner unter
  `runtime/engines/` entfernt (nicht den der aktiven).

Auch der Zuggenerator lässt sich im Betrieb austauschen:
`python3 deploy_engine.py movegen`.

**Ein Neustart ist nur bei Änderungen an der Website selbst nötig**
(`*.py`): `sudo systemctl restart tomateto-web`. Konten und Partien bleiben
dabei erhalten. Dateien unter `static/` gelten beim nächsten Neuladen der Seite.

## Daten

`runtime/data/tomateto.db` (SQLite) enthält Konten, Partien und eigene Spiele.
Sicherungen legt der Server täglich an (siehe *Betrieb über die Admin-Seite*). Von
Hand den Dienst kurz stoppen und `runtime/data/tomateto.db` kopieren (Passwort-Hashes
sind darin, also sicher aufbewahren). Eine
Datenbank aus einer früheren Version wird beim Start ergänzt, nichts wird
gelöscht. Partien der alten Website (`engine_server/games.csv`) werden beim
Start übernommen. Die Datei wird nur gelesen, doppelte Einträge entstehen nicht.

## Einstellungen (Umgebungsvariablen, auf dem Pi in `/etc/tomateto.env`)

| Variable | Standard | Bedeutung |
|---|---|---|
| `TOMATETO_ADMIN_PASSWORD` | – | zusätzlich zu `admin_password.py`; ohne beides bleibt `/admin` gesperrt |
| `TOMATETO_MAX_ENGINE_GAMES` | 3 | gleichzeitige Engine-Partien insgesamt |
| `TOMATETO_ENGINE_IDLE_SECONDS` | 300 | so lange darf man je Zug überlegen; dann verfällt die Partie |
| `TOMATETO_PONDER` | automatisch an ab 4 Kernen und 3 GB | vorausrechnen, solange ein Mensch nachdenkt (`0` aus) |
| `TOMATETO_PONDER_THREADS` | Kerne − 1 | Kerne fürs Vorausrechnen |
| `TOMATETO_PONDER_SECONDS` | 120 | höchstens so lange je Stellung |
| `TOMATETO_IDLE_TRAINING` | automatisch wie oben | in der übrigen Zeit eigene Spiele trainieren (`0` aus) |
| `TOMATETO_TRAINING_ALLOWED` | – | `0`: auf diesem Rechner nie trainieren, auch nicht über die Admin-Seite |
| `TOMATETO_MAX_SEARCHES` | halbe Kernzahl, mind. 2 | gleichzeitige Engine-Suchen |
| `TOMATETO_THINK_SECONDS` | 5 | Bedenkzeit des Computers je Zug; auf der Seite nicht wählbar (nur für Tests ändern) |
| `TOMATETO_TRAINING_THREADS` | alle Kerne | Threads des Trainings (niedrigste Priorität) |
| `TOMATETO_TRAINING_ROUNDS` | 30 | Runden je Spiel |
| `TOMATETO_CLAIM_AFTER_SECONDS` | 259200 | Sieg beanspruchen (3 Tage) |
| `TOMATETO_MAX_MATCHES` | 100 | gleichzeitige Partien zwischen Spielern (auf der Admin-Seite änderbar) |
| `TOMATETO_MATCHES_PER_PLAYER` | 5 | davon je Konto |
| `TOMATETO_REGISTER_LIMIT` | 10 | neue Konten je Absender und Stunde |
| `TOMATETO_SECURE_COOKIES` | – | `1`: Cookie immer nur über HTTPS |
| `TOMATETO_TRUST_PROXY` | – | `1`: Angaben eines Tunnels oder Proxys **auf demselben Rechner** gelten |
| `TOMATETO_PREVIEW` | – | `1`: Vorschau, jede Anfrage braucht erst das Passwort (siehe *Vorschau mit Passwort*) |
| `TOMATETO_PREVIEW_PASSWORD_HASH` | – | Hash dieses Passworts (`python3 preview_password.py`); ohne ihn bleibt alles gesperrt |

Was auf der Admin-Seite gespeichert wird, hat Vorrang vor diesen Werten.

Die Grenzen 3 Spiele je Konto und 60 insgesamt stehen in `storage.py`, der
Elo-Faktor K in `rules.py`.

## Sicherheit und Grenzen

* **Vor dem Weg ins Internet braucht die Seite HTTPS.** Sie spricht selbst nur
  HTTP; Passwörter und Anmelde-Cookies wären sonst mitlesbar. HTTPS liefert der
  Cloudflare-Tunnel (oben) oder ein Reverse Proxy auf demselben Rechner. Im
  Heimnetz geht der Zugriff unverschlüsselt.
* Auch ohne Mailadressen verarbeitet die Seite personenbezogene Daten (Namen,
  Passwort-Hashes, Partien, beim Zugriff die IP-Adresse). Eine öffentlich
  erreichbare Seite braucht dafür in der Regel eine Datenschutzerklärung, in
  Deutschland meist auch ein Impressum. Die Texte trägt der Betreiber im Admin
  ein. Die Vorlagen dort sind nur Entwürfe.
* Die Sicherungen liegen auf derselben Speicherkarte wie die Datenbank. Gegen
  eine kaputte Karte hilft nur, sie herunterzuladen.
* Weil auch eigene Spiele gewertet werden, könnten sich zwei Konten mit einem
  Spiel, das sofort entschieden ist, Elo-Punkte zuschieben.
* Anmeldeversuche, neue Konten, Einladungen und neue Spiele sind gebremst.
* Engine-Programme kann man **nicht** über die Website hochladen, nur per SSH.
* RAM: je Engine-Prozess etwa 150 MB (klassisch) bis 300 MB (vier
  512er-Netze). Bis zu `--max-searches` + 1 Prozesse, beim Umschalten kurz
  einer mehr.
* ARM (Pi): `simd.hpp` hat einen NEON-Pfad für Pi 4 und Pi 5. `install_pi.sh`
  prüft die NEON-Rechnungen auf dem Pi (`nnue-chess/tests/run_simd_arm.sh`).
  Geprüft auf einem Pi 5 am 29.11.: NEON-Test, Website-Tests und Züge beider
  Computergegner (NNUE-Engine in 5 s bis Tiefe 14). **Die Spielstärke auf dem Pi
  ist nicht gemessen.**

## Tests

```bash
cd website
python3 tests/test_website.py                       # klassisch -> klassisch
python3 tests/test_website.py --nnue-nets ../nnue-chess   # klassisch -> NNUE
python3 tests/test_i18n.py                          # ist alles übersetzt? (ohne Server)
python3 tests/test_website.py --only "pages,admin"  # nur einzelne Teile
```

Der Test startet einen eigenen Server mit temporären Daten. Er prüft Konten,
Limits, Partien, Elo und Engine-Plätze (auch mit gleichzeitigen Anfragen) und
tauscht die Engine, während simulierte Spieler ziehen.


## Warteliste

Sind alle Plätze gegen die Engine belegt (`max_engine_games`, auf dem Pi 10),
meldet das Anlegen einer Partie den Fehlercode `full`, und die Seite bietet die
Warteliste an (`waitlist.py`, `static/waitlist.js`). Wird ein Platz frei,
reserviert ihn der Server 90 Sekunden lang für den Ersten der Liste; niemand
kann sich davor schieben (`EngineGames.check_free`). Die Seite fragt alle 4 s
nach; wer 25 s nichts von sich hören lässt, fällt heraus. Die Liste kennt nur
das Konto und die Reihenfolge und liegt in der Datenbank (Tabelle `waitlist`).

## Feedback

Unten auf jeder Seite öffnet der Knopf „Feedback“ ein kleines Fenster
(`site.js`, `openFeedback`): Art (Idee, Fehler, Spiel, Sonstiges) und Text bis
2000 Zeichen. `POST /api/feedback` (auch für Gäste, höchstens 5 je Adresse und
10 Minuten, `TOMATETO_FEEDBACK_LIMIT`) speichert nur Zeitpunkt, Art, Text und
die Seite (`feedback.py`, Tabelle `feedback`) – kein Konto, keinen Namen, keine
Adresse. Der Betreiber liest und löscht die Nachrichten auf der Admin-Seite
(`/api/admin/feedback`).
