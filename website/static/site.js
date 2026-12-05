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

  const loginUrl = () => '/account?next=' + encodeURIComponent(location.pathname + location.search);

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
        ? t('⏱ Ohne Zug verfällt die Partie in {time} – dann wird dein Platz frei.', { time:duration(left) })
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
    why.textContent = note || t('Tippe auf einen Stern.');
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
        card.append(node('h2', t('Wie hat dir das Spiel gefallen?')), ratingBox(variantId, rating, draw));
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
  const SECTIONS = {
    engine: ['/play', '/variants', '/chess', '/computer', '/info', '/top'],
    players: ['/lobby', '/match'],
    duels: ['/', '/duels', '/analyse'],
    create: ['/editor'],
    account: ['/account']
  };

  function pill(parent, href, text, section, className){
    const a = node('a', undefined, 'pill' + (className ? ' ' + className : ''));
    a.href = href;
    a.appendChild(node('span', text));
    if (SECTIONS[section].includes(here)) a.setAttribute('aria-current', 'page');
    parent.appendChild(a);
    return a;
  }

  if (bar){
    const logo = node('a', undefined, 'logo');
    logo.href = '/';
    logo.setAttribute('aria-label', t('ToMateTo – zur Startseite'));
    logo.innerHTML = 'To<span class="t">Mate</span>To';
    const nav = node('nav');
    pill(nav, '/play', t('Gegen die Engine'), 'engine');
    const lobby = pill(nav, '/lobby', t('Gegen Spieler'), 'players');
    parts.badge = node('span', '', 'count');
    parts.badge.hidden = true;
    lobby.appendChild(parts.badge);
    pill(nav, '/', t('Engine-Duelle'), 'duels');
    pill(nav, '/editor', t('Neues Spiel erstellen'), 'create', 'create');

    const side = node('div', undefined, 'side');
    if (here !== '/admin') side.appendChild(languageSelect());
    // Das eigene Konto steht ganz rechts.
    parts.account = pill(side, '/account', t('Account'), 'account', 'account');
    parts.elo = node('span', '', 'elo');
    parts.elo.hidden = true;
    parts.account.appendChild(parts.elo);
    bar.append(logo, nav, side);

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
    parts.notice.hidden = !status.notice;
    if (parts.notice.textContent !== (status.notice || '')) parts.notice.textContent = status.notice || '';

    const waiting = status.invites + status.my_turn;
    parts.badge.hidden = !waiting;
    parts.badge.textContent = waiting;
    parts.badge.title = t('{invites} Einladung(en), {turns} Partie(n) warten auf dich',
      { invites:status.invites, turns:status.my_turn });

    // Im Levy-Modus gibt es den Knopf immer: Der Witz geht auch ohne PayPal-Link.
    parts.coffee.hidden = !status.donate_url && I18N.lang !== 'levy';
    parts.coffee.href = status.donate_url || '#';

    // Laeuft ein eigenes Spiel gegen den Computer, aber man ist auf einer anderen Seite?
    const running = status.user && status.running_game;
    if (running && !(here === '/chess' || here === '/computer')){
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
    parts.account.firstChild.textContent = user ? user.name : t('Account');
    parts.elo.hidden = !user;
    parts.elo.textContent = user ? (user.guest ? t('Gast') : user.rating + ' Elo') : '';
    parts.account.href = user || here === '/account' ? '/account' : loginUrl();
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
    request, node, refresh, ready, loginUrl, duration, expiryClock, scoreText, ratingBox, rateCard,
    reason: key => REASONS[key] || key,
    onStatus(listener){ listeners.push(listener); if (status) listener(status); },
    get status(){ return status; },
    get user(){ return status ? status.user : null; }
  };
})();
