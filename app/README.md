# ToMateTo als App (Android / iOS) – Gerüst

Ziel: dieselbe Oberfläche wie die Website, aber die Computergegner rechnen **auf dem Handy** (Offline-Modus).

## Aufbau
* `capacitor.config.json` – verpackt `website/static` als App (Capacitor).
* `package.json` – `npm run sync` kopiert die Seiten nach `app/www` und aktualisiert die Projekte.
* Die Seiten sprechen heute mit `/api/...`. Offline braucht die App einen lokalen Ersatz dafür:
  1. **Engine-Plugin** (nativ): `nnue-chess/generalized` + `variant_movegen` als Bibliothek (Android: NDK/JNI, iOS: Objective-C++).
     Schnittstelle: `think(definition, history, level) -> move`, `state(definition, history)`, `analyse(...)`.
  2. **Offline-Adapter** in `static/offline.js` (noch nicht geschrieben): fängt `/api/variant-engine/*` und
     `/api/engine-game/*` ab und beantwortet sie über das Plugin; Partien liegen in IndexedDB.
  3. Netze (`*.gnn`) werden mitgeliefert oder beim ersten Start geladen (je Spiel ca. wenige MB).
* Online-Funktionen (Konten, Spielersuche, Chat) bleiben dem Server vorbehalten; offline sind nur Partien gegen den Computer,
  Rätsel (Datei `website/puzzles/*.json`) und Analyse möglich.

## Nächste Schritte
1. `npm install && npx cap add android` (Android Studio + NDK nötig).
2. CMake-Ziel für die Engine-Bibliothek (`libtomateto.so`) bauen, JNI-Brücke schreiben.
3. `offline.js` mit den wichtigsten Routen (neue Partie, Zug, denken, Rückgängig, Stufen) umsetzen.
4. Tests: gleiche Stellungen auf Server und Handy müssen dieselben Züge liefern.
