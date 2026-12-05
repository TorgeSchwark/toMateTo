# Trainingsversuche

Stand: 29.11.2026 16:13. Daten: ToMateTo6_games (90,3 Mio. Trainingsstellungen). Matches: 1000 Partien, 25.000 Knoten je Zug.

| Netz | Buckets | Anteil Suchwert | Prüffehler | nur Suchwert | gleiche Seite besser | Min. |
|---|---|---|---|---|---|---|
| A_count8 | count8 | 0.75 | 0.00834 | 0.00305 | 96.3 % | 22.9 |
| C_material3 | signed:-2,1 | 0.75 | 0.00834 | 0.00307 | 96.2 % | 23.0 |
| D_imbalance3 | abs:1,3 | 0.75 | 0.00834 | 0.00303 | 96.2 % | 23.1 |
| E_count4_material3 | count4+signed:-2,1 | 0.75 | 0.00836 | 0.00309 | 96.2 % | 13.2 |
| B_single | count1 | 0.75 | 0.00832 | 0.00299 | 96.2 % | 12.2 |
| F_eval90 | count8 | 0.9 | 0.00317 | 0.00228 | 96.9 % | 20.5 |
| G_eval55 | count8 | 0.55 | 0.02140 | 0.00441 | 95.4 % | 12.1 |
| H_count4_imbalance3 | count4+abs:1,3 | 0.75 | 0.00837 | 0.00307 | 96.2 % | 12.9 |
| Z_final | signed:-2,1 | 0.9 | 0.00308 | 0.00219 | 97.1 % | 5.6 |

Der Prüffehler ist nur bei gleichem Anteil Suchwert vergleichbar.

| Match | Elo (95 %) | S / R / N |
|---|---|---|
| A_count8_vs_old5 | +415 (+384 .. +452) | 880 / 72 / 48 |
| A_count8_vs_olddata | +303 (+277 .. +332) | 806 / 91 / 103 |
| C_material3_vs_A_count8 | +14 (-4 .. +32) | 383 / 274 / 343 |
| D_imbalance3_vs_A_count8 | -0 (-19 .. +18) | 377 / 245 / 378 |
| E_count4_material3_vs_A_count8 | +2 (-17 .. +20) | 367 / 271 / 362 |
| B_single_vs_A_count8 | +7 (-12 .. +26) | 381 / 258 / 361 |
| F_eval90_vs_A_count8 | +99 (+80 .. +118) | 509 / 260 / 231 |
| G_eval55_vs_A_count8 | -130 (-150 .. -111) | 196 / 251 / 553 |
| H_count4_imbalance3_vs_A_count8 | -20 (-38 .. -2) | 327 / 289 / 384 |
| Z_final_vs_A_count8 | +128 (+109 .. +148) | 550 / 253 / 197 |
| Z_final_vs_old5 | +515 (+475 .. +566) | 932 / 38 / 30 |
| Z_final_vs_olddata | +424 (+392 .. +462) | 883 / 74 / 43 |

Stufe 2: bestes Schema **signed:-2,1** (C_material3), bester Anteil Suchwert **0.9** (F_eval90), Training mit 0.1 Mrd. Stellungen.

**Fertig.**
