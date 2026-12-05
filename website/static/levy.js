'use strict';
/* Levy-Modus: Englisch mit Meme-Spruechen und Sprachausgabe.

   Ein inoffizieller Fan-Spass ohne Verbindung zu Levy Rozman (GothamChess):
   keine Aufnahmen von ihm und keine Nachahmung seiner Stimme - gesprochen wird
   mit der Vorlese-Stimme des Browsers. Wer eigene Aufnahmen benutzen darf,
   legt sie ins Laufzeit-Verzeichnis unter sounds/ (rook, mate, loss, sponsor,
   start, check, win als .mp3, .ogg, .wav oder .m4a), siehe server.py.

   Die Seiten rufen immer dieselben Funktionen auf; ausserhalb des Levy-Modus
   tun sie nichts. Die Texte der Oberflaeche stehen in lang-en.js (LEVY_TEXT). */
window.Levy = (() => {
  const active = I18N.lang === 'levy';
  const MUTE_KEY = 'tomateto.levy.muted';
  const IDLE_AFTER = 45000;      // so lange ueberlegen, bis ein Spruch kommt
  const nothing = () => {};
  if (!active) return { active, chessState:nothing, variantMove:nothing, gameOver:nothing, event:nothing,
                        turn:nothing, coffee:nothing };

  /* ---------------- Sprueche ---------------- */
  // Fest gewuenscht: der Turm, das Matt, die Niederlage und der Sponsor.
  const ROOK = { text:'THEEE ROOOOOK!!!', voice:'The... Rook!', file:'rook', rate:0.55, big:true };
  const MATE = { text:'You will be mated from the back!', file:'mate', big:true };
  const LOSS_TITLE = 'You want advice on the third game?';
  const LOSS_TEXT = 'Win the first and second game first. No one likes you.';
  const LOSS = { text:LOSS_TITLE + ' ' + LOSS_TEXT, file:'loss' };
  const SPONSOR = { text:'But first, a thanks to our sponsor...', file:'sponsor' };
  const NOBODY = { text:'NOBODY.', voice:'Nobody.', rate:0.7 };

  const LINES = {
    start: ["Ladies and gentlemen, let's get into it!", 'New game. Brilliant moves only, please.'],
    check: ["Check! Somebody call the king's lawyer.", 'Check! The king is having a rough day.'],
    queen: ['THE QUEEN! Oh no. Oh no no no.', 'The queen is gone. Press F.'],
    capture: ['Snack.', 'Yoink.', 'That piece had a family.'],
    enPassant: ['En passant is forced. Holy hell.'],
    bongcloud: ['THE BONGCLOUD! Put it in a museum.'],
    knightRim: ['A knight on the rim is dim.'],
    promotion: ['A brand new queen, born on the last rank!'],
    underpromotion: ['Underpromotion?! Absolutely disgusting. I love it.'],
    ownCapture: ['Did you just take your own piece? Friendly fire is on.'],
    transform: ["What? It's evolving!"],
    stalemate: ['STALEMATE?! Are you serious right now?'],
    draw: ['A draw. Everybody loses. Especially our sponsor.'],
    win: ['WHAT A GAME! You actually won!', 'You won? Frame this. Print it. Show your family.'],
    resign: ['Resigning? On stream? Bold.'],
    idle: ['Take your time. Our sponsor can wait. There is no sponsor.', 'Any day now.']
  };
  const FILE_OF = { start:'start', check:'check', win:'win' };

  let lastPicked = '';
  function pick(kind){
    const choices = LINES[kind].filter(text => text !== lastPicked);
    const text = choices.length ? choices[Math.floor(Math.random() * choices.length)] : LINES[kind][0];
    lastPicked = text;
    return { text, file:FILE_OF[kind] };
  }

  /* ---------------- Ton ---------------- */
  let muted = false;
  try{ muted = localStorage.getItem(MUTE_KEY) === '1'; }catch(e){ /* nur Komfort */ }
  let files = {};                 // eigene Aufnahmen: {Name: Adresse}
  fetch('/api/sounds').then(r => r.json()).then(data => { files = data.files || {}; }).catch(nothing);

  const queue = [];
  let playing = null;             // { line, stop }

  function playNext(){
    if (playing || !queue.length) return;
    const line = queue.shift();
    let done = false, timer = null;
    const current = { line, stop:nothing };
    const finish = () => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      if (playing === current){ playing = null; playNext(); }
    };
    playing = current;
    // Manche Browser melden das Ende nie: nach einer Weile geht es trotzdem weiter.
    timer = setTimeout(finish, 12000);
    if (line.file && files[line.file]){
      const audio = new Audio(files[line.file]);
      audio.addEventListener('ended', finish);
      audio.addEventListener('error', finish);
      current.stop = () => { audio.pause(); finish(); };
      audio.play().catch(finish);
    } else if ('speechSynthesis' in window){
      const utterance = new SpeechSynthesisUtterance(line.voice || line.text);
      const voices = speechSynthesis.getVoices();
      utterance.voice = voices.find(v => v.lang === 'en-US') || voices.find(v => /^en/i.test(v.lang)) || null;
      utterance.lang = utterance.voice ? utterance.voice.lang : 'en-US';
      utterance.rate = line.rate || 1;
      utterance.onend = finish;
      utterance.onerror = finish;
      current.stop = () => { speechSynthesis.cancel(); finish(); };
      speechSynthesis.speak(utterance);
    } else finish();
  }

  // Pflicht-Sprueche werden immer gesprochen und unterbrechen die anderen; ein
  // Spruch nebenbei faellt weg, wenn gerade etwas laeuft.
  function voice(line, must){
    if (muted) return;
    if (!must){
      if (playing || queue.length) return;
      queue.push(line);
    } else {
      for (let i = queue.length - 1; i >= 0; i--) if (!queue[i].must) queue.splice(i, 1);
      queue.push({ ...line, must:true });
      if (playing && !playing.line.must) playing.stop();
    }
    playNext();
  }

  function silence(){
    queue.length = 0;
    if (playing) playing.stop();
  }

  /* ---------------- Einblendungen ---------------- */
  function node(tag, text, className){
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  const captions = node('div', undefined, 'levy-captions');
  captions.setAttribute('role', 'status');
  document.body.appendChild(captions);

  function caption(line){
    const box = node('div', line.text, 'levy-caption' + (line.big ? ' big' : ''));
    captions.appendChild(box);
    while (captions.children.length > 3) captions.firstChild.remove();
    setTimeout(() => box.remove(), line.big ? 4200 : 3400);
  }

  function say(line, must = false){
    caption(line);
    voice(line, must);
  }

  let overlay = null;
  function closeOverlay(){
    if (overlay) overlay.remove();
    overlay = null;
  }
  function openOverlay(title, content, actions){
    closeOverlay();
    overlay = node('div', undefined, 'levy-overlay');
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-label', title);
    const box = node('div', undefined, 'box');
    const row = node('div', undefined, 'actions');
    row.append(...actions);
    box.append(node('h2', title), ...content, row);
    overlay.appendChild(box);
    overlay.addEventListener('click', event => { if (event.target === overlay) closeOverlay(); });
    document.body.appendChild(overlay);
    const first = row.querySelector('button, a');
    if (first) first.focus();
  }
  function closeButton(text){
    const button = node('button', text);
    button.type = 'button';
    button.addEventListener('click', closeOverlay);
    return button;
  }
  document.addEventListener('keydown', event => { if (event.key === 'Escape') closeOverlay(); });

  /* ---------------- Zuege ---------------- */
  // info: was an einem Zug bemerkenswert ist. Der Turm geht immer vor.
  function move(info){
    if (info.rook) say(ROOK, true);
    if (info.over) return;                       // dazu spricht gameOver
    const order = ['bongcloud', 'enPassant', 'queen', 'ownCapture', 'underpromotion', 'promotion',
                   'transform', 'check', 'knightRim'];
    let kind = order.find(name => info[name]);
    if (!kind && info.capture && !info.rook && Math.random() < 0.25) kind = 'capture';
    if (kind) say(pick(kind));
  }

  const PIECE_AT = (fen, square) => {
    const cells = [];
    for (const ch of fen.split(' ')[0]){
      if (ch === '/') continue;
      if (/\d/.test(ch)) for (let i = 0; i < +ch; i++) cells.push(null);
      else cells.push(ch);
    }
    const piece = cells[(8 - +square[1]) * 8 + 'abcdefgh'.indexOf(square[0])];
    return piece ? piece.toLowerCase() : null;
  };

  // Standardschach auf der Startseite: zwei Staende des Servers nacheinander.
  function chessState(before, after){
    if (!after) return;
    const running = after.status === 'active';
    turn(running && after.turn === after.color ? 'chess:' + after.id + ':' + after.moves.length : null);
    if (!before || before.id !== after.id){
      if (running && after.moves.length <= 1) event('start');
      return;
    }
    if (after.moves.length !== before.moves.length + 1) return;
    const uci = after.moves[after.moves.length - 1];
    const from = uci.slice(0, 2), to = uci.slice(2, 4), promoted = uci[4] || '';
    const piece = PIECE_AT(before.fen, from), target = PIECE_AT(before.fen, to);
    const enPassant = piece === 'p' && from[0] !== to[0] && !target;
    const castle = piece === 'k' && Math.abs(from.charCodeAt(0) - to.charCodeAt(0)) === 2;
    move({
      rook: piece === 'r' || castle || promoted === 'r',
      over: !running,
      capture: !!target || enPassant,
      enPassant,
      queen: target === 'q',
      promotion: promoted === 'q',
      underpromotion: !!promoted && promoted !== 'q',
      check: !!after.check,
      bongcloud: piece === 'k' && after.moves.length <= 6 && (from + to === 'e1e2' || from + to === 'e8e7'),
      knightRim: piece === 'n' && (to[0] === 'a' || to[0] === 'h')
    });
  }

  // Eigene Spiele: Ein Turm ist, was das Turm-Bild traegt oder so heisst.
  const isRook = type => type.image === 2 || /turm|rook/i.test(type.name);
  const QUEEN_IMAGE = 1;

  // Von board.js, wenn genau ein Zug dazugekommen ist.
  function variantMove(def, previous, state, last){
    const [from, to] = last;
    const color = previous.cells[from][1];
    const before = previous.cells[from], after = state.cells[to], target = previous.cells[to];
    // Von der ziehenden Seite verlassene Felder: der Zug, bei der Rochade auch der Partner.
    const left = previous.cells.map((cell, i) => cell && cell[1] === color && !state.cells[i] ? i : -1).filter(i => i >= 0);
    // En passant: eine gegnerische Figur verschwindet neben dem Zielfeld.
    const enPassant = !target && previous.cells.some((cell, i) => cell && cell[1] !== color && !state.cells[i]);
    const type = def.pieces[before[0]];
    const changed = after[0] !== before[0];
    const lastRank = color ? 0 : def.height - 1;
    const promotion = changed && !!(type.pawn && type.promotion) && Math.floor(to / def.width) === lastRank;
    const ownCapture = !!target && target[1] === color;
    move({
      rook: left.some(i => isRook(def.pieces[previous.cells[i][0]])) || (changed && isRook(def.pieces[after[0]])),
      over: state.status !== 'ongoing',
      capture: !!target || enPassant,
      enPassant,
      ownCapture,
      queen: !!target && !ownCapture && def.pieces[target[0]].image === QUEEN_IMAGE,
      promotion,
      transform: changed && !promotion,
      check: !!state.check
    });
  }

  /* ---------------- Partieende, Anfang, Warten ---------------- */
  const reported = new Set();
  // key: je Partie einmal. overlay:false, wenn die Seite selbst ein Finale zeigt.
  function gameOver({ key, finished, winner, color, reason, overlay:show = true }){
    turn(null);
    if (!finished || reported.has(key)) return;
    reported.add(key);
    if (!winner){ say(pick(reason === 'stalemate' ? 'stalemate' : 'draw'), true); return; }
    if (winner === color){ say(pick('win'), true); return; }
    const mated = reason === 'checkmate';
    if (reason === 'resign') say(pick('resign'), true);
    if (mated) say(MATE, true);
    say(LOSS, true);
    if (show){
      const text = node('p', mated ? LOSS_TITLE + ' ' + LOSS_TEXT : LOSS_TEXT);
      openOverlay(mated ? MATE.text : LOSS_TITLE, [text], [closeButton('Pain. Close.')]);
    }
  }

  function event(kind){
    if (kind === 'start') reported.clear();
    if (LINES[kind]) say(pick(kind));
  }

  let waitingFor = null, waitTimer = null;
  function turn(key){
    if (key === waitingFor) return;
    waitingFor = key;
    clearTimeout(waitTimer);
    if (key) waitTimer = setTimeout(() => { if (!document.hidden) say(pick('idle')); }, IDLE_AFTER);
  }

  /* ---------------- Buy me a coffee ---------------- */
  // Erst der Sponsor, dann ganz klar, wer das Geld wirklich bekommt.
  function coffee(url){
    const reveal = node('p', '...', 'sponsor');
    const honest = node('p', url
      ? 'For real now: this coffee goes to the person who runs ToMateTo. It does NOT go to Levy.'
      : 'For real: the person who runs ToMateTo has not added a donation link yet. So the sponsor really is nobody.',
      'small');
    const actions = [];
    if (url){
      const go = node('a', 'Buy the site owner a coffee (PayPal)', 'go');
      go.href = url;
      go.target = '_blank';
      go.rel = 'noopener noreferrer';
      go.addEventListener('click', () => setTimeout(closeOverlay, 0));
      actions.push(go);
    }
    actions.push(closeButton('Close'));
    openOverlay(SPONSOR.text, [reveal, honest], actions);
    const shown = overlay;
    voice(SPONSOR, true);
    if (!files.sponsor) voice(NOBODY, true);
    setTimeout(() => { if (overlay === shown) reveal.textContent = NOBODY.text; }, 1800);
  }

  /* ---------------- Kopfleiste und Hinweis ---------------- */
  function muteButton(){
    const button = node('button', undefined, 'levy-mute');
    button.type = 'button';
    const paint = () => {
      button.textContent = muted ? '🔇 Voice off' : '🔊 Voice on';
      button.setAttribute('aria-pressed', !muted);
    };
    button.addEventListener('click', () => {
      muted = !muted;
      try{ localStorage.setItem(MUTE_KEY, muted ? '1' : '0'); }catch(e){ /* nur Komfort */ }
      if (muted) silence();
      paint();
    });
    paint();
    return button;
  }

  const side = document.querySelector('.sitebar .side');
  if (side) side.appendChild(muteButton());
  document.body.appendChild(node('p', 'Levy mode is an unofficial fan joke. It is not made by, affiliated with or ' +
    'endorsed by Levy Rozman (GothamChess). The voice is your browser\'s read-aloud voice, not his.', 'levy-note'));

  return { active, chessState, variantMove, gameOver, event, turn, coffee };
})();
