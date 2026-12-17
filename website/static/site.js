'use strict';
/* Gemeinsames fuer alle Seiten: Anfragen an den Server und die Kopfleiste
   (<div class="sitebar" id="siteBar">). Namen werden immer per textContent
   eingesetzt - sie kommen von anderen Nutzern. */
window.Site = (() => {
  // Was fest im HTML steht, gleich in die gewaehlte Sprache bringen.
  I18N.translatePage(document.body);
  // Zwei Formate: Handy (schmal oder Touch ohne Maus) und Laptop
  const phone = matchMedia('(max-width: 700px)').matches || matchMedia('(pointer: coarse) and (max-width: 900px)').matches;
  document.documentElement.dataset.device = phone ? 'phone' : 'desktop';
  let status = null;
  const listeners = [];
  // Farbschemata des Profils: Akzent, Seitenhintergrund und die Leiste oben.
  // Nur die Profilseite traegt sie (profile.html setzt das Schema des angesehenen Spielers),
  // alle anderen Seiten haben das Grunddesign.
  const SCHEMES = {
    '':      ['#e39a58', '#37261a', '#4b3727'],
    gruen:   ['#7bd66b', '#0f3a1d', '#1f6b35'],
    blau:    ['#5aa9ff', '#0d2547', '#1d4c86'],
    violett: ['#b18cff', '#271446', '#4a2a80'],
    rosa:    ['#ff8fb8', '#3d1229', '#7a2a52'],
    grau:    ['#c9ccd1', '#24272b', '#43484f'],
    rot:     ['#ff7a6b', '#3d1010', '#7c2222'],
    tuerkis: ['#4fe0d0', '#0b3333', '#17635f'],
    nacht:   ['#9fb4ff', '#0a0d1f', '#1c2347'],
  };
  const THEMES = Object.fromEntries(Object.entries(SCHEMES).map(([key, colors]) => [key, colors[0]]));
  const applyTheme = key => {
    const root = document.documentElement.style;
    const names = ['--gold', '--page-bg', '--bar', '--menu-bg', '--glow-1', '--glow-2', '--glow-3'];
    // Grunddesign: die Werte aus common.css/site.css
    if (!key || !SCHEMES[key]){ for (const name of names) root.removeProperty(name); return; }
    const [accent, page, bar] = SCHEMES[key];
    root.setProperty('--gold', accent);
    root.setProperty('--page-bg', page);
    root.setProperty('--bar', bar);
    root.setProperty('--menu-bg', bar);
    // die Lichtflecken im Hintergrund in der Farbe des Schemas
    root.setProperty('--glow-1', accent + '55');
    root.setProperty('--glow-2', bar + 'aa');
    root.setProperty('--glow-3', accent + '22');
  };

  async function request(url, body){
    const options = body === undefined ? {} :
      { method:'POST', headers:{ 'Content-Type':'application/json' }, body: JSON.stringify(body) };
    let response, data;
    try{ response = await fetch(url, options); }
    catch(e){ throw new Error(t('Server nicht erreichbar.')); }
    try{ data = await response.json(); }
    catch(e){ throw new Error(t('Unerwartete Antwort vom Server.')); }
    if (data.error){
      const error = new Error(I18N.server(data.error));
      error.status = response.status;
      error.code = data.code || '';
      throw error;
    }
    return data;
  }

  function node(tag, text, className){
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  /* Rueckmeldung: ein kleines Fenster, anonym (nur Art, Text und die Seite, auf der man war). */
  function openFeedback(){
    if (document.getElementById('feedbackBox')) return;
    const box = node('div', undefined, 'feedback-box');
    box.id = 'feedbackBox';
    const form = node('form', undefined, 'feedback-form');
    form.setAttribute('role', 'dialog');
    form.setAttribute('aria-label', t('Feedback'));
    form.appendChild(node('h2', t('Dein Feedback')));
    form.appendChild(node('p', t('Idee, Fehler, ein Spiel, das dir fehlt oder dir gefällt – alles hilft. Die Nachricht ist anonym. Wenn du eine Antwort möchtest, schreib deine Kontaktdaten in den Text.'), 'hint'));
    const kind = node('select');
    for (const [value, label] of [['idea', t('Idee oder Wunsch')], ['bug', t('Fehler gefunden')],
                                  ['game', t('Zu einem Spiel')], ['other', t('Etwas anderes')]]){
      const option = node('option', label);
      option.value = value;
      kind.appendChild(option);
    }
    const text = node('textarea');
    text.rows = 6;
    text.maxLength = 2000;
    text.required = true;
    text.placeholder = t('Was möchtest du uns sagen?');
    const message = node('p', '', 'feedback-message');
    message.setAttribute('role', 'status');
    const row = node('div', undefined, 'feedback-row');
    const send = node('button', t('Senden'), 'btn primary');
    send.type = 'submit';
    const cancel = node('button', t('Schließen'), 'btn');
    cancel.type = 'button';
    row.append(send, cancel);
    form.append(kind, text, message, row);
    box.appendChild(form);
    const close = () => { box.remove(); document.removeEventListener('keydown', onKey); };
    const onKey = event => { if (event.key === 'Escape') close(); };
    document.addEventListener('keydown', onKey);
    cancel.addEventListener('click', close);
    box.addEventListener('click', event => { if (event.target === box) close(); });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      send.disabled = true;
      message.textContent = '';
      try{
        await request('/api/feedback', { kind: kind.value, text: text.value, page: location.pathname });
        form.replaceChildren(node('h2', t('Danke!')), node('p', t('Deine Nachricht ist angekommen.')), cancel);
        cancel.textContent = t('Schließen');
        setTimeout(() => { if (box.isConnected) close(); }, 4000);
      }catch(error){
        message.textContent = error.message;
        send.disabled = false;
      }
    });
    document.body.appendChild(box);
    text.focus();
  }

  /* Blind-Modus: man sieht nur die eigenen Figuren und die Felder, die sie erreichen;
     der Rest liegt im Nebel. apply(on) setzt die Anzeige; die Wahl bleibt im Browser
     gespeichert. force(true) schaltet ihn fest ein (Blind-Partie gegen einen Menschen). */
  function blindToggle(container, apply){
    if (!container) return { force(){}, on: () => false };
    const label = document.createElement('label');
    label.className = 'blind-toggle';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = localStorage.getItem('blind') === '1';
    box.addEventListener('change', () => { localStorage.setItem('blind', box.checked ? '1' : '0'); apply(box.checked); });
    label.append(box, ' ', t('Blind-Modus (nur sehen, was deine Figuren erreichen)'));
    container.textContent = '';
    container.appendChild(label);
    apply(box.checked);
    return {
      on: () => box.checked,
      force(on){
        box.disabled = !!on;
        label.title = on ? t('In dieser Partie spielen beide blind.') : '';
        if (on && !box.checked){ box.checked = true; apply(true); }
        else if (!on && box.checked !== (localStorage.getItem('blind') === '1')){
          box.checked = localStorage.getItem('blind') === '1'; apply(box.checked);
        }
      }
    };
  }

  /* Der Info-Knopf ("Figuren entdecken") - nur wenn der Computer das Spiel trainiert hat */
  async function infoButton(container, variantId, from){
    for (const old of container.querySelectorAll('.info-button.auto')) old.remove();
    if (!variantId || !container) return;
    try{
      const info = await request('/api/variant-engine/info/' + variantId);
      if (!info.insights) return;
      for (const old of container.querySelectorAll('.info-button.auto')) old.remove();
      const link = node('a', undefined, 'info-button auto');
      link.href = '/info?game=' + variantId + (from ? '&from=' + from : '');   // from: wohin der Pfeil zurueck fuehrt
      link.innerHTML = '<span class="mark" aria-hidden="true">✦</span><span><strong></strong><small></small></span>';
      // PC: "Figuren entdecken"; Handy: "Spiel-Tipps" (aus den Raetseln: "Spiel-Tipps und Regeln")
      const label = link.querySelector('strong');
      label.append(node('span', t('Figuren entdecken'), 'desk-only'),
                   node('span', from === 'puzzles' ? t('Spiel-Tipps und Regeln') : t('Spiel-Tipps'), 'mob-only'));
      link.querySelector('small').textContent = t('Wie stark ist jede Figur? Wohin zieht sie am liebsten? Das hat der Computer gelernt – lies es vor deiner ersten Partie.');
      link.title = link.querySelector('small').textContent;
      container.appendChild(link);
    }catch(e){ /* nebenbei: kein Fehler zeigen */ }
  }

  const loginUrl = () => '/account?next=' + encodeURIComponent(location.pathname + location.search);

  // Ohne Anmeldung: roter Hinweis mit Anmelde-Knopf, statt gleich weiterzuleiten
  function loginNeeded(text){
    let box = document.getElementById('loginNeeded');
    if (!box){
      box = document.createElement('div'); box.id = 'loginNeeded'; box.className = 'login-needed'; box.setAttribute('role', 'alert');
      const link = document.createElement('a'); link.className = 'btn'; link.textContent = t('Als Gast spielen oder anmelden');
      box.append(document.createElement('p'), link);
      const anchor = document.getElementById('error');
      if (anchor) anchor.after(box); else document.body.prepend(box);
    }
    box.firstChild.textContent = text; box.lastChild.href = loginUrl();
  }

  /* ---------------- Fristen ---------------- */
  function duration(seconds){
    seconds = Math.max(0, Math.ceil(seconds));
    const days = Math.floor(seconds / 86400), hours = Math.floor(seconds % 86400 / 3600);
    const minutes = Math.floor(seconds % 3600 / 60);
    if (days) return days === 1 ? t('1 Tag {hours} Std.', { hours }) : t('{days} Tagen {hours} Std.', { days, hours });
    if (hours) return t('{hours} Std. {minutes} Min.', { hours, minutes });
    return t('{time} Minuten', { time:minutes + ':' + String(seconds % 60).padStart(2, '0') });
  }

  /* Zaehlt sichtbar herunter, bis eine Partie wegen Inaktivitaet verfaellt.
     current() liefert den Stand vom Server (mit expires_in) oder null, wenn
     gerade nichts laeuft; onDue() wird einmal aufgerufen, wenn die Zeit um ist.
     expires_in ist relativ - die Uhr des Browsers muss nicht stimmen. */
  function expiryClock(element, current, onDue){
    const deadlines = new WeakMap();
    let reported = null;
    function tick(){
      const state = current();
      element.hidden = !state || state.expires_in === null || state.expires_in === undefined;
      if (element.hidden) return;
      if (!deadlines.has(state)) deadlines.set(state, Date.now() + state.expires_in * 1000);
      const left = (deadlines.get(state) - Date.now()) / 1000;
      element.textContent = left > 0
        ? (matchMedia('(min-width: 761px)').matches ? t('⏱ Ohne Zug verfällt die Partie in {time} – dann wird dein Platz frei.', { time:duration(left) })
                                         : t('⏱ Ohne Zug verfällt die Partie in {time}.', { time:duration(left) }))
        : t('⏱ Die Zeit ist um.');
      element.classList.toggle('soon', left < 120);
      if (left <= 0 && reported !== state){ reported = state; onDue(); }
    }
    setInterval(tick, 1000);
    return tick;
  }

  const REASONS = {
    checkmate:t('Schachmatt'), stalemate:t('Patt'), '50move':t('50-Züge-Regel'),
    repetition:t('dreifache Stellungswiederholung'), insufficient:t('zu wenig Material'),
    no_pieces:t('keine Figuren mehr'), resign:t('Aufgabe'), agreement:t('Remis vereinbart'),
    timeout:t('Gegner hat nicht gezogen'), abort:t('abgebrochen'), move_limit:t('Zuglimit'), idle:t('zu lange kein Zug'),
    account_deleted:t('Konto gelöscht'), account_blocked:t('Konto gesperrt'), new_game:t('abgebrochen')
  };

  /* ---------------- Bewertungen ---------------- */
  const comma = value => I18N.number(value);
  const votes = count => count === 1 ? t('1 Stimme') : t('{n} Stimmen', { n:count });

  // "★ 4,07 · 10 Stimmen" - der gedaempfte Wert, nach dem sortiert wird
  function scoreText(rating){
    if (!rating || !rating.votes) return t('noch keine zählende Stimme');
    return '★ ' + comma(rating.average);
  }

  /* Fuenf Sterne zum Anklicken. rating kommt vom Server (mine, can_vote,
     why_not); onChange bekommt die neue Wertung. */
  function ratingBox(variantId, rating, onChange){
    const box = node('div', undefined, 'rating-box');
    const row = node('div', undefined, 'stars');
    row.setAttribute('role', 'group');
    row.setAttribute('aria-label', t('Deine Bewertung'));
    const why = node('p', '', 'why');
    why.setAttribute('role', 'status');
    async function send(stars){
      const buttons = [...row.querySelectorAll('button')], before = buttons.map(b => b.disabled);
      for (const button of buttons) button.disabled = true;
      try{
        onChange(await request('/api/variants/' + variantId + '/rate', { stars }));
      }catch(e){
        why.textContent = e.message;
        buttons.forEach((button, i) => button.disabled = before[i]);
      }
    }
    for (let n = 1; n <= 5; n++){
      const star = node('button', '★', n <= rating.mine ? 'on' : '');
      star.type = 'button';
      star.title = n === 1 ? t('1 Stern') : t('{n} Sterne', { n });
      star.setAttribute('aria-label', star.title);
      star.setAttribute('aria-pressed', n === rating.mine);
      star.disabled = !rating.can_vote;
      star.addEventListener('click', () => send(n));
      row.appendChild(star);
    }
    if (rating.mine){
      const undo = node('button', t('zurücknehmen'), 'btn small');
      undo.type = 'button';
      undo.addEventListener('click', () => send(0));
      row.appendChild(undo);
    }
    let note = rating.why_not && I18N.server(rating.why_not);
    if (!note && rating.mine){
      note = '✓ ' + t('Gespeichert! Deine Stimme: {n} ★', { n:rating.mine }) +
        (rating.pending ? ' ' + t('(sehr neue Konten zählen erst nach einer Wartezeit)') : '');
      why.classList.add('saved');
    }
    // ohne Stimme keine Zeile: die Sterne zeigen selbst, was ausgewaehlt ist
    why.textContent = note || '';
    box.append(row, why);
    return box;
  }

  /* Die auffaellige Frage unter dem Brett. Eigene Spiele und Standardschach
     werden nie bewertet - dann bleibt die Karte weg. */
  async function rateCard(card, variantId, reveal){
    if (!variantId) return;
    try{
      const variant = await request('/api/variants/' + variantId);
      const own = variant.mine && !variant.original;
      if (!variant.rating || own) return;
      const draw = rating => {
        card.textContent = '';
        card.append(node('h2', t('Wie hat dir die Spielart gefallen?')), ratingBox(variantId, rating, draw));
      };
      draw(variant.rating);
      card.hidden = false;
      if (reveal) card.scrollIntoView({ behavior:'smooth', block:'nearest' });
    }catch(e){ /* nebenbei: kein Fehler zeigen */ }
  }

  /* ---------------- Sprache ---------------- */
  function languageSelect(){
    const label = node('label', undefined, 'language');
    const select = node('select');
    select.setAttribute('aria-label', 'Sprache / Language');
    for (const [code, name] of Object.entries(I18N.LANGUAGES)){
      const option = new Option(name, code, false, code === I18N.lang);
      select.appendChild(option);
    }
    select.addEventListener('change', () => I18N.choose(select.value));
    const globe = node('span', '🌐');
    globe.setAttribute('aria-hidden', 'true');
    label.append(globe, select);
    return label;
  }

  /* ---------------- Kopfleiste ---------------- */
  // Eine Leiste auf jeder Seite, immer dieselben fuenf Eintraege. Welche Seiten
  // zu welchem Eintrag gehoeren, steht in SECTIONS (fuer die Hervorhebung).
  const bar = document.getElementById('siteBar');
  const here = location.pathname === '/index.html' ? '/' : location.pathname;
  const parts = {};
  // Gruppen mit Aufklappmenue; "pages" sind die Seiten, bei denen die Gruppe hervorgehoben wird.
  const MENUS = [
    { id: 'play', title: t('Spielen'), pages: ['/play', '/variants', '/chess', '/computer', '/local', '/lobby', '/match', '/puzzles', '/rush'],
      items: [['/play', t('Gegen die Engine')], ['/chess', t('Schach gegen den Computer')], ['/lobby', t('Gegen Spieler')],
              ['/local', t('Lokal spielen')], ['/puzzles', t('Rätsel')], ['/rush', t('Rätsel-Rush')]] },
    { id: 'discover', title: t('Entdecken'), pages: ['/', '/duels', '/analyse', '/top', '/info', '/contribute'],
      items: [['/top', t('Schach 2.0')], ['/', t('Engine-Duelle')], ['/analyse', t('Analyse')], ['/info', t('Figuren entdecken')],
              ['/contribute', t('Mithelfen')]] }
  ];
  const SECTIONS = { create: ['/editor'], account: ['/account', '/profile', '/friends'] };

  function pill(parent, href, text, section, className){
    const a = node('a', undefined, 'pill' + (className ? ' ' + className : ''));
    a.href = href;
    a.appendChild(node('span', text));
    if (SECTIONS[section].includes(here)) a.setAttribute('aria-current', 'page');
    parent.appendChild(a);
    return a;
  }

  function menu(parent, entry){
    const box = node('div', undefined, 'menu');
    const head = node('button', undefined, 'menu-head');
    head.type = 'button';
    head.setAttribute('aria-haspopup', 'true');
    head.setAttribute('aria-expanded', 'false');
    head.append(node('span', entry.title), node('span', '▾', 'caret'));
    if (entry.pages.includes(here)) head.setAttribute('aria-current', 'page');
    const list = node('div', undefined, 'menu-list');
    let current = null;
    for (const [href, text] of entry.items){
      const link = node('a', text);
      link.href = href;
      if (href === here) link.setAttribute('aria-current', 'page');
      if (href === '/lobby') current = link;
      list.appendChild(link);
    }
    const close = () => { box.classList.remove('open'); head.setAttribute('aria-expanded', 'false'); };
    head.addEventListener('click', event => {
      event.stopPropagation();
      for (const other of document.querySelectorAll('.sitebar .menu.open')) if (other !== box) other.classList.remove('open');
      const open = box.classList.toggle('open');
      head.setAttribute('aria-expanded', String(open));
    });
    box.addEventListener('keydown', event => { if (event.key === 'Escape'){ close(); head.focus(); } });
    document.addEventListener('click', close);
    box.append(head, list);
    parent.appendChild(box);
    return { head, lobby: current };
  }

  if (bar){
    const logo = node('a', undefined, 'logo');
    logo.href = '/';
    logo.setAttribute('aria-label', t('ToMateTo – zur Startseite'));
    logo.innerHTML = 'To<span class="t">Mate</span>To';
    const nav = node('nav');
    const play = menu(nav, MENUS[0]);
    menu(nav, MENUS[1]);
    parts.badge = node('span', '', 'count');
    parts.badge.hidden = true;
    play.lobby.appendChild(parts.badge);
    parts.menuBadge = node('span', '', 'count');
    parts.menuBadge.hidden = true;
    play.head.appendChild(parts.menuBadge);
    pill(nav, '/editor', t('Neues Spiel erstellen'), 'create', 'create');

    const side = node('div', undefined, 'side');
    if (here !== '/admin') side.appendChild(languageSelect());
    // Das eigene Konto steht ganz rechts.
    // Ein Kopf fuer beides: angemeldet das eigene Profil, sonst die Anmeldung.
    parts.account = pill(side, '/profile', t('Anmelden'), 'account', 'account');
    parts.elo = node('span', '', 'elo');
    parts.elo.hidden = true;
    parts.account.appendChild(parts.elo);
    // Neue Nachrichten und Freundschaftsanfragen: kleine Zahl am eigenen Namen
    parts.social = node('span', '', 'count');
    parts.social.hidden = true;
    parts.account.appendChild(parts.social);
    // Zurueck: nur wenn man von einer Seite dieser Website kam - sonst wuerde der Knopf sie verlassen.
    // Mehrmals druecken geht mehrere Seiten zurueck (der Verlauf des Browsers).
    const back = node('button', '←', 'back');
    back.type = 'button';
    back.title = t('Zurück');
    back.setAttribute('aria-label', t('Zurück'));
    let fromHere = false;
    try{ fromHere = !!document.referrer && new URL(document.referrer).origin === location.origin; }catch(e){ /* kein Verweis */ }
    back.hidden = !fromHere || history.length < 2;
    back.addEventListener('click', () => history.back());
    bar.append(back, logo, nav, side);

    // Ein Hinweis des Betreibers (z. B. Wartung), ueber allem
    parts.notice = node('div', '', 'site-notice');
    parts.notice.setAttribute('role', 'status');
    parts.notice.hidden = true;
    document.body.prepend(parts.notice);

    const footer = node('footer', undefined, 'legal-links');
    for (const [href, text] of [['/about', t('Über das Projekt')], ['/impressum', t('Impressum')],
                                ['/datenschutz', t('Datenschutz')]]){
      const link = node('a', text);
      link.href = href;
      footer.appendChild(link);
    }
    const feedbackButton = node('button', t('Feedback'), 'feedback-link');
    feedbackButton.type = 'button';
    feedbackButton.addEventListener('click', openFeedback);
    footer.appendChild(feedbackButton);
    // Spendenknopf: nur ein Link unten, wenn es einen gibt (oder im Levy-Modus)
    parts.coffee = node('a', undefined, 'coffee');
    parts.coffee.hidden = true;
    parts.coffee.target = '_blank';
    parts.coffee.rel = 'noopener noreferrer';
    parts.coffee.title = t('Unterstütze ToMateTo mit einer Spende über PayPal');
    parts.coffee.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9h13v6a5 5 0 01-5 5H9a5 5 0 01-5-5zM17 10h2a3 3 0 010 6h-2M8 3v3M12 3v3"/></svg><span>Buy me a coffee</span>';
    // Im Levy-Modus kommt vor PayPal erst der Sponsor (levy.js).
    parts.coffee.addEventListener('click', event => {
      if (window.Levy && Levy.active){
        event.preventDefault();
        Levy.coffee(status && status.donate_url);
      }
    });
    footer.appendChild(parts.coffee);
    const footLang = languageSelect();
    footLang.classList.add('footer-language');
    footer.appendChild(footLang);
    document.body.appendChild(footer);
  }

  function paint(){
    if (!bar || !status) return;
    const notice = status.notice || (status.compute_paused
      ? t('Die Rechenleistung ist gerade nicht verfügbar. Partien gegen den Computer sind pausiert und laufen nicht ab – sobald der Rechner wieder da ist, geht es weiter.') : '');
    parts.notice.hidden = !notice;
    if (parts.notice.textContent !== notice) parts.notice.textContent = notice;

    const social = (status.friend_requests || 0) + (status.unread_messages || 0);
    const waiting = status.invites + status.my_turn;
    parts.badge.hidden = !waiting;
    parts.menuBadge.hidden = !waiting;
    parts.menuBadge.textContent = waiting;
    parts.badge.textContent = waiting;
    parts.badge.title = t('{invites} Einladung(en), {turns} Partie(n) warten auf dich',
      { invites:status.invites, turns:status.my_turn });
    parts.social.hidden = !social;
    parts.social.textContent = social;
    parts.social.title = t('{n} neue Nachricht(en) / Freundschaftsanfrage(n)', { n:social });

    // Eine Einladung bleibt oben stehen, bis sie beantwortet ist - auf jeder Seite
    const invite = status.user && status.invite;
    if (invite){
      if (!parts.invite){
        parts.invite = node('div', undefined, 'invite-banner');
        parts.invite.setAttribute('role', 'alert');
        parts.notice.after(parts.invite);
      }
      if (parts.invite.dataset.id !== String(invite.id)){
        parts.invite.dataset.id = invite.id;
        parts.invite.textContent = '';
        const text = node('span', invite.slow
          ? t('Du wurdest von {name} zu einer Fernschach-Partie eingeladen: {game}', { name:invite.from, game:I18N.gameName(invite.game) })
          : t('Du wurdest von {name} eingeladen: {game}', { name:invite.from, game:I18N.gameName(invite.game) }));
        if (invite.friendly) text.textContent += ' · ' + t('Freundschaftsspiel (ohne Wertung)');
        const accept = node('button', t('Annehmen'), 'btn small primary');
        const decline = node('button', t('Ablehnen'), 'btn small');
        const more = node('a', t('Alle Anfragen'), 'btn small');
        more.href = '/lobby';
        for (const button of [accept, decline]) button.type = 'button';
        accept.addEventListener('click', async () => {
          accept.disabled = decline.disabled = true;
          try{
            const result = await request('/api/invites/' + invite.id + '/accept', {});
            location.href = '/match?id=' + result.match_id;
          }catch(e){ text.textContent = e.message; accept.disabled = decline.disabled = false; }
        });
        decline.addEventListener('click', async () => {
          accept.disabled = decline.disabled = true;
          try{ await request('/api/invites/' + invite.id + '/decline', {}); }catch(e){ /* schon erledigt */ }
          refresh();
        });
        parts.invite.append(text, accept, decline, more);
      }
    } else if (parts.invite){
      parts.invite.remove();
      parts.invite = null;
    }
    const unread = status.user && status.unread_messages;
    if (unread && here !== '/lobby' && here !== '/friends'){
      if (!parts.chat){
        parts.chat = node('a', undefined, 'invite-banner quiet');
        parts.chat.href = '/friends#chat';
        (parts.invite || parts.notice).after(parts.chat);
      }
      parts.chat.textContent = unread === 1 ? t('1 neue Nachricht – lesen') : t('{n} neue Nachrichten – lesen', { n:unread });
    } else if (parts.chat){
      parts.chat.remove();
      parts.chat = null;
    }

    // Im Levy-Modus gibt es den Knopf immer: Der Witz geht auch ohne PayPal-Link.
    parts.coffee.hidden = !status.donate_url && I18N.lang !== 'levy';
    parts.coffee.href = status.donate_url || '#';

    // Laeuft ein eigenes Spiel gegen den Computer, aber man ist auf einer anderen Seite?
    const running = status.user && status.running_game;
    if (running && !(here === '/chess' || here === '/computer' || here === '/play')){
      if (!parts.running){
        parts.running = node('a', undefined, 'running-game');
        parts.notice.after(parts.running);
      }
      parts.running.href = running.url;
      parts.running.textContent = t('Dein Spiel läuft noch: {game} – zurück zur Partie', { game:I18N.gameName(running.name) });
    } else if (parts.running){
      parts.running.remove();
      parts.running = null;
    }
    const user = status.user;
    parts.account.firstChild.textContent = user ? user.name : t('Anmelden');
    parts.elo.hidden = !user;
    parts.elo.textContent = user ? (user.guest ? t('Gast') : user.rating + ' Elo') : '';
    parts.account.href = user ? '/profile' : here === '/account' ? '/account' : loginUrl();
    // auf dem eigenen Profil ist der Kopf "aktuell", auf fremden nicht
    const own = here === '/account' || (here === '/profile' && user && (!new URLSearchParams(location.search).get('id') ||
                +new URLSearchParams(location.search).get('id') === user.id));
    if (own) parts.account.setAttribute('aria-current', 'page'); else parts.account.removeAttribute('aria-current');
  }

  async function refresh(){
    try{ status = await request('/api/status'); }
    catch(e){ return status; }
    paint();
    for (const listener of listeners) listener(status);
    return status;
  }

  /* Nutzungszaehler fuer den Betreiber: Seite, sichtbare Zeit und welche Knoepfe
     gedrueckt wurden - ohne Kennung, ohne Konto, nie ein Text von der Seite. */
  if (navigator.doNotTrack !== '1'){
    let seconds = 0, clicks = {}, view = true;
    const send = () => {
      if (!view && !seconds && !Object.keys(clicks).length) return;
      const report = { page: location.pathname, seconds: Math.min(seconds, 120), clicks, view };
      seconds = 0; clicks = {}; view = false;
      fetch('/api/usage', { method:'POST', keepalive:true, headers:{ 'Content-Type':'application/json' },
                            body: JSON.stringify(report) }).catch(() => {});
    };
    // Name eines Knopfs: seine id, sonst Linkziel (nur der Pfad) oder Klasse
    const nameOf = element => {
      if (element.id) return element.id;
      if (element.tagName === 'A'){
        const url = new URL(element.href, location.href);
        return url.origin === location.origin ? 'link:' + url.pathname : 'link:extern';
      }
      const parent = element.closest('[id]');
      const own = element.dataset.v || [...element.classList].find(c => !['btn', 'small', 'primary', 'big'].includes(c)) || element.tagName.toLowerCase();
      return (parent ? parent.id + ':' : '') + own;
    };
    document.addEventListener('click', event => {
      const element = event.target.closest && event.target.closest('button, a, summary, input[type=checkbox]');
      if (!element) return;
      const name = nameOf(element).replace(/[^A-Za-z0-9_:\/ .-]/g, '').slice(0, 50);
      if (name) clicks[name] = Math.min((clicks[name] || 0) + 1, 200);
    }, true);
    setInterval(() => { if (!document.hidden) seconds += 5; }, 5000);
    setInterval(send, 30000);
    setTimeout(send, 2000);
    document.addEventListener('visibilitychange', () => { if (document.hidden) send(); });
    window.addEventListener('pagehide', send);
  }

  const ready = refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 5000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });

  return {
    infoButton, blindToggle, THEMES, applyTheme, request, node, refresh, ready, loginUrl, loginNeeded, duration, expiryClock, scoreText, ratingBox, rateCard,
    reason: key => REASONS[key] || key,
    onStatus(listener){ listeners.push(listener); if (status) listener(status); },
    get status(){ return status; },
    get user(){ return status ? status.user : null; }
  };
})();
