'use strict';

const numero = new Intl.NumberFormat('it-IT');
const decimale = new Intl.NumberFormat('it-IT', {maximumFractionDigits: 2});
const percento = new Intl.NumberFormat('it-IT', {style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1});
const scelti = [];
let apertoLog = null;
let ultimaAnalitica = null;
let ultimoStato = null;
let statoInCorso = false;
let versioneAnalitica = 0;
const ICONE = {coda: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h8M8 12h5M8 16h3"/></svg>'};

const ESITI = {
  observed_reply_threads_exhausted: 'risposte esaurite',
  observed_controls_exhausted: 'controlli esauriti',
  observed_top_level_exhausted: 'primo livello esaurito',
  observed_stream_exhausted: 'flusso esaurito',
  observed_zero_comments: 'nessun commento',
  observed_count_reached: 'conteggio raggiunto',
  target_reached: 'obiettivo raggiunto',
  time_budget: 'tetto di tempo',
  request_budget: 'tetto di richieste',
  no_new_comments: 'niente di nuovo',
  reply_seed_unavailable: 'risposte mai offerte',
  collection_error: 'errore di raccolta',
  replay_error: 'errore nella richiesta',
  reply_replay_error: 'errore sulle risposte',
  repeated_cursor: 'cursore ripetuto',
  redirect_requires_review: 'redirezione da guardare',
  interrupted: 'interrotto',
  date_boundary_observed: 'periodo coperto',
  feed_stalled_partial: 'feed fermo, parziale',
  round_limit_partial: 'giri esauriti, parziale',
  public_status_unverified: 'profilo non verificato pubblico',
  private_profile: 'profilo privato',
  challenge_or_login: 'challenge o login',
  all_inventoried_posts_visited: 'tutti i post visitati',
  response_queue_limit: 'troppe risposte in coda',
  running: 'in corso', stopped: 'fermata', error: 'errore',
  'mai avviata': 'mai avviata'
};
const STATI = {
  stopping: ['arresto in corso', ''], partial: ['parziale', 'parziale'],
  queued: ['in coda', ''], running: ['in corso', 'corso'], done: ['concluso', 'fatto'],
  failed: ['fallito', 'rotto'], cancelled: ['annullato', ''], interrupted: ['interrotto dal riavvio', '']
};

const $ = (id) => document.getElementById(id);
const esc = (v) => String(v === null || v === undefined ? '' : v)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const esito = (r) => r ? (ESITI[r] || r.replace(/_/g, ' ')) : 'in corso';
const quota = (x) => (x === null || x === undefined) ? 'n.d.' : percento.format(x);
const cifra = (x) => (x === null || x === undefined) ? 'n.d.' : numero.format(x);

function durata(secondi) {
  if (secondi === null || secondi === undefined) return 'n.d.';
  const s = Math.round(secondi);
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
}

function istante(iso) {
  if (!iso) return 'n.d.';
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString('it-IT', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'});
}

async function chiedi(percorso, opzioni) {
  const risposta = await fetch(percorso, {...opzioni, signal: AbortSignal.timeout(12000)});
  const corpo = await risposta.json().catch(() => ({error: 'risposta non leggibile'}));
  if (!risposta.ok) throw new Error(corpo.error || `errore ${risposta.status}`);
  return corpo;
}

/* --- profili scelti --- */

function disegnaScelti() {
  $('scelti').innerHTML = scelti.map((p, i) =>
    `<span>@${esc(p)} <button type="button" data-togli="${i}" aria-label="Rimuovi ${esc(p)}">&times;</button></span>`).join('');
  $('scelti').querySelectorAll('[data-togli]').forEach((b) => {
    b.onclick = () => { scelti.splice(Number(b.dataset.togli), 1); disegnaScelti(); };
  });
}

function aggiungi(valore) {
  const handle = String(valore || '').trim().replace(/^@/, '').toLowerCase();
  if (!/^[a-z0-9_.]{1,30}$/.test(handle)) return false;
  if (!scelti.includes(handle)) scelti.push(handle);
  disegnaScelti();
  return true;
}

/* --- avvio --- */

async function avvia() {
  const dati = await chiedi('/api/bootstrap');
  $('dal').value = dati.defaults.since;
  $('al').value = dati.defaults.until;
  $('pace').value = dati.defaults.pace;
  $('tetto').value = dati.defaults.seconds;
  $('noti').innerHTML = dati.profiles.map((p) => `<option value="${esc(p.username)}">`).join('');
  $('suggeriti').innerHTML = dati.profiles.slice(0, 12).map((p) =>
    `<button data-handle="${esc(p.username)}">@${esc(p.username)}${p.posts ? ' · ' + p.posts + ' post' : ''}</button>`).join('');
  $('suggeriti').querySelectorAll('[data-handle]').forEach((b) => {
    b.onclick = () => aggiungi(b.dataset.handle);
  });
  $('filtro').innerHTML = '<option value="">Tutti i profili</option>' +
    dati.profiles.map((p) => `<option value="${esc(p.username)}">@${esc(p.username)}</option>`).join('');
  $('nota-sessione').textContent = dati.session_ready
    ? 'Il profilo del browser esiste. Se la raccolta si ferma su challenge o login, riapri la sessione da qui.'
    : 'Nessun profilo del browser ancora salvato. Accedi una volta prima della prima raccolta.';
  $('stato').innerHTML = [
    `<span class="chip ${dati.database_exists ? 'ok' : 'ko'}">${dati.database_exists ? 'Archivio disponibile' : 'Archivio vuoto'}</span>`,
    `<span class="chip ${dati.session_ready ? '' : 'ko'}">${dati.session_ready ? 'Profilo salvato' : 'Accesso da fare'}</span>`,
    `<span class="chip" id="chip-browser"></span>`
  ].join('');
}

/* --- lavori --- */

function cifreSessione(s) {
  if (!s || !s.posts) return '';
  const voci = [
    `<b>${cifra(s.posts)}</b> post visitati`,
    `<b>${cifra(s.complete)}</b> chiusi dalla fonte`,
    `<b>${cifra(s.new_comments)}</b> commenti nuovi`,
    `<b>${s.comments_per_minute === null ? 'n.d.' : decimale.format(s.comments_per_minute)}</b> al minuto`,
    `${durata(s.seconds)} di raccolta`
  ];
  if (s.blocked || s.challenges) {
    voci.push(`<b style="color:var(--rosso)">${cifra(s.blocked + s.challenges)}</b> risposte bloccate`);
  }
  return `<div class="cifre">${voci.join(' · ')}</div>`;
}

function schedaEsterna(c, stato) {
  // Il file dice a che punto era l'ultimo post chiuso, non che il processo sia vivo. Niente
  // soglie inventate sul silenzio: un post con due tentativi dura mezz'ora legittimamente.
  // Restano due cose osservate, l'ora dell'ultimo post chiuso e lo stato del browser.
  const vivo = stato.browser_busy;
  return `<div class="lavoro lavoro-running">
    <div class="testa">
      <b>@${esc(c.username)}</b>
      <span class="badge ${vivo ? 'corso' : ''}">${vivo ? 'in corso' : 'stato fermo su in corso'}</span>
      <span class="badge">fuori dalla console</span>
    </div>
    <div class="dettagli">${esc(c.since)} → ${esc(c.until)} · avviata da riga di comando · niente log ne' interruzione da qui</div>
    <div class="cifre"><b>${cifra(c.visited)}</b> post visitati · <b>${cifra(c.complete)}</b> chiusi dalla fonte · <b>${cifra(c.comments)}</b> commenti · ultimo aggiornamento ${istante(c.updated)}</div>
  </div>`;
}

function disegnaLavori(stato) {
  const logPrecedente = apertoLog ? $('log-' + apertoLog) : null;
  const chip = $('chip-browser');
  if (chip) {
    chip.textContent = stato.browser_busy ? 'Browser occupato' : 'Browser libero';
    chip.className = 'chip ' + (stato.browser_busy ? '' : 'ok');
  }
  ultimoStato = stato;
  const esterne = stato.unattended || [];
  const counts = {running: esterne.length, queued: 0, attention: 0, done: 0};
  stato.jobs.forEach(j => {
    if (['running', 'stopping'].includes(j.status)) counts.running++;
    else if (j.status === 'queued') counts.queued++;
    else if (['partial', 'failed', 'interrupted'].includes(j.status)) counts.attention++;
    else if (j.status === 'done') counts.done++;
  });
  $('riepilogo').innerHTML = [['In corso', counts.running], ['In coda', counts.queued], ['Da controllare', counts.attention], ['Conclusi recenti', counts.done]]
    .map(([label, n]) => `<div><strong>${n}</strong><span>${label}</span></div>`).join('');
  $('ultimo-aggiornamento').textContent = 'Aggiornato alle ' + new Date(stato.now).toLocaleTimeString('it-IT');
  const filtro = $('filtro-lavori').value;
  const rank = j => j.status === 'running' || j.status === 'stopping' ? 0 : j.status === 'queued' ? 1 : 2;
  const lavori = stato.jobs.filter(j => filtro === 'all' ||
    (filtro === 'active' && rank(j) < 2) || (filtro === 'attention' && ['partial','failed','interrupted'].includes(j.status)) ||
    (filtro === 'done' && j.status === 'done')).sort((a,b) => rank(a)-rank(b) ||
    (rank(a) === 1 ? a.created_at.localeCompare(b.created_at) : b.created_at.localeCompare(a.created_at)));
  const esterneVisibili = ['all', 'active'].includes(filtro) ? esterne : [];
  const testeEsterne = esterneVisibili.map(c => schedaEsterna(c, stato)).join('');
  if (!lavori.length) {
    if (testeEsterne) return void ($('lavori').innerHTML = testeEsterne);
    $('lavori').innerHTML = `<div class="vuoto empty-activity"><div class="empty-icon" aria-hidden="true">${ICONE.coda}</div><h3>${stato.jobs.length ? 'Nessun lavoro con questo filtro' : 'Pronto per la prossima raccolta'}</h3><p>${stato.jobs.length ? 'Scegli un altro filtro per vedere le altre attività.' : 'Scegli un profilo e un periodo.<br>Qui vedrai lo stato e i risultati di ogni lavoro.'}</p><span class="empty-caption">${stato.jobs.length ? 'Le altre attività restano salvate.' : 'I lavori vengono eseguiti uno alla volta.'}</span></div>`;
    return;
  }
  $('lavori').innerHTML = testeEsterne + lavori.map((j) => {
    const [testo, classe] = STATI[j.status] || [j.status, ''];
    const periodo = j.since ? `${j.since} → ${j.until}` : 'accesso manuale';
    const tipo = j.kind === 'login' ? 'accesso' : j.kind === 'inventory' ? 'solo censimento' : 'raccolta';
    const quanti = j.max_posts ? `${j.max_posts} post al massimo` : 'tutti i post del periodo';
    let silenzio = '';
    if (j.status === 'running' && j.silent_seconds >= 90) {
      silenzio = `<span class="silenzio ${j.silent_seconds > 600 ? 'grave' : ''}">nessun aggiornamento da ${durata(j.silent_seconds)}</span>`;
    }
    const durataLavoro = j.started_at
      ? durata((new Date(j.finished_at || stato.now) - new Date(j.started_at)) / 1000) : null;
    return `<div class="lavoro lavoro-${esc(j.status)}">
      <div class="testa">
        <b>${j.username ? '@' + esc(j.username) : 'sessione browser'}</b>
        <span class="badge ${classe}">${esc(testo)}</span>
        <span class="badge">${tipo}</span>
        ${silenzio}
        <span style="margin-left:auto;display:flex;gap:6px">
          <button class="minore" data-log="${j.id}">${apertoLog === j.id ? 'Chiudi log' : 'Apri log'}</button>
          ${['queued', 'running'].includes(j.status) ? `<button class="minore stop" data-ferma="${j.id}">${j.status === 'queued' ? 'Togli dalla coda' : 'Interrompi'}</button>` : ''}
        </span>
      </div>
      <div class="dettagli">${esc(periodo)} · ${esc(quanti)} · pausa ${j.pace}s · limite ${durata(j.seconds)}${
        durataLavoro ? ' · durata ' + durataLavoro : ''} · ${j.lines || 0} righe di log</div>
      ${cifreSessione((stato.stats || {})[j.id])}
      ${j.last_line ? `<div class="ultima">${esc(j.last_line)}</div>` : ''}
      ${apertoLog === j.id ? `<pre class="log" id="log-${j.id}">caricamento...</pre>` : ''}
    </div>`;
  }).join('');
  $('lavori').querySelectorAll('[data-log]').forEach((b) => {
    b.onclick = () => { apertoLog = apertoLog === b.dataset.log ? null : b.dataset.log; aggiorna(); };
  });
  $('lavori').querySelectorAll('[data-ferma]').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      await chiedi('/api/cancel', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({id: b.dataset.ferma})}).catch(e => notifica(e.message, true));
      aggiorna();
    };
  });
  if (logPrecedente && $('log-' + apertoLog)) $('log-' + apertoLog).replaceWith(logPrecedente);
  if (apertoLog) caricaLog(apertoLog).catch(e => notifica(e.message, true));
}

async function caricaLog(id) {
  const box = $('log-' + id);
  if (!box) return;
  const dati = await chiedi('/api/log?id=' + encodeURIComponent(id));
  const attaccato = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  box.textContent = dati.lines.length ? dati.lines.join('\n') : 'nessuna riga';
  if (attaccato) box.scrollTop = box.scrollHeight;
}

async function aggiorna() {
  if (statoInCorso) return;
  statoInCorso = true;
  try {
    const stato = await chiedi('/api/state');
    $('connessione').textContent = '';
    const focused = document.activeElement;
    const focusLog = focused?.dataset.log, focusStop = focused?.dataset.ferma;
    const logBox = apertoLog ? $('log-' + apertoLog) : null;
    const scroll = logBox?.scrollTop;
    disegnaLavori(stato);
    if (focusLog) document.querySelector(`[data-log="${focusLog}"]`)?.focus({preventScroll:true});
    if (focusStop) document.querySelector(`[data-ferma="${focusStop}"]`)?.focus({preventScroll:true});
    if (scroll !== undefined && $('log-' + apertoLog)) $('log-' + apertoLog).scrollTop = scroll;
  } catch (e) {
    $('connessione').innerHTML = `<div class="errore">Connessione interrotta. I dati visibili potrebbero non essere aggiornati. ${esc(e.message)}</div>`;
  } finally { statoInCorso = false; }
}

/* --- analitica --- */

function tabella(intestazioni, righe) {
  if (!righe.length) return '<div class="vuoto">Ancora nessun dato.</div>';
  return `<table><thead><tr>${intestazioni.map((h) =>
    `<th class="${h.num ? 'num' : ''}">${esc(h.testo)}</th>`).join('')}</tr></thead><tbody>${
    righe.map((r) => `<tr>${r.map((c, i) =>
      `<td class="${intestazioni[i].num ? 'num' : ''}">${c}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

function barra(valore) {
  if (valore === null || valore === undefined) return '<span style="color:#6b6862">n.d.</span>';
  const pieno = valore >= 0.999;
  return `${quota(valore)}<div class="barra"><i class="${pieno ? 'piena' : ''}" style="width:${
    Math.min(100, valore * 100).toFixed(1)}%"></i></div>`;
}

function preparaRisultati(a) {
  // Normalizza anche le risposte delle console precedenti ancora in esecuzione.
  const posts = a.posts.map(p => {
    const reachable = p.declared === 0 && (p.facebook === null || p.facebook === 0) ? 0 :
      p.declared != null && p.facebook != null && p.facebook >= 0 && p.facebook <= p.declared ? p.declared - p.facebook : null;
    return {...p, reachable, coverage: reachable > 0 ? p.collected / reachable : null};
  });
  function aggregate(rows) {
    const known = rows.filter(p => p.reachable > 0);
    const denominator = known.reduce((s,p) => s+p.reachable,0);
    return {posts:rows.length, collected:rows.reduce((s,p) => s+p.collected,0),
      declared:rows.reduce((s,p) => s+(p.declared || 0),0), replies:rows.reduce((s,p) => s+p.replies,0),
      reachable:denominator || null, coverage_posts:known.length,
      unknown_coverage_posts:rows.filter(p => p.reachable === null).length,
      coverage:denominator ? known.reduce((s,p) => s+p.collected,0)/denominator : null};
  }
  const grouped = new Map();
  posts.forEach(p => { const key = p.owner || 'sconosciuto'; if (!grouped.has(key)) grouped.set(key,[]); grouped.get(key).push(p); });
  const per_profile = [...grouped].map(([username,rows]) => ({username,...aggregate(rows)}));
  return {...a, posts, totals:{...a.totals,...aggregate(posts)}, per_profile:per_profile.sort((a,b) => b.collected-a.collected)};
}

function disegnaAnalitica(a) {
  a = preparaRisultati(a);
  ultimaAnalitica = a;
  const t = a.totals || {};
  $('tessere').innerHTML = [
    ['Post osservati', cifra(t.posts), `${cifra(t.unknown_coverage_posts)} con copertura non nota`],
    ['Commenti nel database', cifra(t.collected), 'commenti e risposte distinti'],
    ['Rapporto raccolti / Instagram', quota(t.coverage), `calcolato su ${cifra(t.coverage_posts)} post con contatori noti`],
    ['Autori distinti', cifra(t.authors), ''],
    ['Sessioni di raccolta', cifra(t.runs), 'una per post visitato'],
    ['Commenti al minuto', cifra(t.median_comments_per_minute), 'mediana fra le sessioni']
  ].map(([e, v, s]) => `<div class="tessera"><div class="etichetta">${e}</div>
      <div class="valore">${v}</div><div class="sotto">${s}</div></div>`).join('');

  $('sessioni').innerHTML = tabella([
    {testo: 'Avvio'}, {testo: 'Post'}, {testo: 'Profilo'}, {testo: 'Durata', num: true},
    {testo: 'Nuovi', num: true}, {testo: 'Totale', num: true}, {testo: 'Commenti/min', num: true},
    {testo: 'Richieste/min', num: true}, {testo: 'Esito'}
  ], a.runs.map((r) => [
    istante(r.started_at),
    `<code>${esc(r.shortcode || '')}</code>`,
    r.owner ? '@' + esc(r.owner) : '',
    durata(r.elapsed_seconds),
    cifra(r.new_comments),
    cifra(r.total_comments),
    r.comments_per_minute === null || r.comments_per_minute === undefined ? 'n.d.' : decimale.format(r.comments_per_minute),
    r.requests_per_minute === null || r.requests_per_minute === undefined ? 'n.d.' : decimale.format(r.requests_per_minute),
    `<span style="color:${r.complete ? 'var(--verde)' : r.blocked ? 'var(--rosso)' : 'var(--tenue)'}">${
      esc(esito(r.stop_reason))}</span>${r.blocked ? ` <b style="color:var(--rosso)">${r.blocked} bloccate</b>` : ''}`
  ]));

  $('tabella-post').innerHTML = tabella([
    {testo: 'Post'}, {testo: 'Pubblicato'}, {testo: 'Dichiarati', num: true}, {testo: 'Facebook', num: true},
    {testo: 'Instagram stimati', num: true}, {testo: 'Raccolti', num: true}, {testo: 'Risposte', num: true},
    {testo: 'Rapporto', num: true}
  ], a.posts.map((p) => [
    `<a href="https://www.instagram.com/p/${esc(p.shortcode)}/" target="_blank" rel="noopener"><code>${esc(p.shortcode)}</code></a>`,
    (p.taken_at || '').slice(0, 10),
    cifra(p.declared), cifra(p.facebook), cifra(p.reachable), cifra(p.collected), cifra(p.replies),
    barra(p.coverage)
  ]));

  $('tabella-campagne').innerHTML = tabella([
    {testo: 'Profilo'}, {testo: 'Periodo'}, {testo: 'Post nel periodo', num: true}, {testo: 'Visitati', num: true},
    {testo: 'Percorsi conclusi', num: true}, {testo: 'Censimento'}, {testo: 'Raccolta'}
  ], a.campaigns.map((c) => [
    '@' + esc(c.username || ''),
    `${esc(c.since)} → ${esc(c.until)}`,
    cifra(c.posts_in_range), cifra(c.visited), cifra(c.complete),
    esc(esito(c.inventory_status)),
    esc(esito(c.collection_status || 'mai avviata')) + (c.stop_reason ? ` (${esc(esito(c.stop_reason))})` : '')
  ]));

  $('tabella-profili').innerHTML = tabella([
    {testo: 'Profilo'}, {testo: 'Post', num: true}, {testo: 'Dichiarati', num: true},
    {testo: 'Instagram stimati', num: true}, {testo: 'Raccolti', num: true}, {testo: 'Risposte', num: true},
    {testo: 'Rapporto', num: true}
  ], a.per_profile.map((p) => [
    '@' + esc(p.username), cifra(p.posts), cifra(p.declared), cifra(p.reachable),
    cifra(p.collected), cifra(p.replies), barra(p.coverage)
  ]));

  $('quando').textContent = 'numeri letti alle ' + new Date().toLocaleTimeString('it-IT');
}

async function caricaAnalitica() {
  const filtro = $('filtro').value;
  const versione = ++versioneAnalitica;
  $('ricarica').disabled = true;
  try {
    const dati = await chiedi('/api/analytics' + (filtro ? '?username=' + encodeURIComponent(filtro) : ''));
    if (versione !== versioneAnalitica) return;
    disegnaAnalitica(dati);
  } catch (e) {
    if (versione === versioneAnalitica) notifica(e.message, true);
  } finally { if (versione === versioneAnalitica) $('ricarica').disabled = false; }
}

/* --- eventi --- */

function mostraPagina(pagina) {
  document.querySelectorAll('nav button').forEach(b => {
    b.classList.toggle('attiva', b.dataset.pagina === pagina);
    b.setAttribute('aria-current', b.dataset.pagina === pagina ? 'page' : 'false');
  });
  document.querySelectorAll('section.pagina').forEach(s => s.classList.toggle('attiva', s.id === 'pagina-' + pagina));
  $('pagina-titolo').textContent = pagina === 'raccolta' ? 'Raccolte' : 'Risultati';
  if (pagina === 'analitica') caricaAnalitica();
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => mostraPagina(b.dataset.pagina));
$('vai-risultati').onclick = () => mostraPagina('analitica');
$('aggiungi-profilo').onclick = () => {
  if (aggiungi($('profilo').value)) { $('profilo').value = ''; $('errore-form').textContent = ''; }
  else { $('errore-form').textContent = 'Inserisci un nome di profilo valido.'; }
  $('profilo').focus();
};
document.querySelectorAll('[data-giorni]').forEach(b => b.onclick = () => {
  const end = new Date(); end.setUTCHours(0,0,0,0); end.setUTCDate(end.getUTCDate()+1);
  const start = new Date(end); start.setUTCDate(start.getUTCDate()-Number(b.dataset.giorni));
  $('dal').value = start.toISOString().slice(0,10); $('al').value = end.toISOString().slice(0,10);
});

async function caricaArchivio() {
  try {
    const a = await chiedi('/api/analytics');
    const t = a.totals || {};
    $('archivio-sintesi').innerHTML = [['Commenti',t.collected],['Post',t.posts],['Profili',(a.per_profile || []).length]]
      .map(([label,n]) => `<div><strong>${cifra(n ?? 0)}</strong><span>${label}</span></div>`).join('');
    $('archivio-profili').innerHTML = (a.per_profile || []).slice(0,4).map(p =>
      `<button class="archive-profile" data-archivio="${esc(p.username)}"><span class="avatar">${esc(p.username.slice(0,2).toUpperCase())}</span><span><strong>@${esc(p.username)}</strong><small>${cifra(p.posts)} post · ${cifra(p.collected)} commenti</small></span><span class="profile-arrow" aria-hidden="true">↗</span></button>`).join('');
    $('archivio-profili').querySelectorAll('[data-archivio]').forEach(b => b.onclick = () => {
      $('filtro').value = b.dataset.archivio; mostraPagina('analitica');
    });
  } catch(e) { $('archivio-sintesi').textContent = 'Archivio temporaneamente non disponibile.'; }
}

$('profilo').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' || e.key === ',') {
    e.preventDefault();
    if (aggiungi($('profilo').value)) $('profilo').value = '';
  }
});
$('profilo').addEventListener('change', () => {
  if (aggiungi($('profilo').value)) $('profilo').value = '';
});

$('accoda').onclick = async () => {
  if ($('profilo').value.trim()) {
    if (!aggiungi($('profilo').value)) { $('errore-form').textContent = 'Controlla il nome del profilo: usa lettere, numeri, punti o trattini bassi.'; $('profilo').focus(); return; }
    $('profilo').value = '';
  }
  for (const id of ['dal','al','post','pace','tetto']) { if (!$(id).reportValidity()) return; }
  $('errore-form').innerHTML = '';
  const corpo = {
    usernames: scelti, since: $('dal').value, until: $('al').value,
    max_posts: $('post').value ? Number($('post').value) : null,
    pace: Number($('pace').value), seconds: Number($('tetto').value),
    kind: $('modo').value, reuse_inventory: $('riusa').checked
  };
  $('accoda').disabled = true;
  try {
    const risposta = await chiedi('/api/jobs', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(corpo)});
    notifica(`${risposta.created.length} ${risposta.created.length === 1 ? 'lavoro aggiunto' : 'lavori aggiunti'} alla coda.`);
    scelti.length = 0;
    disegnaScelti();
    aggiorna();
  } catch (e) {
    $('errore-form').innerHTML = `<div class="errore">${esc(e.message)}</div>`;
  } finally {
    $('accoda').disabled = false;
  }
};

$('login').onclick = async () => {
  $('login').disabled = true;
  try {
    await chiedi('/api/login', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    notifica('Accesso aggiunto alla coda. Inserisci le credenziali nella finestra Instagram quando si apre.');
    await aggiorna();
  } catch(e) { notifica(e.message, true); }
  finally { $('login').disabled = false; }
};

function notifica(message, error = false) {
  $('notifica').className = error ? 'errore' : 'successo';
  $('notifica').textContent = message;
}
$('filtro-lavori').onchange = () => { if (ultimoStato) disegnaLavori(ultimoStato); };

$('ricarica').onclick = caricaAnalitica;
$('filtro').onchange = caricaAnalitica;

avvia().then(() => { aggiorna(); caricaArchivio(); }).catch(e => notifica('Avvio della console non riuscito: ' + e.message, true));
setInterval(() => { if (!document.hidden) aggiorna(); }, 3000);
setInterval(() => {
  if (!document.hidden && $('pagina-raccolta').classList.contains('attiva')) caricaArchivio();
  if (!document.hidden && !$('ricarica').disabled && $('pagina-analitica').classList.contains('attiva')) caricaAnalitica();
}, 20000);
