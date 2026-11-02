# Consegna e verifica — 16 settembre 2026

Progetto creato in `C:\dev\Progetti\instagram-comments`, senza sovrascrivere altri progetti.

## Pronto

- Ambiente `.venv` Python 3.12.14 e CLI `ig-comments` installati.
- Camoufox Python 0.5.6, browser ufficiale 152.0.4-beta.30 e Playwright 1.62.0 installati.
- Dipendenze registrate in `requirements-lock.txt`; `pip check` senza conflitti.
- 11 test automatici passati: parsing e attribuzione, replies, deduplica, checkpoint, ripresa, paginazione simulata, log senza segreti, stop HTTP/challenge e budget.
- Camoufox: avvio, pagina simulata, cookie HTTP sintetico conservato dopo chiusura/riapertura verificati.
- Chrome installato: avvio Playwright e pagina locale verificati. Chromium standalone non scaricato; disponibile tramite setup.

Il primo test con cookie inserito tramite `add_cookies` non aveva verificato la persistenza. La prova successiva usa invece `Set-Cookie` in una risposta interamente simulata e passa. Il collector non usa `add_cookies`. L'avvio Camoufox è risultato lento su questa macchina. Nessun login Instagram o accesso a contenuti Instagram è stato eseguito.

## Avvio

```powershell
cd C:\dev\Progetti\instagram-comments
.\.venv\Scripts\ig-comments.exe login
```

Accedi personalmente nel browser con credenziali/2FA, rifiuta il salvataggio password e chiudi la scheda dopo il login.

```powershell
.\.venv\Scripts\ig-comments.exe benchmark "https://www.instagram.com/reel/CODICE/" --stage small --pace 10
```

Sostituisci CODICE con un Reel pubblico e apri i commenti nella finestra. Primo target: 100 commenti unici. Report e database vengono creati in `data`.

## Limiti da verificare dal vivo

Paginazione automatica solo per GET commenti REST riconosciute e osservate sul post scelto. GraphQL supportato per acquisizione dei formati documentati nel README, non per replay. Reply raccolte quando incluse nei payload, senza esplorazione autonoma di tutte le risposte figlie. 10k/100k sono target sperimentali soggetti a budget, disponibilità dei dati e limiti Instagram. Nessuna completezza garantita.

Il problema iniziale di Python 3.10 e certificati di download è stato risolto usando Python 3.12 e le CA attendibili del sistema, mantenendo TLS verificato. `setup.ps1 -UseWindowsCertificates` rende riproducibile questa procedura. Il vecchio virtualenv creato durante il tentativo iniziale è conservato come `.venv-python310` e ignorato da Git.

README, `.env.example`, `.gitignore`, `pyproject.toml`, lock delle dipendenze, moduli Python e test sono nella cartella del progetto. Non sono stati creati commit o modificati file degli altri progetti.

# Prima verifica dal vivo — 16 settembre 2026, sera

Sessione ripresa dopo l'esaurimento crediti dell'assistente precedente. Nessun altro progetto toccato.

## Causa del fallimento iniziale

Il comando `latest esperia_italia` falliva con `error_type: Error` e zero risposte. Non era un difetto del codice: la finestra Camoufox aperta dal comando `login` era rimasta attiva dalle 23:06 e teneva `parent.lock` sul profilo, quindi il browser non poteva essere avviato una seconda volta. Ora `browser.busy()` rileva il lock e la CLI si ferma con un messaggio esplicito.

## Cosa è stato cambiato

- `browser.py`: rilevamento del profilo già in uso (`parent.lock`, `lockfile`, `SingletonLock`) e `BrowserBusy`.
- `cli.py`: guardia sul profilo occupato per tutti i comandi, e `--open-comments` anche per `test` e `benchmark`.
- `discovery.py`: diagnostica di forma nel rapporto (percorsi API osservati, nomi di connessione, presenza dello username, messaggio d'errore con query string rimossa) e lettura dei blob deduplicata.
- `shapes.py`, nuovo: `connections()` e `outline()` registrano i nomi di chiave dei payload non letti, `carries_media()` verifica se un payload identifica il media richiesto. Nomi e conteggi, mai valori.
- `collector.py`: lettura dei blob JSON incorporati nella pagina, attribuzione per URL aperto, diagnostica di forma sui payload a zero righe, conteggio `page_attributed_rows`.
- `normalize.py`: lettura della connessione `xdt_api__v1__media__media_id__comments__connection` sotto il flag esplicito `trusted_page`.

## Esito

24 test automatici passati, sette nuovi: due sul formato osservato, due sul lock del profilo, tre sulla diagnostica di forma. Ricerca del post più recente riuscita su un profilo pubblico: 10 candidati con data, selezionato quello delle 16:48 UTC. Raccolta sul post selezionato: 9 commenti unici in `data/comments.sqlite3`, tutti con autore, id autore, data, like e numero di risposte, con zero richieste generate dal collector e nessun 401, 403, 429 o challenge.

## Cosa resta aperto

Il post dichiara 290 commenti e ne abbiamo 9, cioè la sola prima pagina. Il cursore è salvato, ma le pagine successive si caricano scorrendo la lista e il progetto esclude lo scrolling automatico. Il collector ora riconosce e attribuisce le pagine che arrivano da `/api/graphql`, quindi registra tutto quello che carica una persona che scorre durante la raccolta. Andare oltre richiede una decisione: consentire uno scorrimento automatico con lo stesso pacing e gli stessi arresti, oppure tenere la raccolta guidata a mano.

L'attribuzione per contesto di pagina è più debole di quella per contenuto. Vale finché l'URL aperto è quello del post richiesto e va rivista se Instagram inizia a inviare nella stessa pagina i commenti di media diversi.

# Seconda verifica dal vivo — 17 settembre 2026, notte

Aggiunti scheda profilo e fatti del media, con `facts.py`, le tabelle `profiles` e `media`, il
comando `profile` e la cattura dei dati del post dentro la raccolta. 29 test automatici passati,
cinque nuovi su contatori, meta tag, scarto della scheda del visitatore e fatti del media.

Raccolto al 16 settembre 2026, ore 22:02 UTC, per `@esperia_italia`: 180.244 follower, 257
seguiti, 1.562 post, biografia di 144 caratteri. Del post `DdWv8x6oqaZ`: caption di 742
caratteri, 294 commenti dichiarati, 1.721 like, autore verificato. Testo integro in UTF-8.

I 294 commenti non sono raggiungibili con questo browser. Quattro strategie di scorrimento e il
clic sui controlli delle risposte non producono pagine successive, e non esiste un controllo
"carica altri". Raccolti 11 commenti distinti, copertura 3,7 per cento. Il dettaglio delle prove
è nel diario privato del progetto.

# Terza verifica dal vivo — 17 settembre 2026

La conclusione della verifica precedente, "i commenti oltre la prima pagina non sono
raggiungibili", era sbagliata. Erano tre difetti nostri: il filtro sul content-type scartava le
pagine di commenti perché arrivano come `text/javascript`; lo scorrimento non toccava il
contenitore giusto, che si raggiunge solo portando lo spinner nella vista; la condizione di
stallo guardava le righe nuove invece delle righe lette e misurava prima che la risposta
arrivasse.

Aggiunti `graph.py` con il replay della query osservata `PolarisPostCommentsPaginationQuery` e
l'espansione delle risposte, `pagination.jsonish()`, e i flag `--scroll`, `--replay-graph`,
`--expand-replies`. 34 test automatici passati.

Esito sul post `DdWv8x6oqaZ`: 119 commenti distinti, 85 di primo livello e 34 risposte, 97
autori, chiusura pulita con `comments_exhausted`, nessun 401, 403, 429 e nessuna challenge. Si
passa dal 3,7 al 39,3 per cento dei 303 dichiarati. Gli 85 di primo livello sono il tetto del
servizio, confermato da tre strategie di ordinamento e dimensione pagina che convergono tutte
sullo stesso numero con `has_next_page: false`.


# Ripresa Codex — 2026-09-17T01:00+02:00

43 test locali passati. Ripresa GraphQL verificata dal vivo con `graphql_resume_used: true`.
Corpus: 121 distinti, 86 principali e 35 risposte, su 306 dichiarati (39,54%). Due risposte
dichiarate nei thread restano mancanti. Ultimo stop: `observed_controls_exhausted`; completezza
non verificata. Zero 401/403/429/challenge ed errori nelle due nuove prove.

Le affermazioni precedenti sul tetto generale di 85 e sulla moderazione come causa certa
del divario sono superate: erano ipotesi non dimostrate. Dettagli e comandi nel diario privato del progetto.


# Risposte annidate — 2026-09-17T01:16+02:00

52 test passati. Raccolta live: 125 distinti, 88 principali e 37 risposte; 10 thread noti esauriti, zero gap noti dei thread, 125/125 username e like. Velocità completa: 34,7 distinti/minuto in 216,14 secondi. Ripresa dei 10 thread verificata in 27,84 secondi senza replay aggiuntivi. Nessun 401/403/429 o challenge. Corpus ancora parziale rispetto ai 307 dichiarati. Dettagli nel diario privato del progetto.
