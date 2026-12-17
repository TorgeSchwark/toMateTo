'use strict';
/* Spielbrett fuer beliebige Varianten - fuer "Eigene Spiele" (beide Farben an
   einem Geraet) und Partien gegen andere (nur die eigene Farbe).
   Legale Zuege kommen immer vom Server. */
window.VariantBoard = function ({ board, chooser, chooserTitle, choices, info, onMove, onSelect }){
  const KIND = { NORMAL:0, DOUBLE:1, EN_PASSANT:2, CASTLE:3, EVOLVE:4 };
  const view = { def:null, state:null, last:null, mine:null, flipped:false, selected:null, hints:[], blind:false,
                 facing:false, fog:null };

  const squareName = i => String.fromCharCode(97 + i % view.def.width) + (Math.floor(i / view.def.width) + 1);
  const movesFrom = i => view.state.legal.filter(m => m[0] === i);
  const colorIndex = turn => turn === 'w' ? 0 : 1;
  // mine: 'both', 'w', 'b' oder null (nur ansehen)
  const mayMove = () => view.mine === 'both' || view.mine === view.state.turn;

  /* ---------------- erweiterte Regeln ---------------- */
  // Ist `move` die Bauernumwandlung? Sonst ist ein Zug mit move[2] >= 0 eine
  // Verwandlung.
  function isPromotion(move){
    const cell = view.state.cells[move[0]], type = view.def.pieces[cell[0]];
    const lastRank = cell[1] ? 0 : view.def.height - 1;
    return !!(type.pawn && type.promotion) && Math.floor(move[1] / view.def.width) === lastRank;
  }
  const isTransform = move => move[2] >= 0 && !isPromotion(move);
  const takesOwn = move => {
    if (move[3] === KIND.EVOLVE || move[3] === KIND.CASTLE) return false;
    const target = view.state.cells[move[1]];
    return !!target && target[1] === view.state.cells[move[0]][1];
  };
  // Sperr- und Abwehrfelder wirken nur, solange sie leer sind
  const closedSquares = () => new Set(Object.values(view.state.zones || {}).flat().filter(i => !view.state.cells[i]));
  // Welches Team welches leere Feld abwehrt: Feld -> Bit 1 = Weiss, Bit 2 = Schwarz
  function wardTeams(){
    const found = new Map();
    for (const [from, squares] of Object.entries(view.state.wards || {})){
      const piece = view.state.cells[+from];
      if (!piece) continue;
      for (const i of squares) if (!view.state.cells[i]) found.set(i, (found.get(i) || 0) | (piece[1] ? 2 : 1));
    }
    return found;
  }

  // Die Zeichen der erweiterten Regeln erklaert die Legende unter dem Brett nur
  // bei Spielen, in denen es sie gibt.
  function explainSigns(def){
    const parts = [
      [def.pieces.some(p => p.blocks && p.blocks.length), 'closed', '', t('Sperrfeld: leer kommt niemand hinein oder hindurch')],
      [def.pieces.some(p => p.wards && p.wards.length), 'warded', '', t('Abwehrfeld: leer kommt nur das eigene Team hinein oder hindurch')],
      [def.pieces.some(p => p.capture_own), 'own', '', t('eigene Figur, die sie schlagen darf')],
      [def.pieces.some(p => p.transform_capture || p.transform_move || p.evolve), 'morph', '⇄', t('mit Verwandlung')]
    ].filter(part => part[0]);
    for (const line of document.querySelectorAll('.legend-ext')){
      line.hidden = !parts.length;
      line.textContent = '';
      for (const [, kind, sign, text] of parts){
        const sample = document.createElement('i');
        sample.className = kind;
        sample.textContent = sign;
        line.append(line.childNodes.length ? ' · ' : '', sample, text);
        if (kind === 'warded'){
          const dark = document.createElement('i');
          dark.className = 'warded team-b';
          line.append(' (', sample.cloneNode(), t('Weiß'), ', ', dark, t('Schwarz'), ')');
        }
      }
    }
  }

  function selection(){
    const cell = view.selected === null || !view.state ? null : view.state.cells[view.selected];
    if (!cell) return null;
    const own = cell[1] === colorIndex(view.state.turn);
    const targets = own ? movesFrom(view.selected) : [];
    return { name: view.def.pieces[cell[0]].name, color: cell[1] ? 'b' : 'w', own,
             targetCount: new Set(targets.map(m => m[1])).size, targets };
  }

  /* Blind-Modus: sichtbar sind nur die Felder mit eigenen Figuren und alle Felder, auf die
     eine eigene Figur ziehen oder schlagen kann - der Rest liegt im Nebel. Wer "eigen" ist:
     die eigene Farbe, beim Spiel an einem Geraet die Seite am Zug. */
  function visibleSquares(){
    const state = view.state;
    const me = view.mine === 'w' || view.mine === 'b' ? colorIndex(view.mine) : colorIndex(state.turn);
    const seen = new Set();
    state.cells.forEach((cell, i) => { if (cell && cell[1] === me) seen.add(i); });
    // legal: Zuege der Seite am Zug; reach: was die andere Seite koennte
    for (const m of (colorIndex(state.turn) === me ? state.legal : state.reach) || []) seen.add(m[1]);
    for (const [from, targets] of Object.entries(state.attacks || {})){
      const piece = state.cells[+from];
      if (!piece || piece[1] !== me) continue;
      for (const sq of targets){ const there = state.cells[sq]; if (there && there[1] !== me) seen.add(sq); }
    }
    return seen;
  }

  function addMark(element, kind){
    const mark = document.createElement('span');
    mark.className = 'hl ' + kind;
    element.appendChild(mark);
  }
  function addCoordinate(element, kind, text){
    const span = document.createElement('span');
    span.className = 'coord ' + kind;
    span.textContent = text;
    element.appendChild(span);
  }

  function render(){
    const { def, state, last } = view;
    if (!def || !state) return;
    board.style.setProperty('--cols', def.width);
    board.style.setProperty('--rows', def.height);
    board.textContent = '';

    const over = state.status !== 'ongoing';
    // Nebel nur in einer laufenden Partie, in der man selbst zieht
    const fog = view.blind && !over && view.mine !== null ? visibleSquares() : null;
    view.fog = fog;
    const chosen = selection();
    const targets = chosen ? chosen.targets : [];
    const reach = [];   // nur Felder, auf die man wirklich ziehen kann
    // Rot: die Schlaglinien der gewaehlten Figur - wo sie von hier aus
    // grundsaetzlich schlagen kann. Eigene Figuren halten sie nicht auf,
    // gegnerische schon. Was wirklich geht, zeigen Punkte und Ringe.
    const red = new Set();
    const closed = over ? new Set() : closedSquares();
    const chosenZone = new Set(chosen && state.zones ? state.zones[view.selected] || [] : []);
    const warded = over ? new Map() : wardTeams();
    const chosenWard = new Set(chosen && state.wards ? state.wards[view.selected] || [] : []);

    for (let row = 0; row < def.height; row++){
      for (let col = 0; col < def.width; col++){
        const x = view.flipped ? def.width - 1 - col : col;
        const y = view.flipped ? row : def.height - 1 - row;
        const i = y * def.width + x;
        const cell = state.cells[i];
        const element = document.createElement('button');
        element.type = 'button';
        element.className = 'cell' + ((x + y) % 2 === 0 ? ' dark' : '');
        element.dataset.sq = i;
        let label = squareName(i);
        const hidden = !!fog && !fog.has(i);
        if (hidden){ element.classList.add('fog'); label += ' – ' + t('im Nebel'); }

        // Bei einer Auswahl keine gelbe Markierung des letzten Zugs: sie
        // wuerde das Rot verfaelschen.
        if (last && !chosen && !hidden && (i === last[0] || i === last[1])) element.classList.add('last');
        if (state.royals_in_check.includes(i) && !hidden) element.classList.add('check');
        if (i === view.selected) element.classList.add('selected');
        if (view.hints.includes(i)) element.classList.add('hint');
        if (red.has(i)) element.classList.add('attack');

        if (cell && !hidden){
          const type = def.pieces[cell[0]];
          element.innerHTML = pieceSVG(type.image, cell[1] ? 'b' : 'w');
          // Am Tisch gegenueber: die schwarzen Figuren schauen zum schwarzen Spieler
          if (view.facing && cell[1] === 1) element.classList.add('upside');
          element.classList.add(cell[1] === colorIndex(state.turn) && !over ? 'mine' : 'theirs');
          label += ' ' + type.name + ' (' + (cell[1] ? t('Schwarz') : t('Weiß')) + ')';
        }

        if (!hidden && (closed.has(i) || chosenZone.has(i))){
          addMark(element, chosenZone.has(i) ? 'closed of-chosen' : 'closed');
          label += ' – ' + (chosenZone.has(i) ? t('von der gewählten Figur gesperrt') : t('gesperrt'));
        }

        if (!hidden && (warded.has(i) || chosenWard.has(i))){
          const teams = (warded.get(i) || 0) | (chosenWard.has(i) ? (chosen.color === 'b' ? 2 : 1) : 0);
          addMark(element, 'warded' + (teams === 3 ? ' team-both' : teams === 2 ? ' team-b' : '') +
                  (chosenWard.has(i) ? ' of-chosen' : ''));
          label += ' – ' + (chosenWard.has(i) ? t('von der gewählten Figur abgewehrt') : t('abgewehrt')) +
            ' (' + (teams === 3 ? t('Weiß') + ' + ' + t('Schwarz') : teams === 2 ? t('Schwarz') : t('Weiß')) + ')';
        }

        const here = targets.filter(m => m[1] === i);
        if (here.length){
          if (mayMove()) element.classList.add('can');
          const special = here.some(m => m[3] === KIND.CASTLE || m[3] === KIND.EN_PASSANT);
          const evolves = here.some(m => m[3] === KIND.EVOLVE);
          const castles = here.some(m => m[3] === KIND.CASTLE);
          const capture = (!!cell && !evolves && !castles) || here.some(m => m[3] === KIND.EN_PASSANT);
          const own = here.some(takesOwn);
          if (capture) element.classList.add('attack');   // Schlagfeld: rot unterlegt, wie im Zugbild
          if (!evolves) addMark(element, 'dot');
          if (here.some(isTransform)) addMark(element, 'morph');
          label += ' – ' + (evolves ? t('antippen zum Entwickeln') : t('möglicher Zug')) + (own ? ' ' + t('(schlägt eine eigene Figur)') : '') +
            (here.some(isTransform) ? ' ' + t('(mit Verwandlung)') : '');
        }
        if (reach.includes(i)) addMark(element, cell ? 'ghost capture' : 'ghost');
        if (red.has(i)) label += ' – ' + t('auf der Schlaglinie der gewählten Figur');
        if (targets.some(m => m[3] === KIND.CASTLE && m[4] === i)) element.classList.add('partner');

        if (col === 0) addCoordinate(element, 'rank', y + 1);
        if (row === def.height - 1) addCoordinate(element, 'file', String.fromCharCode(97 + x));
        element.setAttribute('aria-label', label);
        element.addEventListener('click', () => click(i));
        board.appendChild(element);
      }
    }
    PieceInfo.render(info, { def, state, square: view.selected, flipped: view.flipped, chosen,
                             over: view.mine === null });
    if (onSelect) onSelect(chosen);
  }

  function click(i){
    if (!view.state) return;
    if (view.selected !== null && mayMove()){
      const chosen = selection();
      const options = chosen && chosen.own ? movesFrom(view.selected).filter(m => m[1] === i) : [];
      if (options.length){
        // Eine eigene Figur zu schlagen, will bestaetigt sein: sonst will man
        // sie vielleicht nur anklicken.
        const own = options.some(takesOwn);
        // Entwickeln braucht immer eine Bestaetigung (zweiter Klick auf die Figur)
        if (options.length === 1 && !own && options[0][3] !== KIND.EVOLVE) onMove(options[0]);
        else ask(options, own ? i : null);
        return;
      }
    }
    // im Nebel laesst sich nichts anklicken
    const unseen = view.fog && !view.fog.has(i);
    view.selected = view.state.cells[i] && view.selected !== i && !unseen ? i : null;
    render();
  }

  // Mehrere Zuege auf dasselbe Feld (Umwandlungsfigur, Verwandeln oder nicht,
  // Rochade/Zug) oder die Rueckfrage vor dem Schlagen einer eigenen Figur
  // (ownSquare).
  function ask(options, ownSquare = null){
    choices.textContent = '';
    const color = view.state.turn;
    const transforms = options.some(isTransform);
    chooserTitle.textContent = ownSquare !== null
      ? t('Eigene Figur schlagen: {piece}?', { piece:view.def.pieces[view.state.cells[ownSquare][0]].name })
      : options.some(m => m[2] >= 0 && !isTransform(m)) ? t('Umwandeln in …')
      : options.some(m => m[3] === KIND.EVOLVE) ? t('Entwickeln? Das ist dein ganzer Zug.')
      : transforms ? t('Verwandeln?') : t('Welcher Zug?');
    for (const move of options){
      const button = document.createElement('button');
      button.type = 'button';
      const shown = move[2] >= 0 ? move[2] : view.state.cells[move[0]][0];
      const icon = document.createElement('span');
      icon.className = 'big';
      icon.innerHTML = pieceSVG(view.def.pieces[shown].image, color);
      const text = document.createElement('span');
      const into = { piece:view.def.pieces[shown].name };
      text.textContent = move[3] === KIND.CASTLE ? t('Rochade')
        : isTransform(move) ? (ownSquare !== null ? t('Schlagen und zu {piece} werden', into) : t('zu {piece} werden', into))
        : move[2] >= 0 ? view.def.pieces[shown].name
        : ownSquare !== null ? (transforms ? t('Schlagen, nicht verwandeln') : t('Ja, schlagen'))
        : transforms ? t('Nicht verwandeln')
        : move[3] === KIND.EN_PASSANT ? 'en passant' : move[3] === KIND.DOUBLE ? t('Doppelschritt') : t('normaler Zug');
      button.append(icon, text);
      button.addEventListener('click', () => { chooser.hidden = true; onMove(move); });
      choices.appendChild(button);
    }
    if (ownSquare !== null){
      const select = document.createElement('button');
      select.type = 'button';
      select.textContent = t('Nein, diese Figur auswählen');
      select.addEventListener('click', () => { chooser.hidden = true; view.selected = ownSquare; render(); });
      choices.appendChild(select);
    }
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.textContent = t('Abbrechen');
    cancel.addEventListener('click', () => { chooser.hidden = true; });
    choices.appendChild(cancel);
    chooser.hidden = false;
    choices.firstChild.focus({ preventScroll:true });
  }

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && view.state){ chooser.hidden = true; view.selected = null; render(); }
  });

  return {
    // Neue Stellung anzeigen. Steht die angeklickte Figur noch auf ihrem Feld
    // (z.B. nach dem Zug des Gegners), bleibt sie angeklickt - so sieht man
    // sofort, was sie jetzt kann.
    show(def, state, { last = null, mine = null } = {}){
      const before = view.selected !== null && view.state ? view.state.cells[view.selected] : null;
      const now = before && JSON.stringify(view.def) === JSON.stringify(def) ? state.cells[view.selected] : null;
      const selected = now && now[0] === before[0] && now[1] === before[1] ? view.selected : null;
      const previous = view.state, sameGame = view.def && JSON.stringify(view.def) === JSON.stringify(def);
      Object.assign(view, { def, state, last, mine, selected });
      chooser.hidden = true;
      explainSigns(def);
      render();
      // Ist gerade ein Zug dazugekommen? (Nicht bei Zug zurueck, Neuladen oder
      // wenn dieselbe Stellung noch einmal kommt.) Der Levy-Modus hoert zu.
      if (window.Levy && sameGame && previous && last && previous.turn !== state.turn){
        const mover = previous.cells[last[0]];
        if (mover && mover[1] === colorIndex(previous.turn) && !state.cells[last[0]] && state.cells[last[1]])
          Levy.variantMove(def, previous, state, last);
      }
    },
    render,
    selection,
    setFlipped(value){ view.flipped = value; render(); },
    // Felder, die ein Tipp hervorhebt
    setHints(squares){ view.hints = squares || []; if (view.state) render(); },
    // Blind: man sieht nur die eigenen Figuren und die Felder, die sie erreichen (siehe visibleSquares)
    setBlind(on){ view.blind = !!on; if (view.state) render(); },
    // Am Tisch gegenueber spielen: schwarze Figuren auf dem Kopf (zum schwarzen Spieler gedreht)
    setFacing(on){ view.facing = !!on; if (view.state) render(); },
    flip(){ view.flipped = !view.flipped; render(); },
    // Text fuer die Zugliste, vor dem Ausfuehren des Zugs aufrufen
    describe(move){
      const type = view.def.pieces[view.state.cells[move[0]][0]];
      if (move[3] === KIND.EVOLVE) return type.name + ' ' + squareName(move[0]) + ' ⇒ ' + view.def.pieces[move[2]].name;
      const capture = (move[3] !== KIND.CASTLE && !!view.state.cells[move[1]]) || move[3] === KIND.EN_PASSANT;
      let text = type.name + ' ' + squareName(move[0]) + (capture ? '×' : '–') + squareName(move[1]);
      if (takesOwn(move)) text += ' ' + t('(eigene Figur)');
      if (move[3] === KIND.CASTLE) text += ' ' + t('(Rochade)');
      if (move[3] === KIND.EN_PASSANT) text += ' e.p.';
      if (move[2] >= 0) text += (isTransform(move) ? ' → ' : ' = ') + view.def.pieces[move[2]].name;
      return text;
    }
  };
};
