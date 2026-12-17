'use strict';
/* Info-Seite eines trainierten Spiels. Alle Zahlen kommen aus insights.json
   (nnue-chess/generalized/src/insights.cpp); Namen von Spielern werden nur per
   textContent gesetzt. */
(() => {
  const $ = id => document.getElementById(id);
  let gameId = +new URLSearchParams(location.search).get('game') || 0;
  const from = new URLSearchParams(location.search).get('from') === 'puzzles' ? 'puzzles' : '';
  const PHASES = ['early', 'mid', 'late'];
  const PHASE_NAME = { early:t('Eröffnung'), mid:t('Mittelspiel'), late:t('Endspiel') };
  const SVG = 'http://www.w3.org/2000/svg';

  let def = null, report = null, unit = 100, unitName = '';
  const view = { type:0, phase:'early', mode:'heat' };

  const node = (tag, text, className) => Site.node(tag, text, className);
  const num = (x, digits = 1) => I18N.number(x, digits);
  // ganze Zahlen mit Tausendertrennung
  const whole = x => Math.round(x).toLocaleString(document.documentElement.lang === 'en' ? 'en-US' : 'de-DE');
  const signed = (x, digits = 0) => (x > 0 ? '+' : x < 0 ? '−' : '±') + num(Math.abs(x), digits);
  const squareName = i => String.fromCharCode(97 + i % def.width) + (Math.floor(i / def.width) + 1);
  const name = type => def.pieces[type].name;
  // Wert in "Bauern" (bzw. der kleinsten Figur)
  const inUnits = cp => cp / unit;
  const unitsText = cp => num(inUnits(cp), 1) + ' × ' + unitName;
  const fightingTypes = () => report.types.map((_, i) => i).filter(i => !report.types[i].royal && report.types[i].value !== null);

  function icon(type, color = 'w'){
    const span = node('span', undefined, 'icon');
    span.innerHTML = pieceSVG(def.pieces[type].image, color);
    return span;
  }
  // focusable: steht die Zelle allein (nicht in einem Knopf), erreicht man ihr
  // Zugbild auch mit der Tastatur
  function pieceCell(type, focusable = false){
    const box = node('span', undefined, 'piece-cell');
    box.append(icon(type), node('span', name(type)));
    box.dataset.piece = type;
    if (focusable) box.tabIndex = 0;
    return box;
  }
  function row(cells, header = false){
    const tr = node('tr');
    for (const content of cells){
      const cell = node(header ? 'th' : 'td');
      if (content instanceof Node) cell.appendChild(content);
      else cell.textContent = content;
      tr.appendChild(cell);
    }
    return tr;
  }

  /* ---------------- Tooltip ---------------- */
  const tip = $('tip');
  function showTip(element, text){
    tip.textContent = text;
    tip.hidden = false;
    const r = element.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.left + r.width / 2 - w / 2)) + 'px';
    tip.style.top = (r.top - h - 8 < 8 ? r.bottom + 8 : r.top - h - 8) + 'px';
  }
  function hover(element, text){
    element.addEventListener('pointerenter', () => showTip(element, text()));
    element.addEventListener('focus', () => showTip(element, text()));
    element.addEventListener('pointerleave', () => { tip.hidden = true; });
    element.addEventListener('blur', () => { tip.hidden = true; });
  }

  /* ---------------- Figurenstaerken ---------------- */
  function renderValues(){
    const order = fightingTypes().sort((a, b) => report.types[b].value - report.types[a].value);
    const largest = Math.max(...order.map(i => Math.max(report.types[i].value, report.types[i].rules_value)), 1);
    // die Regel-Schaetzung auf dieselbe Einheit bringen wie die gelernten Werte
    const ruleUnit = report.unit_type >= 0 ? report.types[report.unit_type].rules_value : 100;
    const scale = ruleUnit > 0 ? unit / ruleUnit : 1;
    const box = $('values');
    box.textContent = '';
    for (const i of order){
      const value = report.types[i].value, rules = report.types[i].rules_value * scale;
      const track = node('div', undefined, 'bar-track');
      track.tabIndex = 0;
      const bar = node('div', undefined, 'bar');
      bar.style.width = Math.max(0, value) / largest * 100 + '%';
      const mark = node('div', undefined, 'rule-mark');
      mark.style.left = 'calc(' + Math.min(100, Math.max(0, rules) / largest * 100) + '% - 1px)';
      track.append(bar, mark);
      hover(track, () => t('{piece}: gelernt {learned}, nach Regeln {rules}',
        { piece:name(i), learned:unitsText(value), rules:unitsText(rules) }));
      box.append(pieceCell(i, true), track, node('div', unitsText(value), 'bar-value'));
    }
    $('valuesSub').textContent = t('Wie viel die Bewertung verliert, wenn eine Figur vom Brett verschwindet. Einheit: ein „{unit}“. Der König hat keinen Materialwert – er darf nie verloren gehen.',
      { unit:unitName });
  }

  /* ---------------- Werte je Phase ---------------- */
  // Wie stark ein Wert bis zum Endspiel waechst, im Verhaeltnis zum Durchschnitt aller Figuren:
  // sonst "wird wichtiger" bei allen, weil Figuren mit weniger Material auf dem Brett mehr zaehlen.
  function phaseChange(i){
    const v = report.types[i].phase_value;
    return v.early !== null && v.late !== null ? (v.late - v.early) / Math.max(Math.abs(v.early), unit / 2) : null;
  }
  function relativeChange(i){
    const all = fightingTypes().map(phaseChange).filter(c => c !== null).sort((a, b) => a - b);
    const own = phaseChange(i);
    if (own === null || !all.length) return 0;
    return own - all[Math.floor(all.length / 2)];
  }

  function renderPhases(){
    const table = $('phaseTable');
    table.textContent = '';
    table.appendChild(row([t('Figur'), ...PHASES.map(p => PHASE_NAME[p]), t('Verlauf')], true));
    for (const i of fightingTypes()){
      const v = report.types[i].phase_value;
      const change = relativeChange(i);
      const small = matchMedia('(max-width: 760px)').matches;   // Handy: nur das Zeichen, damit die Tabelle passt
      const trend = node('span', small ? (change > 0.15 ? '▲' : change < -0.15 ? '▼' : '=') : change > 0.15 ? t('▲ im Endspiel wichtiger als die anderen') : change < -0.15 ? t('▼ im Endspiel weniger wichtig als die anderen') : t('wie die anderen'),
                         change > 0.15 ? 'up' : change < -0.15 ? 'down' : '');
      table.appendChild(row([pieceCell(i, true), ...PHASES.map(p => v[p] === null ? '–' : num(inUnits(v[p]))), trend]));
    }
    $('phaseSub').textContent = t('Spielphasen nach dem Material auf dem Brett: Eröffnung über {early} %, Endspiel höchstens {late} % der Startmenge.',
      { early:Math.round(report.thresholds[0] * 100), late:Math.round(report.thresholds[1] * 100) });
  }

  function renderMobility(){
    const table = $('mobilityTable');
    table.textContent = '';
    table.appendChild(row([t('Figur'), ...PHASES.map(p => t('{phase}: Züge', { phase:PHASE_NAME[p] })),
                           ...PHASES.map(p => t('{phase}: Anzahl', { phase:PHASE_NAME[p] }))], true));
    report.types.forEach((type, i) => {
      table.appendChild(row([pieceCell(i, true), ...PHASES.map(p => type.mobility[p] === null ? '–' : num(type.mobility[p])),
                             ...PHASES.map(p => type.count[p] === null ? '–' : num(type.count[p]))]));
    });
  }

  /* ---------------- Heatmap ---------------- */
  // Stufen: Vergleich zum Feld-Durchschnitt (blau besser, rot schlechter, grau
  // gleich) bzw. Haeufigkeit (eine Farbe, hell = oft)
  const DIVERGING = { negative:['#3a3d37', '#9b2f2f', '#e66767'], positive:['#3a3d37', '#1c5cab', '#6da7ec'] };
  const SEQUENTIAL = ['#2a322c', '#184f95', '#3987e5', '#cde2fb'];
  const mix = (a, b, f) => {
    const pa = parseInt(a.slice(1), 16), pb = parseInt(b.slice(1), 16);
    const channel = shift => Math.round(((pa >> shift) & 255) * (1 - f) + ((pb >> shift) & 255) * f);
    return 'rgb(' + channel(16) + ',' + channel(8) + ',' + channel(0) + ')';
  };
  function ramp(stops, f){
    const x = Math.max(0, Math.min(1, f)) * (stops.length - 1), i = Math.min(stops.length - 2, Math.floor(x));
    return mix(stops[i], stops[i + 1], x - i);
  }
  const inkOn = color => {
    const [r, g, b] = color.match(/\d+/g).map(Number);
    return 0.299 * r + 0.587 * g + 0.114 * b > 140 ? '#0b0b0b' : '#ffffff';
  };

  // Gleiche Skala fuer alle drei Phasen einer Figur, damit sie vergleichbar sind
  function heatScale(type, mode){
    const all = PHASES.flatMap(p => report.types[type][mode][p]).filter(v => v !== null).map(Math.abs).sort((a, b) => a - b);
    if (!all.length) return 1;
    return Math.max(mode === 'heat' ? unit / 4 : 1, all[Math.min(all.length - 1, Math.floor(all.length * 0.97))]);
  }
  const colorFor = (value, scale, mode) => mode === 'heat'
    ? ramp(value < 0 ? DIVERGING.negative : DIVERGING.positive, Math.abs(value) / scale)
    : ramp(SEQUENTIAL, value / scale);

  function heatTip(square, value){
    if (value === null) return t('{square}: hier steht sie (fast) nie – keine Aussage.', { square:squareName(square) });
    if (view.mode === 'seen') return t('{square}: {share} % ihrer Aufenthalte', { square:squareName(square), share:num(value) });
    const units = signed(inUnits(value), 2) + ' × ' + unitName;
    return value >= 0 ? t('{square}: {units} besser als ein durchschnittliches Feld', { square:squareName(square), units })
                      : t('{square}: {units} schlechter als ein durchschnittliches Feld', { square:squareName(square), units });
  }

  function renderHeat(){
    const type = view.type, mode = view.mode;
    const values = report.types[type][mode][view.phase], scale = heatScale(type, mode);
    const grid = $('heat');
    grid.style.setProperty('--cols', def.width);
    grid.textContent = '';
    const showNumbers = def.width <= 10 && def.height <= 12;
    for (let y = def.height - 1; y >= 0; y--){
      grid.appendChild(node('span', String(y + 1), 'axis'));
      for (let x = 0; x < def.width; x++){
        const i = y * def.width + x, value = values[i];
        const cell = node('button', undefined, 'square' + (value === null ? ' empty' : ''));
        cell.type = 'button';
        cell.dataset.i = i;
        for (const on of ['pointerenter', 'focus']) cell.addEventListener(on, () => showReach(i));
        for (const off of ['pointerleave', 'blur']) cell.addEventListener(off, () => showReach(-1));
        if (value !== null){
          const color = colorFor(value, scale, mode);
          cell.style.background = color;
          cell.style.color = inkOn(color);
          if (showNumbers){
            if (mode === 'heat') cell.textContent = signed(inUnits(value), 1);
            else if (value >= 0.5) cell.textContent = num(value, 0);
          }
        }
        cell.setAttribute('aria-label', heatTip(i, value) + ' ' + reachNote(i));
        hover(cell, () => heatTip(i, value) + ' · ' + reachNote(i));
        grid.appendChild(cell);
      }
    }
    grid.appendChild(node('span', '', 'axis'));
    for (let x = 0; x < def.width; x++) grid.appendChild(node('span', String.fromCharCode(97 + x), 'axis file'));

    const legend = $('scale');
    legend.textContent = '';
    const bar = node('div', undefined, 'ramp');
    const ends = node('div', undefined, 'ends');
    if (mode === 'heat'){
      bar.style.background = 'linear-gradient(90deg,' + [...DIVERGING.negative].reverse().join(',') + ',' + DIVERGING.positive.slice(1).join(',') + ')';
      ends.append(node('span', signed(-inUnits(scale), 1)), node('span', '0'), node('span', signed(inUnits(scale), 1)));
      legend.append(node('div', t('Rot: schlechter · Grau: wie im Schnitt · Blau: besser')), bar, ends,
        node('p', t('So berechnet: {piece} wird in vielen echten Stellungen nacheinander auf jedes freie Feld gestellt, und das trainierte Netz bewertet jede davon. Die Zahl ist der Abstand zum Durchschnitt aller Felder, in „{unit}“.',
          { piece:name(type), unit:unitName })));
    } else {
      bar.style.background = 'linear-gradient(90deg,' + SEQUENTIAL.join(',') + ')';
      ends.append(node('span', '0 %'), node('span', num(scale) + ' %'));
      legend.append(node('div', t('Je heller, desto öfter stand die Figur dort')), bar, ends,
        node('p', t('Anteil an allen Aufenthalten dieser Figur in dieser Phase.')));
    }
    legend.appendChild(node('p', t('Immer aus Sicht der Figur: unten ist die eigene Grundreihe (für Schwarz gespiegelt).'), 'hint'));
    $('heatSub').textContent = t('{piece} · {phase}', { piece:name(type), phase:PHASE_NAME[view.phase] });
    renderPattern(type);
    renderMinis();
  }

  /* ---------------- Zugbild ---------------- */
  // Neben der Karte: wie die gewaehlte Figur zieht
  function renderPattern(type){
    const box = $('pattern'), piece = def.pieces[type];
    box.textContent = '';
    box.append(node('h3', t('So zieht {piece}', { piece:name(type) })), PieceInfo.card(def, piece),
      node('p', PieceInfo.legend(piece), 'hint'),
      node('p', t('Zeig auf ein Feld der Karte (oder tipp es an): Punkt = dorthin kann sie ziehen, roter Rahmen = dort kann sie schlagen, auf einem leeren Brett.'), 'hint'));
  }

  const reachedFrom = i => PieceInfo.reachFrom(def, def.pieces[view.type], i % def.width, Math.floor(i / def.width));
  function reachNote(i){
    const n = reachedFrom(i).size;
    return n === 0 ? t('Von dort aus erreicht sie kein Feld.')
      : n === 1 ? t('Von dort aus erreicht sie 1 Feld.') : t('Von dort aus erreicht sie {n} Felder.', { n });
  }
  // from -1: Markierung wegnehmen
  function showReach(from){
    const reached = from < 0 ? new Map() : reachedFrom(from);
    for (const cell of $('heat').querySelectorAll('.square')){
      const entry = reached.get(+cell.dataset.i);
      cell.classList.toggle('from', +cell.dataset.i === from);
      cell.classList.toggle('reach-move', !!entry && entry.move);
      cell.classList.toggle('reach-capture', !!entry && entry.capture);
    }
  }

  // Kleines Fenster beim Zeigen auf eine Figur irgendwo auf der Seite
  const pop = $('pop');
  let popFor = null, pointer = 'mouse';
  function hidePop(){ pop.hidden = true; popFor = null; }
  function showPop(target){
    if (!def) return;
    const type = +target.dataset.piece, piece = def.pieces[type], entry = report.types[type];
    const head = node('div', undefined, 'info-head');
    const title = node('div');
    title.append(node('strong', name(type)), node('div', entry.royal || entry.value === null
      ? t('Der König hat keinen Materialwert.') : t('Gelernter Wert: {value}', { value:unitsText(entry.value) }), 'hint'));
    head.append(icon(type), title);
    pop.textContent = '';
    pop.append(head, PieceInfo.card(def, piece), node('p', PieceInfo.legend(piece), 'hint'));
    pop.hidden = false;
    popFor = target;
    tip.hidden = true;
    placePop(target);
  }
  function placePop(target){
    pop.style.left = pop.style.top = '';
    pop.classList.toggle('sheet', innerWidth <= 700);   // Handy: unten ueber die Breite
    if (innerWidth <= 700) return;
    const r = target.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
    const right = r.right + 14, left = r.left - w - 14;
    const x = right + w <= innerWidth - 8 ? right : left >= 8 ? left : Math.max(8, innerWidth - w - 8);
    const beside = x === right || x === left;
    const y = beside ? r.top - 24 : (r.bottom + h + 10 <= innerHeight ? r.bottom + 10 : r.top - h - 10);
    pop.style.left = x + 'px';
    pop.style.top = Math.max(8, Math.min(innerHeight - h - 8, y)) + 'px';
  }
  const pieceTarget = element => element && element.closest ? element.closest('[data-piece]') : null;
  document.addEventListener('pointerdown', e => { pointer = e.pointerType; }, true);
  document.addEventListener('pointerover', e => {
    const target = pieceTarget(e.target);
    if (target && e.pointerType === 'mouse' && target !== popFor) showPop(target);
  });
  document.addEventListener('pointerout', e => {
    if (popFor && e.pointerType === 'mouse' && pieceTarget(e.target) === popFor && !popFor.contains(e.relatedTarget)) hidePop();
  });
  document.addEventListener('focusin', e => {
    const target = pieceTarget(e.target);
    if (target && pointer !== 'touch' && e.target.matches(':focus-visible')) showPop(target);
  });
  document.addEventListener('focusout', () => { if (pointer !== 'touch') hidePop(); });
  // Antippen: Zellen oeffnen und schliessen das Fenster. Knoepfe waehlen nur die
  // Figur - ihr Zugbild steht dann neben der Karte.
  document.addEventListener('click', e => {
    if (pointer !== 'touch') return;
    const target = pieceTarget(e.target);
    if (!target || target.closest('button') || target === popFor) hidePop();
    else showPop(target);
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') hidePop(); });
  addEventListener('scroll', hidePop, { passive:true });

  function renderMinis(){
    const box = $('minis');
    box.textContent = '';
    report.types.forEach((_, type) => {
      const values = report.types[type][view.mode][view.phase];
      if (values.every(v => v === null)) return;
      const scale = heatScale(type, view.mode);
      const button = node('button', undefined, 'mini');
      button.type = 'button';
      button.setAttribute('aria-pressed', type === view.type);
      button.dataset.piece = type;
      const grid = node('div', undefined, 'm');
      grid.style.setProperty('--cols', def.width);
      for (let y = def.height - 1; y >= 0; y--)
        for (let x = 0; x < def.width; x++){
          const value = values[y * def.width + x], cell = node('i');
          cell.style.background = value === null ? 'rgba(255,255,255,.05)' : colorFor(value, scale, view.mode);
          grid.appendChild(cell);
        }
      button.append(grid, pieceCell(type));
      button.addEventListener('click', () => { view.type = type; syncChips(); renderHeat(); });
      box.appendChild(button);
    });
  }

  function syncChips(){
    document.querySelectorAll('#pieces button').forEach(b => b.setAttribute('aria-pressed', +b.dataset.type === view.type));
  }
  function renderChips(){
    const box = $('pieces');
    box.textContent = '';
    report.types.forEach((_, type) => {
      const button = node('button');
      button.type = 'button';
      button.dataset.type = button.dataset.piece = type;
      button.append(icon(type), node('span', name(type)));
      button.addEventListener('click', () => { view.type = type; syncChips(); renderHeat(); });
      box.appendChild(button);
    });
    syncChips();
  }
  function bindSegment(id, key){
    document.querySelectorAll('#' + id + ' button').forEach(button => button.addEventListener('click', () => {
      view[key] = button.dataset.v;
      document.querySelectorAll('#' + id + ' button').forEach(b => b.setAttribute('aria-pressed', b === button));
      renderHeat();
    }));
  }

  /* ---------------- Hinweise ---------------- */
  // Durchschnitt der Heatmap in einem Brettbereich (aus Sicht von Weiss: Reihe 0 ist hinten)
  function zoneMean(type, phase, inside){
    const values = report.types[type].heat[phase];
    let sum = 0, count = 0;
    values.forEach((v, i) => {
      if (v === null || !inside(i % def.width, Math.floor(i / def.width))) return;
      sum += v; count++;
    });
    return count ? sum / count : null;
  }
  // Wie viel besser in der Mitte als am Rand, wie viel besser vorne als hinten (beide Phasen gemittelt)
  function leanings(type, phases = ['early', 'late']){
    const w = def.width, h = def.height, cx = (w - 1) / 2, cy = (h - 1) / 2;
    const centre = (x, y) => Math.abs(x - cx) <= w / 4 && Math.abs(y - cy) <= h / 4;
    const edge = (x, y) => x === 0 || x === w - 1 || y === 0 || y === h - 1;
    const mean = list => list.reduce((s, v) => s + v, 0) / list.length;
    const diff = (p, q) => mean(phases.map(phase => {
      const one = zoneMean(type, phase, p), two = zoneMean(type, phase, q);
      return one === null || two === null ? 0 : one - two;
    }));
    return { centre: diff(centre, edge), forward: diff((x, y) => y >= h / 2, (x, y) => y < h / 2) };
  }
  // Ein einzelnes Feld nur, wenn es wirklich herausragt: weit besser als alles ausserhalb seiner Nachbarschaft
  function keySquare(type){
    const values = report.types[type].heat.early;
    let best = -1;
    values.forEach((v, i) => { if (v !== null && (best < 0 || v > values[best])) best = i; });
    if (best < 0) return -1;
    const bx = best % def.width, by = Math.floor(best / def.width);
    let rest = -Infinity;
    values.forEach((v, i) => {
      if (v === null || (Math.abs(i % def.width - bx) <= 1 && Math.abs(Math.floor(i / def.width) - by) <= 1)) return;
      rest = Math.max(rest, v);
    });
    return values[best] - rest > 1.5 * unit ? best : -1;
  }

  function hints(){
    const out = [];
    const types = fightingTypes().sort((a, b) => report.types[b].value - report.types[a].value);
    if (types.length > 1){
      // Vergleich mit der Einheit (meist der Bauer), sonst mit der schwaechsten Figur, die noch etwas wert ist
      const top = types[0], unitType = report.unit_type;
      const usable = types.filter(x => report.types[x].value >= report.types[top].value * 0.05);
      const low = unitType >= 0 && unitType !== top && report.types[unitType].value > 10 ? unitType : usable[usable.length - 1];
      out.push(t('Die stärkste Figur ist {top}: so viel wert wie etwa {n} × {low}.',
        { top:name(top), n:num(report.types[top].value / Math.max(report.types[low].value, 1)), low:name(low) }));
    }
    // Tauschregeln: zwei Figuren, die zusammen etwa eine dritte aufwiegen
    let trades = 0;
    for (const big of types){
      for (let a = 0; a < types.length && trades < 2; a++)
        for (let b = a; b < types.length && trades < 2; b++){
          const x = types[a], y = types[b];
          if (x === big || y === big) continue;
          const sum = report.types[x].value + report.types[y].value, v = report.types[big].value;
          if (v > unit * 1.5 && Math.abs(sum - v) <= 0.07 * v){
            out.push(x === y ? t('Tausch-Faustregel: 2 × {a} sind etwa so viel wert wie {big}.', { a:name(x), big:name(big) })
                             : t('Tausch-Faustregel: {a} + {b} sind etwa so viel wert wie {big}.', { a:name(x), b:name(y), big:name(big) }));
            trades++;
          }
        }
    }
    // hoechstens die drei deutlichsten Aenderungen zum Endspiel
    const changes = types.filter(i => phaseChange(i) !== null && Math.abs(relativeChange(i)) > 0.2)
                         .sort((a, b) => Math.abs(relativeChange(b)) - Math.abs(relativeChange(a))).slice(0, 3);
    for (const i of changes){
      const change = relativeChange(i);
      out.push(change > 0 ? t('{piece} wird im Endspiel wichtiger als die anderen Figuren.', { piece:name(i) })
                            : t('{piece} ist im Endspiel weniger wichtig als die anderen Figuren.', { piece:name(i) }));
    }
    // Wo gehoeren die Figuren hin? Nur deutliche Unterschiede, als Faustregel formuliert
    const clear = unit * 0.3;
    report.types.forEach((type, i) => {
      const piece = name(i);
      if (type.royal){
        const early = leanings(i, ['early']), late = leanings(i, ['late']);
        const king = piece === t('König') ? piece : t('König ({piece})', { piece });
        if (early.forward < -clear && late.centre > clear)
          out.push(t('{piece}: zu Beginn hinten in Sicherheit halten – im Endspiel gehört er in die Mitte.', { piece:king }));
        else if (early.forward < -clear)
          out.push(t('{piece}: lange hinten in Sicherheit halten.', { piece:king }));
        else if (late.centre > clear)
          out.push(t('{piece}: im Endspiel aktiv werden und in die Mitte ziehen.', { piece:king }));
        return;
      }
      if (type.pawn){
        const late = leanings(i, ['late']), early = leanings(i, ['early']);
        if (late.forward > clear)
          out.push(t('{piece}: je weiter vorn, desto wertvoller – im Endspiel lohnt es sich, ihn vorzuschieben.', { piece }));
        if (early.centre > clear)
          out.push(t('{piece}: In der Eröffnung sind die mittleren mehr wert als die am Rand.', { piece }));
        return;
      }
      const lean = leanings(i);
      const centre = lean.centre > clear ? 1 : lean.centre < -clear ? -1 : 0;
      const forward = lean.forward > clear ? 1 : lean.forward < -clear ? -1 : 0;
      if (centre > 0 && forward > 0)
        out.push(t('{piece}: ab in die Mitte und nach vorne – dort ist die Figur am stärksten.', { piece }));
      else if (centre > 0 && forward < 0)
        out.push(t('{piece}: zentral, aber aus der eigenen Hälfte heraus spielen – nicht zu früh vorpreschen.', { piece }));
      else if (centre > 0)
        out.push(t('{piece} gehört in die Mitte – am Rand verliert die Figur deutlich an Kraft.', { piece }));
      else if (centre < 0)
        out.push(t('{piece} fühlt sich am Rand wohl – in der Mitte bringt die Figur kaum mehr.', { piece }));
      else if (forward > 0)
        out.push(t('{piece} wird in der gegnerischen Hälfte stark – bring die Figur nach vorne.', { piece }));
      else if (forward < 0)
        out.push(t('{piece} wirkt am besten aus der eigenen Hälfte heraus – nicht zu früh nach vorne.', { piece }));
      const key = keySquare(i);
      if (key >= 0)
        out.push(t('{piece}: {square} ist ein echtes Schlüsselfeld – dort ist die Figur viel mehr wert als anderswo.',
          { piece, square:squareName(key) }));
    });
    return out;
  }

  function renderTips(){
    const list = $('tips');
    list.textContent = '';
    // Handy: nur die drei wichtigsten Hinweise (die Liste ist nach Wichtigkeit geordnet)
    const lines = hints();
    for (const line of matchMedia('(max-width: 760px)').matches ? lines.slice(0, 3) : lines) list.appendChild(node('li', line));
  }

  /* ---------------- Siege nach Farbe ---------------- */
  // Aus den Uebungspartien der letzten Trainingsrunden (insights.json)
  function renderBalance(){
    const balance = report.training && report.training.balance;
    $('balancePanel').hidden = !balance || !balance.games;
    if ($('balancePanel').hidden) return;
    const bar = $('balance'), key = $('balanceKey');
    bar.textContent = key.textContent = '';
    for (const [field, label, style] of [['white_wins', t('Weiß gewinnt'), 'white-won'],
                                         ['draws', t('Remis'), 'drawn'],
                                         ['black_wins', t('Schwarz gewinnt'), 'black-won']]){
      const count = balance[field], share = count / balance.games * 100;
      const part = node('span', share >= 10 ? num(share) + ' %' : '', style);
      part.style.flex = count + ' 1 0';
      bar.appendChild(part);
      const entry = node('span');
      const swatch = node('i', undefined, 'sw ' + style);
      entry.append(swatch, label + ': ' + whole(count) + ' (' + num(share) + ' %)');
      key.appendChild(entry);
    }
    $('balanceSub').textContent = t('{games} Übungspartien, die der Computer in den letzten Trainingsrunden gegen sich selbst gespielt hat. Im Schnitt {plies} Halbzüge.',
      { games:whole(balance.games), plies:num(balance.avg_plies) });
  }

  /* ---------------- Regeln aller Figuren (Knopf oben) ---------------- */
  function renderRules(){
    const list = $('rulesList');
    list.textContent = '';
    $('rulesLegend').textContent = PieceInfo.legend(def.pieces[0]);
    def.pieces.forEach((piece, i) => {
      const block = node('div', undefined, 'rule-piece');
      const head = node('h3');
      const icon = node('span', undefined, 'icon');
      icon.innerHTML = pieceSVG(piece.image, 'w');
      head.append(icon, name(i));
      block.append(head, PieceInfo.card(def, piece));
      list.appendChild(block);
    });
  }
  $('rulesToggle').addEventListener('click', () => {
    const on = !document.body.classList.contains('rules-only');
    document.body.classList.toggle('rules-only', on);
    $('rulesPanel').hidden = !on;
    $('rulesToggle').setAttribute('aria-pressed', on);
    $('rulesToggle').textContent = on ? t('Tipps') : t('Regeln');
    scrollTo(0, 0);
  });

  /* ---------------- Laden ---------------- */
  function show(data){
    def = I18N.definition(data.game.definition, data.game.builtin ? 'Standardschach' : '-');
    report = data.report;
    const unitType = report.unit_type;
    unit = unitType >= 0 && report.types[unitType].value > 10 ? report.types[unitType].value : 100;
    unitName = unitType >= 0 ? name(unitType) : t('Bauerneinheit');
    view.type = fightingTypes().sort((a, b) => report.types[b].value - report.types[a].value)[1] ?? 0;
    const gameName = data.game.builtin ? I18N.gameName(data.game.name) : data.game.name;
    $('title').textContent = matchMedia('(max-width: 760px)').matches ? t('{game} – Spiel-Tipps', { game:gameName }) : t('{game} – Figuren entdecken', { game:gameName });
    document.title = 'ToMateTo – ' + gameName;
    $('summary').textContent = t('Wie stark ist jede Figur, wohin zieht sie am liebsten, und wie bewegt sie sich? Das hat der Computer beim Üben dieses Spiels gelernt.');
    // Der Pfeil fuehrt dorthin zurueck, woher man kam: aus den Raetseln wieder ins offene Raetsel
    if (from === 'puzzles'){ $('back').href = '/puzzles'; $('back').textContent = t('← Zum Rätsel'); }
    else $('back').href = '/play?id=' + data.game.id;
    $('playLink').href = data.game.builtin ? '/chess' : '/play?id=' + data.game.id;
    $('content').hidden = false;
    renderValues();
    renderTips();
    renderBalance();
    renderChips();
    renderHeat();
    renderPhases();
    renderMobility();
    renderRules();
  }

  bindSegment('phaseSeg', 'phase');
  bindSegment('modeSeg', 'mode');
  addEventListener('scroll', () => { tip.hidden = true; }, { passive:true });

  async function load(id){
    $('error').textContent = '';
    try{
      show(await Site.request('/api/variants/' + id + '/insights'));
    }catch(e){
      $('content').hidden = true;
      $('error').textContent = e.message;
    }
  }

  // Auswahlliste oben: alle Spiele, zu denen der Computer schon etwas gelernt hat
  async function fillPicker(){
    const pick = $('gamePick');
    let games = [];
    try{ games = (await Site.request('/api/variants')).variants.filter(v => v.training && v.training.insights); }
    catch(e){ /* dann nur das gewuenschte Spiel */ }
    const tenByTen = games.find(v => v.name === '10x10 Chess');
    if (!gameId) gameId = (tenByTen || games[0] || {}).id || 0;   // ohne Angabe: das 10x10
    if (tenByTen) games = [tenByTen, ...games.filter(v => v !== tenByTen)];
    for (const v of games){
      const option = node('option', v.builtin ? I18N.gameName(v.name)
        : v.name + ' (' + v.width + '×' + v.height + (v.original ? ', Original' : v.owner ? ', ' + t('von {owner}', { owner:v.owner }) : '') + ')');
      option.value = v.id;
      pick.appendChild(option);
    }
    pick.value = String(gameId);
    pick.closest('.game-pick').hidden = games.length < 2;
    pick.addEventListener('change', () => {
      gameId = +pick.value;
      history.replaceState(null, '', '/info?game=' + gameId + (from ? '&from=' + from : ''));
      load(gameId);
    });
  }

  (async () => {
    await Site.ready;
    await fillPicker();
    if (gameId && !new URLSearchParams(location.search).get('game')) history.replaceState(null, '', '/info?game=' + gameId + (from ? '&from=' + from : ''));
    load(gameId);
  })();
})();
