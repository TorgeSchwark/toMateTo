'use strict';
/* Anzeige unter dem Brett: was die angeklickte Figur gerade kann und was sie
   grundsaetzlich darf (Zugbild und Beschreibung aus den Spielregeln).
   Namen kommen von anderen Nutzern und werden nur per textContent gesetzt. */
window.PieceInfo = (() => {
  // Aus Sicht der Figur: N, NO, O, SO, S, SW, W, NW
  const DIRS = [[0,1],[1,1],[1,0],[1,-1],[0,-1],[-1,-1],[-1,0],[-1,1]];

  function node(tag, text, className){
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  const list = (words, last = t('und')) => words.length < 2 ? words.join('') :
    words.slice(0, -1).join(', ') + ' ' + last + ' ' + words[words.length - 1];

  // Weiter geht es auf diesem Brett in dieser Richtung nicht.
  function boardLimit(def, dir){
    const [x, y] = DIRS[dir];
    if (x && y) return Math.min(def.width, def.height) - 1;
    return (x ? def.width : def.height) - 1;
  }

  // 0 = nicht, Infinity = beliebig weit
  function reach(def, value, dir){
    if (value === -1 || (value >= boardLimit(def, dir) && value > 1)) return Infinity;
    return value;
  }

  const reachText = r => r === Infinity ? t('beliebig weit') : r === 1 ? t('1 Feld') : t('bis zu {n} Felder', { n:r });

  // "rechts" meint, was man auf dem Bildschirm sieht.
  function directionText(directions, flipped){
    const side = right => (right !== flipped) ? t('rechts') : t('links');
    const right = { side:side(true) }, left = { side:side(false) };
    const single = [t('nach vorne'), t('schräg vorne {side}', right), t('nach {side}', right),
                    t('schräg hinten {side}', right), t('nach hinten'), t('schräg hinten {side}', left),
                    t('nach {side}', left), t('schräg vorne {side}', left)];
    const rest = new Set(directions);
    if (rest.size === 8) return t('in alle 8 Richtungen');
    const words = [];
    const groups = [
      [[0,2,4,6], t('gerade (vor, zurück, zur Seite)')], [[1,3,5,7], t('diagonal in alle Richtungen')],
      [[1,7], t('diagonal nach vorne')], [[3,5], t('diagonal nach hinten')], [[2,6], t('zu beiden Seiten')]
    ];
    for (const [group, text] of groups){
      if (group.every(d => rest.has(d))){
        words.push(text);
        group.forEach(d => rest.delete(d));
      }
    }
    for (const d of [...rest].sort((a, b) => a - b)) words.push(single[d]);
    return list(words);
  }

  function slideRules(def, piece, flipped){
    const groups = new Map();   // "art|weite" -> Richtungen
    const add = (kind, r, dir) => {
      const key = kind + '|' + r;
      if (!groups.has(key)) groups.set(key, { kind, r, dirs: [] });
      groups.get(key).dirs.push(dir);
    };
    piece.slides.forEach(([move, capture], dir) => {
      const m = reach(def, move, dir), c = reach(def, capture, dir);
      if (m && m === c) add('both', m, dir);
      else {
        if (m) add('move', m, dir);
        if (c) add('capture', c, dir);
      }
    });
    const verb = { both:t('Zieht und schlägt'), move:t('Zieht (ohne zu schlagen)'),
                   capture:t('Schlägt (nur wenn dort ein Gegner steht)') };
    return ['both', 'move', 'capture'].flatMap(kind => [...groups.values()].filter(g => g.kind === kind)
      .map(g => verb[kind] + ' ' + reachText(g.r) + ' ' + directionText(g.dirs, flipped) + '.'));
  }

  function offsetText(dx, dy, flipped){
    const parts = [];
    if (dy) parts.push(Math.abs(dy) + ' ' + (dy > 0 ? t('nach vorne') : t('nach hinten')));
    if (dx) parts.push(Math.abs(dx) + ' ' + ((dx > 0) !== flipped ? t('nach rechts') : t('nach links')));
    return parts.join(' ' + t('und') + ' ');
  }

  // Alle gespiegelten und gedrehten Felder eines Sprungs
  function orbit(a, b){
    const all = new Set();
    for (const [x, y] of [[a, b], [b, a]])
      for (const sx of [1, -1]) for (const sy of [1, -1]) all.add((x * sx || 0) + ',' + (y * sy || 0));
    return [...all];
  }

  function jumpRules(piece, flipped){
    const verb = { both:t('Springt (ziehen und schlagen)'), move:t('Springt nur zum Ziehen'),
                   capture:t('Springt nur zum Schlagen') };
    const lines = [];
    for (const kind of ['both', 'move', 'capture']){
      const own = new Map(piece.jumps
        .filter(([, , m, c]) => (m && c ? 'both' : m ? 'move' : 'capture') === kind)
        .map(j => [j[0] + ',' + j[1], j]));
      const patterns = [];
      for (const [dx, dy] of [...own.values()]){
        if (!own.has(dx + ',' + dy)) continue;
        const a = Math.min(Math.abs(dx), Math.abs(dy)), b = Math.max(Math.abs(dx), Math.abs(dy));
        const all = orbit(a, b);
        if (!all.every(key => own.has(key))) continue;
        patterns.push(a === 0 ? t('genau {n} Felder gerade', { n:b }) : a === b ? t('genau {n} Felder diagonal', { n:b }) :
          t('{b} Felder in eine Richtung und {a} zur Seite', { a, b }) +
          (a === 1 && b === 2 ? ' ' + t('(wie ein Springer)') : ''));
        all.forEach(key => own.delete(key));
      }
      if (patterns.length) lines.push(t('{verb} in alle Richtungen: {patterns}.', { verb:verb[kind], patterns:list(patterns) }));
      if (own.size) lines.push(t('{verb} auf: {squares}.', { verb:verb[kind],
        squares:[...own.values()].map(([dx, dy]) => offsetText(dx, dy, flipped)).join('; ') }));
    }
    if (lines.length) lines.push(t('Beim Springen dürfen Figuren dazwischen stehen, beim Gleiten nicht.'));
    return lines;
  }

  function specialRules(def, piece){
    const names = filter => def.pieces.filter(filter).map(p => p.name);
    const lines = [];
    if (piece.royal){
      lines.push(t('König: darf nie im Schach stehen. Wird er mattgesetzt, ist das Spiel verloren.'));
      const partners = names(p => p.castle_partner);
      if (partners.length) lines.push(t('Rochade mit {partners}: Der König zieht {n} Felder auf die Figur zu, sie springt auf seine andere Seite. Beide dürfen noch nicht gezogen haben, dazwischen muss alles frei sein, und der König darf nie auf einem bedrohten Feld stehen.',
        { partners:list(partners), n:def.castle_step }));
    }
    if (piece.castle_partner){
      const kings = names(p => p.royal);
      lines.push(kings.length ? t('Rochade: {kings} kann mit dieser Figur rochieren, solange beide noch nicht gezogen haben.', { kings:list(kings) })
                              : t('Rochade ist eingestellt, aber in diesem Spiel gibt es keinen König.'));
    }
    if (piece.pawn && piece.double_step)
      lines.push(t('Doppelschritt: Solange sie noch nie gezogen hat, darf sie zwei Schritte vorwärts, wenn beide Felder frei sind.'));
    if (piece.pawn && piece.en_passant)
      lines.push(t('En passant: Direkt nach einem gegnerischen Doppelschritt darf sie auf das übersprungene Feld schlagen.'));
    if (piece.pawn && piece.promotion){
      const targets = names(p => !p.royal && !p.pawn);
      lines.push(t('Umwandlung: Auf der letzten Reihe wird sie zu {targets}.', { targets:list(targets, t('oder')) }));
    }
    return lines.concat(extendedRules(def, piece));
  }

  /* ---------------- erweiterte Regeln ---------------- */
  function extendedRules(def, piece){
    const lines = [];
    if (piece.capture_own)
      lines.push(t('Darf auch eigene Figuren schlagen (nie den eigenen König) – überall dort, wo sie auch Gegner schlagen darf.'));
    const number = def.pieces.indexOf(piece);
    const into = change => change.to === 'any'
      ? t('eine Figur deiner Wahl ({targets})', { targets:list(freeChoices(def, number).map(i => def.pieces[i].name), t('oder')) })
      : def.pieces[change.to].name;
    if (piece.transform_capture){
      const c = piece.transform_capture;
      lines.push(c.forced ? t('Verwandlung beim Schlagen: Immer wenn sie schlägt, wird sie zu {piece}.', { piece:into(c) })
                          : t('Verwandlung beim Schlagen: Wenn sie schlägt, darf sie dabei zu {piece} werden.', { piece:into(c) }));
    }
    if (piece.transform_move){
      const m = piece.transform_move;
      lines.push(m.forced ? t('Verwandlung beim Ziehen: Mit jedem Zug wird sie zu {piece}.', { piece:into(m) })
                          : t('Verwandlung beim Ziehen: Bei jedem Zug darf sie zu {piece} werden.', { piece:into(m) }));
    }
    if (piece.transform_capture && piece.transform_move && piece.transform_capture.forced)
      lines.push(t('Schlägt sie, gilt die Pflicht-Verwandlung beim Schlagen.'));
    if (piece.evolve)
      lines.push(t('Evolution: Statt zu ziehen darf sie auf ihrem Feld zu {piece} werden (Figur antippen, dann noch einmal). Das ist der ganze Zug.', { piece:into(piece.evolve) }));
    if (piece.transform_capture || piece.transform_move || piece.evolve)
      lines.push(t('Eine Verwandlung ist endgültig, zurück geht es nicht.') +
        (piece.pawn && piece.promotion ? ' ' + t('Auf der letzten Reihe gilt die Bauernumwandlung.') : ''));
    if (piece.blocks)
      lines.push(t('Sperrfelder (schraffiert): Wirkt nur, solange das Feld leer ist: Dann darf keine andere Figur – egal welches Team – dorthin ziehen oder hindurchgleiten (darüber springen geht). Wer schon dort steht, ist nicht geschützt.'));
    if (piece.wards)
      lines.push(t('Abwehrfelder (Schild): Wie das Sperrfeld, aber parteiisch: Das eigene Team darf dorthin ziehen und hindurchgleiten, Gegner nicht (darüber springen geht). Wer schon dort steht, ist nicht geschützt.'));
    if (piece.blocks || piece.wards)
      lines.push(t('Sie selbst ist von ihren eigenen Feldern nie betroffen: Sie darf darin ziehen und schlagen.'));
    return lines;
  }

  // Was "beliebig" zur Wahl stellt (wie variants.free_choices)
  function freeChoices(def, number){
    const keys = ['transform_capture', 'transform_move', 'evolve'];
    const leads = def.pieces.map(p => keys.some(k => p[k] && p[k].to === 'any'));
    for (let round = 0; round < def.pieces.length; round++)
      def.pieces.forEach((p, i) => { if (keys.some(k => p[k] && p[k].to !== 'any' && leads[p[k].to])) leads[i] = true; });
    return def.pieces.map((p, i) => i).filter(i => i !== number && !def.pieces[i].royal && !def.pieces[i].pawn && !leads[i]);
  }

  /* ---------------- Zugbild ---------------- */
  function diagram(def, piece, color, flipped){
    const jumps = new Map(piece.jumps.map(j => [j[0] + ',' + j[1], j]));
    let longest = 0, endless = false, farthestJump = 0;
    piece.slides.forEach((pair, dir) => pair.forEach(value => {
      const r = reach(def, value, dir);
      if (r === Infinity) endless = true;
      else longest = Math.max(longest, r);
    }));
    for (const [dx, dy] of [...piece.jumps, ...(piece.blocks || []), ...(piece.wards || [])])
      farthestJump = Math.max(farthestJump, Math.abs(dx), Math.abs(dy));
    const closed = new Set((piece.blocks || []).map(([x, y]) => x + ',' + y));
    const warded = new Set((piece.wards || []).map(([x, y]) => x + ',' + y));
    const radius = Math.min(Math.max(def.width, def.height) - 1,
                            Math.max(2, farthestJump, endless ? Math.max(3, longest + 1) : longest));

    const grid = node('div', undefined, 'diagram');
    grid.style.setProperty('--cols', 2 * radius + 1);
    grid.setAttribute('role', 'img');
    grid.setAttribute('aria-label', t('Zugbild von {piece}', { piece:piece.name }));
    // Das Bild ist so ausgerichtet wie das Brett: Schwarz laeuft nach unten.
    const turn = flipped ? -1 : 1, mirror = color === 'b' ? -1 : 1;
    for (let sy = radius; sy >= -radius; sy--){
      for (let sx = -radius; sx <= radius; sx++){
        const dx = sx * turn, dy = sy * turn * mirror;   // aus Sicht der Figur
        const square = node('i', undefined, (sx + sy) & 1 ? 'dark' : '');
        if (!sx && !sy){
          square.className = 'me';
          square.innerHTML = pieceSVG(piece.image, color);
          grid.appendChild(square);
          continue;
        }
        let move = false, capture = false, infinite = false;
        if (!dx || !dy || Math.abs(dx) === Math.abs(dy)){
          const dir = DIRS.findIndex(d => d[0] === Math.sign(dx) && d[1] === Math.sign(dy));
          const distance = Math.max(Math.abs(dx), Math.abs(dy));
          const m = reach(def, piece.slides[dir][0], dir), c = reach(def, piece.slides[dir][1], dir);
          move = distance <= m;
          capture = distance <= c;
          infinite = distance === radius && (m === Infinity || c === Infinity);
        }
        const jump = jumps.get(dx + ',' + dy);
        if (move || capture || (jump && (jump[2] || jump[3]))) square.classList.add('dot');
        if (capture || (jump && jump[3])) square.classList.add('attack');
        if (infinite) square.classList.add('inf');
        if (closed.has(dx + ',' + dy)) square.classList.add('closed');
        // Schild in der Farbe des Teams dieser Figur (wie auf dem Brett)
        if (warded.has(dx + ',' + dy)) square.classList.add('warded', 'team-' + color);
        grid.appendChild(square);
      }
    }
    const figure = node('figure', undefined, 'diagram-box');
    const up = (color === 'w' ? 1 : -1) * turn > 0;
    figure.append(grid, node('figcaption', (up ? '↑ ' : '↓ ') + t('vorwärts')));
    return figure;
  }

  /* ---------------- Gesamte Anzeige ---------------- */
  // chosen: Auswahl von board.js (null = nichts angeklickt), over: Partie ist
  // zu Ende (auch durch Aufgabe oder Remis, was die Stellung nicht zeigt)
  function render(target, { def, state, square, flipped, chosen, over }){
    if (!target) return;
    target.textContent = '';
    if (!chosen){
      target.appendChild(node('p', t('Klicke eine Figur an: Das Brett zeigt ihre möglichen Züge, hier darunter steht, was sie grundsätzlich darf.'), 'hint desk-only'));
      return;
    }
    const cell = state.cells[square];
    const piece = def.pieces[cell[0]];
    const color = cell[1] ? 'b' : 'w';
    const moved = !!cell[2];

    const head = node('div', undefined, 'info-head');
    const icon = node('span', undefined, 'icon');
    icon.innerHTML = pieceSVG(piece.image, color);
    const title = node('div');
    title.append(node('strong', piece.name));
    head.append(icon, title);

    const attacked = state.attacks[square] || [];
    const victims = attacked.filter(i => state.cells[i] && state.cells[i][1] !== cell[1]).length;
    const now = [];
    if (over || state.status !== 'ongoing') now.push(t('Die Partie ist zu Ende.'));
    else if (!chosen.own) now.push(t('Gerade nicht am Zug.'));
    else if (!chosen.targetCount) now.push(t('Kann gerade nicht ziehen (blockiert, oder ihr König stünde danach im Schach).'));
    else now.push(chosen.targetCount === 1 ? t('Kann jetzt auf 1 Feld ziehen.')
                  : t('Kann jetzt auf {n} Felder ziehen.', { n:chosen.targetCount }));
    // "bedroht" zaehlt nur echte Bedrohungen (attacks), nicht die roten Linien,
    // die auch hinter eigenen Figuren weitergehen.
    if (victims) now.push(victims === 1 ? t('Sie bedroht gerade 1 Gegner.') : t('Sie bedroht gerade {n} Gegner.', { n:victims }));
    if (piece.pawn && piece.double_step) now.push(moved ? t('Doppelschritt: vorbei, sie hat schon gezogen.') : t('Doppelschritt: noch möglich.'));
    if (piece.royal && def.pieces.some(p => p.castle_partner)) now.push(moved ? t('Rochade: nicht mehr, er hat schon gezogen.') : t('Rochade: noch nicht verspielt.'));
    if (piece.castle_partner) now.push(moved ? t('Rochade: nicht mehr, sie hat schon gezogen.') : t('Rochade: noch nicht verspielt.'));

    const rules = node('ul', undefined, 'rules');
    for (const line of [...slideRules(def, piece, flipped), ...jumpRules(piece, flipped), ...specialRules(def, piece)])
      rules.appendChild(node('li', line));

    const more = node('div', undefined, 'desk-only');   // ausfuehrlich nur am PC
    more.append(node('h3', t('Jetzt auf dem Brett')), node('p', now.join(' ')),
                node('h3', t('Das darf diese Figur grundsätzlich')), rules, node('p', legend(piece), 'hint'));

    const traits = node('div', undefined, 'traits');
    for (const [on, text] of traitList(def, piece)) if (on) traits.appendChild(node('span', text, 'badge'));
    target.append(head, diagram(def, piece, color, flipped), traits, more);

    // Wozu sie werden kann: die neue Figur steht oft gar nicht auf dem Brett
    const shown = new Set();
    for (const change of [piece.transform_capture, piece.transform_move, piece.evolve]){
      if (!change || change.to === 'any' || shown.has(change.to)) continue;
      shown.add(change.to);
      const into = def.pieces[change.to];
      const after = card(def, into);
      after.classList.add('desk-only');   // Handy: ohne Erklaerung
      target.append(node('h3', t('Das kann {piece} (nach der Verwandlung)', { piece:into.name }), 'desk-only'), after,
                    node('p', legend(into), 'hint desk-only'));
    }
  }

  // Eigenschaften der Figur (Doppelschritt, en passant, Rochade ...)
  function traitList(def, piece){
    const into = change => !change ? '' : change.to === 'any' ? t('beliebig') : def.pieces[change.to].name;
    return [[piece.royal, t('König')], [piece.castle_partner, t('Rochade')], [piece.pawn, t('Bauer')],
            [piece.double_step, t('Doppelschritt')], [piece.en_passant, 'en passant'], [piece.promotion, t('Promotion')],
            [piece.capture_own, t('schlägt auch Eigene')],
            [piece.transform_capture, t('beim Schlagen → {piece}', { piece:into(piece.transform_capture) })],
            [piece.transform_move, t('beim Ziehen → {piece}', { piece:into(piece.transform_move) })],
            [piece.evolve, t('entwickelt sich → {piece}', { piece:into(piece.evolve) })],
            [piece.blocks, t('sperrt Felder')], [piece.wards, t('wehrt Felder ab')]];
  }

  /* ---------------- ohne Brett (Info-Seite) ---------------- */
  // Zugbild und Regeln, wie eine weisse Figur sie sieht (vorwaerts = oben)
  function card(def, piece){
    const rules = node('ul', undefined, 'rules');
    for (const line of [...slideRules(def, piece, false), ...jumpRules(piece, false), ...specialRules(def, piece)])
      rules.appendChild(node('li', line));
    const box = node('div', undefined, 'info-general');
    box.append(diagram(def, piece, 'w', false), rules);
    return box;
  }

  const legend = piece => t('● Zielfeld · rot = schlagen · ∞ beliebig weit') +
    (piece.blocks ? ' · ' + t('schraffiert = Sperrfeld') : '') + (piece.wards ? ' · ' + t('Schild = Abwehrfeld') : '');

  // Was die Figur vom Feld (x, y) aus auf einem leeren Brett erreicht, aus
  // ihrer Sicht (vorwaerts = +y): Feldnummer -> {move, capture}
  function reachFrom(def, piece, x, y){
    const found = new Map();
    const add = (tx, ty, move, capture) => {
      if (tx < 0 || ty < 0 || tx >= def.width || ty >= def.height || !(move || capture)) return;
      const index = ty * def.width + tx, entry = found.get(index) || { move:false, capture:false };
      found.set(index, { move:entry.move || move, capture:entry.capture || capture });
    };
    piece.slides.forEach(([move, capture], dir) => {
      const m = reach(def, move, dir), c = reach(def, capture, dir);
      const longest = Math.min(Math.max(m, c), Math.max(def.width, def.height));
      for (let k = 1; k <= longest; k++) add(x + DIRS[dir][0] * k, y + DIRS[dir][1] * k, k <= m, k <= c);
    });
    for (const [dx, dy, move, capture] of piece.jumps) add(x + dx, y + dy, !!move, !!capture);
    return found;
  }

  return { render, card, legend, reachFrom };
})();
