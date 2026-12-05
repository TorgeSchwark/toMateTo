'use strict';
/* Warteliste fuer die Plaetze gegen die Engine.

   const wait = Waitlist({ box, request, onReady })
     box       Element, in dem die Anzeige erscheint
     request() was gespielt werden soll: { kind:'chess'|'variant', variant_id, color, level }
     onReady() ein Platz steht bereit - die Seite startet jetzt die Partie
   wait.join()   in die Liste eintragen (wenn create "voll" meldete)
   wait.leave()  austragen
   wait.waiting  true, solange man in der Liste steht

   Die Seite fragt alle paar Sekunden nach; wer die Seite schliesst, faellt
   nach kurzer Zeit von selbst heraus (der Server wartet nicht auf Weggebliebene). */
window.Waitlist = ({ box, request, onReady }) => {
  let timer = null, waiting = false, ready = false;
  box.hidden = true;

  function paint(data, note){
    box.textContent = '';
    box.hidden = !waiting && !note;
    if (note){
      box.append(Site.node('p', note));
      return;
    }
    if (!data) return;
    if (data.ready){
      box.append(Site.node('strong', t('Du bist dran! Die Partie startet …')));
      return;
    }
    box.append(Site.node('strong', t('Warteliste')),
      Site.node('p', t('Alle Plätze gegen die Engine sind belegt. Du stehst auf Platz {position} von {total}.',
        { position:data.position, total:data.total })),
      Site.node('p', t('Lass diese Seite offen – sobald du dran bist, geht es von selbst los.'), 'hint'));
    const leave = Site.node('button', t('Warteliste verlassen'), 'btn small');
    leave.type = 'button';
    leave.addEventListener('click', () => api.leave());
    const people = Site.node('a', t('Solange gegen einen Mitspieler spielen →'), 'btn small primary');
    people.href = '/lobby';
    people.target = '_blank';   // dieser Tab bleibt offen und behaelt den Platz
    box.append(people, leave);
  }

  function stop(){
    clearInterval(timer);
    timer = null;
    waiting = false;
  }

  async function poll(){
    if (!waiting || ready) return;
    let data;
    try{ data = await Site.request('/api/waitlist'); }
    catch(e){ return; }    // kurz weg: der naechste Versuch kommt
    if (!waiting) return;
    if (!data.waiting){
      stop();
      paint(null, t('Du stehst nicht mehr auf der Warteliste (zu lange weggewesen).'));
      return;
    }
    paint(data);
    if (data.ready){
      ready = true;
      const go = async () => {
        stop();
        ready = false;
        box.hidden = true;
        await onReady();
      };
      // Im Hintergrund-Tab wartet der Platz, bis man zurueckkommt (bis zu 90 s)
      if (document.hidden) document.addEventListener('visibilitychange', function again(){
        if (!document.hidden){ document.removeEventListener('visibilitychange', again); go(); }
      });
      else go();
    }
  }

  const api = {
    get waiting(){ return waiting; },
    async join(){
      try{
        const data = await Site.request('/api/waitlist', request());
        waiting = true;
        ready = false;
        paint(data);
        clearInterval(timer);
        timer = setInterval(poll, 4000);
        if (data.ready) poll();
      }catch(e){
        paint(null, e.message);
      }
    },
    async leave(){
      stop();
      try{ await Site.request('/api/waitlist/leave', {}); }catch(e){ /* nur Komfort */ }
      box.hidden = true;
      box.textContent = '';
    }
  };
  return api;
};
