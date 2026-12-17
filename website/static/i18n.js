'use strict';
/* Sprachauswahl: Deutsch, English, Levy.
   Deutsch ist die Quelle: Im Code steht der deutsche Satz, t() liefert die
   gewaehlte Sprache. Die Woerterbuecher stehen in lang-en.js (Levy ist Englisch
   plus eigene Saetze aus levy.js). tests/test_i18n.py meldet fehlende Saetze.
   Namen von Spielen und Figuren stammen von Nutzern und bleiben, wie sie sind -
   nur das eingebaute Standardschach wird uebersetzt. */
window.I18N = (() => {
  // Den Levy-Modus gibt es nur, wenn er auf der Admin-Seite eingeschaltet ist
  // (config.js kommt vom Server).
  const LEVY = !!(window.SITE_CONFIG && SITE_CONFIG.levy);
  const LANGUAGES = LEVY ? { de:'Deutsch', en:'English', levy:'Levy' } : { de:'Deutsch', en:'English' };
  const KEY = 'tomateto.lang';

  function remember(lang){
    try{ localStorage.setItem(KEY, lang); }catch(e){ /* nur Komfort */ }
  }

  function pick(){
    // Die Admin-Seite ist fuer den Betreiber und bleibt deutsch.
    if (location.pathname === '/admin') return 'de';
    // ?lang=levy macht aus einem Link eine Einladung in dieser Sprache.
    const wanted = new URLSearchParams(location.search).get('lang');
    // Ist Levy aus, wird daraus English - ohne die Wahl zu vergessen.
    if (wanted === 'levy' && !LEVY) return 'en';
    if (Object.hasOwn(LANGUAGES, wanted || '')){ remember(wanted); return wanted; }
    try{
      const saved = localStorage.getItem(KEY);
      if (saved === 'levy' && !LEVY) return 'en';
      if (Object.hasOwn(LANGUAGES, saved || '')) return saved;
    }catch(e){ /* nur Komfort */ }
    return /^de\b/i.test(navigator.language || 'de') ? 'de' : 'en';
  }

  const lang = pick();
  const english = lang !== 'de';

  const fill = (text, values) => !values ? text :
    text.replace(/\{(\w+)\}/g, (all, key) => Object.hasOwn(values, key) ? values[key] : all);

  const lookup = text => {
    if (lang === 'levy' && window.LEVY_TEXT && Object.hasOwn(LEVY_TEXT, text)) return LEVY_TEXT[text];
    return Object.hasOwn(LANG_EN, text) ? LANG_EN[text] : null;
  };

  function t(text, values){
    const found = english ? lookup(text) : null;
    return fill(found === null ? text : found, values);
  }

  /* Meldungen des Servers sind deutsch. Feste Saetze stehen im Woerterbuch,
     Saetze mit Zahlen oder Namen in LANG_EN_PATTERNS: [Muster, Ersatz]; im
     Ersatz ist $1 woertlich und ~1 selbst noch zu uebersetzen. */
  const patterns = english ? LANG_EN_PATTERNS.map(([source, into]) => [new RegExp(source), into]) : [];

  function translated(message){
    const found = lookup(message);
    if (found !== null) return found;
    for (const [pattern, into] of patterns){
      const match = pattern.exec(message);
      if (match) return into.replace(/([$~])(\d)/g, (all, kind, n) =>
        kind === '$' ? match[+n] : translated(match[+n]) ?? match[+n]);
    }
    // "<Figur oder Feld>: <Meldung>" - der Vorspann kann ein Nutzername sein.
    const colon = message.indexOf(': ');
    if (colon > 0){
      const head = message.slice(0, colon), rest = translated(message.slice(colon + 2));
      if (rest !== null) return (translated(head) ?? head) + ': ' + rest;
    }
    return null;
  }

  const server = message => !english || typeof message !== 'string' ? message : translated(message) ?? message;

  /* Das eingebaute Standardschach. */
  const BUILTIN_GAME = 'Standardschach';
  const gameName = name => name === BUILTIN_GAME ? t(name) : name;
  /* Voreingestellte Figurennamen (pieces.js: PIECE_NAMES) erscheinen in jedem
     Spiel in der gewaehlten Sprache - egal, in welcher es angelegt wurde. Eine
     angehaengte Nummer ("Turm 2") bleibt, selbst gewaehlte Namen auch. */
  let names = null;   // pieces.js laedt erst nach dieser Datei
  function nameTable(){
    if (!names){
      names = new Map();
      for (const german of window.PIECE_NAMES || []){
        const other = window.LANG_EN && LANG_EN[german];
        if (other) names.set(english ? german : other, english ? other : german);
      }
    }
    return names;
  }
  function pieceName(name){
    const [, base, number = ''] = /^(.*?)( \d+)?$/.exec(String(name));
    const found = nameTable().get(base);
    return found ? found + number : name;
  }
  // Ein Spiel fuer die Anzeige.
  function definition(def){
    if (!def || !def.pieces) return def;
    return { ...def, pieces: def.pieces.map(p => ({ ...p, name: pieceName(p.name) })) };
  }
  // Ein Eintrag der Zugliste, wie ihn der Server schreibt (matches.py).
  function moveText(text){
    if (typeof text !== 'string') return text;
    let out = !english ? text
      : text.replace(' (eigene Figur)', ' ' + t('(eigene Figur)')).replace(' (Rochade)', ' ' + t('(Rochade)'));
    const known = [...nameTable().keys()];
    if (known.length)   // nur ganze Woerter
      out = out.replace(new RegExp('(?<![\\p{L}])(' + known.join('|') + ')(?![\\p{L}])', 'gu'), n => nameTable().get(n));
    return out;
  }

  const number = (value, digits = 2) => {
    const text = value.toFixed(digits);
    return english ? text : text.replace('.', ',');
  };

  /* Uebersetzt, was fest im HTML steht (vor den Skripten der Seite). */
  const ATTRIBUTES = ['title', 'placeholder', 'aria-label', 'alt'];
  function translatePage(root){
    if (!english) return;
    const tidy = text => text.replace(/\s+/g, ' ').trim();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: node => /^(SCRIPT|STYLE)$/.test(node.parentNode.nodeName)
        ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT
    });
    const texts = [];
    while (walker.nextNode()) texts.push(walker.currentNode);
    for (const node of texts){
      const key = tidy(node.data);
      const found = key ? lookup(key) : null;
      if (found !== null)
        node.data = (/^\s/.test(node.data) ? ' ' : '') + found + (/\s$/.test(node.data) ? ' ' : '');
    }
    for (const element of root.querySelectorAll('*')){
      for (const attribute of ATTRIBUTES){
        const value = element.getAttribute(attribute);
        const found = value ? lookup(tidy(value)) : null;
        if (found !== null) element.setAttribute(attribute, found);
      }
    }
    const title = lookup(tidy(document.title));
    if (title !== null) document.title = title;
  }

  function choose(next){
    remember(next);
    const url = new URL(location.href);
    url.searchParams.delete('lang');   // sonst gaelte weiter die alte Sprache
    if (url.href === location.href) location.reload();
    else location.replace(url.href);
  }

  document.documentElement.lang = english ? 'en' : 'de';
  return { LANGUAGES, lang, english, t, server, translatePage, choose, gameName, pieceName, definition, moveText, number };
})();
window.t = I18N.t;
