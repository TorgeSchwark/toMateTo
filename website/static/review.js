'use strict';
/* Zurueckblaettern in einer Partie: eine reine Ansicht. Die Partie laeuft
   unveraendert weiter, gezogen wird nur in der aktuellen Stellung.

   GameReview({ bar, load, show, live })
     bar       Element, in dem die Knoepfe erscheinen
     load(n)   holt die Stellung nach n Halbzuegen vom Server
     show(d)   zeigt eine geladene fruehere Stellung
     live()    zeigt wieder die aktuelle Stellung */
window.GameReview = ({ bar, load, show, live }) => {
  let total = 0, ply = null, shown = null, request = 0;
  bar.classList.add('review');
  bar.hidden = true;

  function button(sign, label, target){
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn small';
    b.textContent = sign;
    b.title = label;
    b.setAttribute('aria-label', label);
    b.addEventListener('click', () => go(target()));
    bar.appendChild(b);
    return b;
  }
  const position = () => ply === null ? total : ply;
  const start = button('⏮', t('Zum Anfang der Partie'), () => 0);
  const back = button('◀', t('Einen Halbzug zurück ansehen'), () => position() - 1);
  const label = document.createElement('span');
  label.setAttribute('aria-live', 'polite');
  bar.appendChild(label);
  const forward = button('▶', t('Einen Halbzug vor'), () => position() + 1);
  const end = button('⏭', t('Zur aktuellen Stellung'), () => total);

  function render(){
    bar.hidden = total === 0;
    start.disabled = back.disabled = position() === 0;
    forward.disabled = end.disabled = ply === null;
    bar.classList.toggle('past', ply !== null);
    label.textContent = ply === null ? t('Aktuelle Stellung')
      : t('Rückblick: nach {ply} von {total} Halbzügen', { ply, total });
  }

  function leave(){
    request++;
    ply = shown = null;
    live();
    render();
  }

  async function go(target){
    target = Math.max(0, Math.min(total, target));
    if (target >= total){
      if (ply !== null) leave();
      return;
    }
    const mine = ++request;
    try{
      const data = await load(target);
      if (mine !== request) return;
      ply = target;
      shown = data;
      show(data);
    }catch(e){
      if (mine === request) label.textContent = e.message;
      return;
    }
    render();
  }

  document.addEventListener('keydown', event => {
    if (bar.hidden || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target.closest && event.target.closest('input, select, textarea')) return;
    if (event.key === 'ArrowLeft') go(position() - 1);
    else if (event.key === 'ArrowRight') go(position() + 1);
    else return;
    event.preventDefault();
  });

  return {
    // Nach jedem neuen Stand der Partie aufrufen
    update(plies){
      total = plies;
      if (ply !== null && ply >= total) leave();
      else render();
    },
    viewing: () => ply !== null,
    // Die Seite hat die aktuelle Stellung neu gezeichnet: Rueckblick wieder zeigen
    repaint(){ if (ply !== null) show(shown); },
    go
  };
};

// Eine Zugliste, in der jeder Zug anklickbar ist: Klick zeigt die Stellung danach
window.clickableMoves = (box, entries, review) => {
  box.textContent = '';
  for (let i = 0; i < entries.length; i += 2){
    const line = document.createElement('div');
    line.append((i / 2 + 1) + '. ');
    for (const k of [i, i + 1]){
      if (entries[k] === undefined) continue;
      const move = document.createElement('button');
      move.type = 'button';
      move.className = 'move-link';
      move.textContent = entries[k];
      move.title = t('Stellung nach diesem Zug ansehen');
      move.addEventListener('click', () => review.go(k + 1));
      line.append(move, ' ');
    }
    box.appendChild(line);
  }
  box.scrollTop = box.scrollHeight;
};
