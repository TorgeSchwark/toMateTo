'use strict';
/* Gemeinsames fuer Engine-Duelle und Analyse: Bewertungen und Ergebnisse. */
window.EngineView = (() => {
  // Aus Sicht von Weiss: {cp: 35} -> "+0,35", {mate: -3} -> "−M3"
  function score(value){
    if (!value) return '';
    if (value.mate !== undefined) return (value.mate < 0 ? '−' : '+') + 'M' + Math.abs(value.mate);
    const sign = value.cp > 0 ? '+' : value.cp < 0 ? '−' : '±';
    return sign + I18N.number(Math.abs(value.cp) / 100);
  }

  // "Weiß gewinnt (Schachmatt)", "Remis (Patt)"
  function result(winner, reason){
    const outcome = winner === 'w' ? t('Weiß gewinnt') : winner === 'b' ? t('Schwarz gewinnt') : t('Remis');
    return reason ? outcome + ' (' + Site.reason(reason) + ')' : outcome;
  }

  return { score, result };
})();
