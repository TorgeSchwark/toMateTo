/* 22 eigene Figurenbilder als SVG (Koordinaten 0..100). Farben kommen aus
   common.css: .pc-w / .pc-b, ".detail" sind Linien, ".dot" gefuellte Details. */
(function () {
  const BASE = '<path d="M22 81h56q3 0 3 3v4q0 3-3 3H22q-3 0-3-3v-4q0-3 3-3z"/>';
  const HORSE = 'M30 81c0-16 10-23 18-31-7 2-12 9-19 8-3-1-4-5-8-4l-5-8 19-20c2-4 4-8 4-14 6 2 9 5 11 9 18 1 30 18 30 39 0 9-3 15-3 21z';

  const PIECES = [
    ['König', '<path d="M46 4h8v8h8v8h-8v11h-8V20h-8v-8h8z"/><path d="M50 30c-12 0-31 8-31 21 0 9 8 16 13 20l-3 10h42l-3-10c5-4 13-11 13-20 0-13-19-21-31-21z"/><path class="detail" d="M33 70q17-7 34 0"/>' + BASE],
    ['Dame', '<path d="M25 81L17 33l15 23 3-33 10 30 5-34 5 34 10-30 3 33 15-23-8 48z"/><circle cx="16" cy="28" r="5"/><circle cx="35" cy="18" r="5"/><circle cx="50" cy="13" r="5"/><circle cx="65" cy="18" r="5"/><circle cx="84" cy="28" r="5"/>' + BASE],
    ['Turm', '<path d="M24 14h12v9h8v-9h12v9h8v-9h12v23l-9 8v27l7 9H26l7-9V45l-9-8z"/><path class="detail" d="M34 45h32M34 70h32"/>' + BASE],
    ['Läufer', '<circle cx="50" cy="12" r="6"/><path d="M50 18C36 29 27 41 27 53c0 8 6 13 11 16l-6 12h36l-6-12c5-3 11-8 11-16 0-12-9-24-23-35z"/><path class="detail" d="M50 35v20M41 45h18"/>' + BASE],
    ['Springer', '<path d="' + HORSE + '"/><circle class="dot" cx="43" cy="30" r="3.5"/>' + BASE],
    ['Bauer', '<circle cx="50" cy="28" r="15"/><path d="M36 43h28l-4 6c1 13 6 22 14 32H26c8-10 13-19 14-32z"/>' + BASE],
    ['Drache', '<path d="M30 81c1-13 8-19 10-27l-23 4-7-10 20-13c3-6 8-10 15-11L40 6l18 15 16-11-4 19c10 7 15 18 13 30l-11-7 6 14-12-4 2 12c-3 7-2 11 0 17z"/><circle class="dot" cx="47" cy="35" r="3.5"/><path class="detail" d="M18 50l12-3"/>' + BASE],
    ['Elefant', '<path d="M50 14c-9 0-15 4-18 9C20 15 7 23 8 39c1 14 13 23 26 18 1 4 3 7 6 9 1 12-4 18-12 14l-3 9c15 8 31 0 31-20v-3c3-2 5-5 6-9 13 5 29-4 30-18 1-16-12-24-24-16-3-5-9-9-18-9z"/><circle class="dot" cx="40" cy="36" r="3.5"/><circle class="dot" cx="60" cy="36" r="3.5"/><path class="detail" d="M34 56q-2 12-12 14M66 56q2 12 12 14"/>'],
    ['Kamel', '<path d="M13 88V62c-4-3-5-10-3-17l5 2c0 5 2 6 4 6 2-11 9-19 15-19 7 0 8 10 13 10s6-13 14-13c8 0 11 13 14 18V28c0-6 3-9 7-10l1-8 5 6c6 0 10 4 10 10l-3 5-9-1v23c0 7-2 10-5 13v22h-9V70c-8 3-20 3-30 0v18h-9V69l-6-5v24z"/><circle class="dot" cx="81" cy="23" r="2.5"/>'],
    ['Kanone', '<path d="M19 50l50-31 15 24-50 30z"/><path d="M66 15l10-6 18 29-10 6z"/><circle cx="38" cy="69" r="21"/><path class="detail" d="M38 51v36M20 69h36M26 57l24 24M50 57L26 81"/><circle cx="38" cy="69" r="6"/>'],
    ['Schiff', '<path d="M47 10h6v54h-6z"/><path d="M55 14c20 10 29 27 25 43H55z"/><path d="M45 23c-15 9-24 20-27 34h27z"/><path d="M8 63h84L77 87H23z"/><path class="detail" d="M24 75h52"/>'],
    ['Stern', '<path d="M50 5l12 29 31 3-23 21 7 31-27-17-27 17 7-31L7 37l31-3z"/>'],
    ['Schild', '<path d="M50 7l36 13v23c0 23-14 39-36 49-22-10-36-26-36-49V20z"/><path class="detail" d="M50 22v55M29 42h42"/>'],
    ['Schwert', '<path d="M50 3l10 13v49H40V16z"/><path class="detail" d="M50 18v44"/><path d="M22 64h56v10H22z"/><path d="M44 74h12v14H44z"/><circle cx="50" cy="90" r="6"/>'],
    ['Bogen', '<path class="detail" d="M32 11v78"/><path d="M30 7c38 8 56 24 56 43S68 85 30 93l-2-10c29-6 46-18 46-33S57 23 28 17z"/><path d="M6 45h50v-10l26 15-26 15V55H6z"/>'],
    ['Adler', '<path d="M50 19c7 0 11 4 11 10l10 3-9 5v8c8-10 19-18 34-19-1 8-5 12-9 14l8 2c-3 8-8 11-13 12l6 4c-6 7-14 8-21 6l-9 11 9 17-12-6-5 9-5-9-12 6 9-17-9-11c-7 2-15 1-21-6l6-4c-5-1-10-4-13-12l8-2c-4-2-8-6-9-14 15 1 26 9 34 19V30c0-7 5-11 12-11z"/><circle class="dot" cx="53" cy="28" r="2.5"/>'],
    ['Einhorn', '<path d="M34 27L9 4l34 14z"/><path d="' + HORSE + '"/><circle class="dot" cx="43" cy="30" r="3.5"/><path class="detail" d="M58 30q12 12 11 32"/>' + BASE],
    ['Zauberer', '<path d="M52 5c-5 16-14 41-26 66h48C62 47 58 27 70 14c-6-5-12-8-18-9z"/><path d="M8 74c0-6 19-9 42-9s42 3 42 9-19 15-42 15S8 80 8 74z"/><path class="dot" d="M49 35l4 8 9 1-7 6 2 9-8-5-8 5 2-9-7-6 9-1z"/>'],
    ['Flamme', '<path d="M53 4c3 19 29 30 29 57 0 18-14 31-32 31S18 79 18 61c0-14 8-23 15-30 0 11 4 16 10 17-7-17 0-31 10-44z"/><path class="detail" d="M50 79c-9 0-13-7-12-14 1-7 7-10 10-16 1 9 15 11 15 20 0 6-5 10-13 10z"/>'],
    ['Mond', '<path d="M63 7C37 9 17 27 17 50s20 41 46 43c8 0 15-2 21-5-23-3-39-18-39-38s16-35 39-38c-6-3-13-5-21-5z"/><path d="M73 33l5 10 11 2-8 8 2 11-10-6-10 6 2-11-8-8 11-2z"/>'],
    ['Rakete', '<path d="M50 3c13 11 19 27 19 46v23H31V49c0-19 6-35 19-46z"/><path d="M31 50L16 68v15l15-8z"/><path d="M69 50l15 18v15l-15-8z"/><path d="M39 72h22l-3 8H42z"/><path d="M43 82h14l-7 15z"/><circle class="dot" cx="50" cy="36" r="7"/><path class="detail" d="M50 72V52"/>'],
    ['Galaxie', '<g transform="rotate(-28 50 50)"><ellipse cx="50" cy="50" rx="46" ry="24"/><path class="detail" d="M50 50c9-5 19 0 18 8M50 50c-9 5-19 0-18-8M58 41c16-3 30 5 30 14M42 59c-16 3-30-5-30-14"/><ellipse class="dot" cx="50" cy="50" rx="7" ry="5"/></g><circle cx="16" cy="18" r="3"/><circle cx="84" cy="84" r="3"/><circle cx="86" cy="22" r="2"/><circle cx="14" cy="80" r="2"/>'],
  ];

  window.PIECE_NAMES = PIECES.map(p => p[0]);

  // image: 0..21, color: 'w' | 'b'. Die Inhalte sind fest eingebaut (keine
  // Nutzerdaten), deshalb ist die Verwendung mit innerHTML unbedenklich.
  window.pieceSVG = function (image, color) {
    const entry = PIECES[image] || PIECES[0];
    return '<svg class="pc pc-' + (color === 'b' ? 'b' : 'w') + '" viewBox="0 0 100 100" aria-hidden="true">' +
      entry[1] + '</svg>';
  };
})();
