# Instagram Comments Lab

Revisione del 20 settembre 2026: console e coordinamento riorganizzati, percorsi condivisi,
statistiche corrette e interfaccia responsive. Vedi [architettura e verifica](ARCHITECTURE.md).
I risultati live citati sotto restano osservazioni storiche.

MVP Python per raccogliere commenti pubblici da post/Reel attraverso dati strutturati, con login personale, sessione persistente e SQLite. Baseline: connessione domestica, nessun proxy. Nessun OCR, account farm, rotazione identità o bypass delle challenge. Lo scorrimento opzionale serve a innescare richieste; i commenti vengono letti dai payload, non dal testo del DOM.

## Stato e limiti reali

Il progetto è stato provato su Instagram: al 17 settembre 2026, ore 01:12 Europe/Rome, il corpus del primo post comprende 125 commenti distinti (88 principali e 37 risposte), su 307 dichiarati in quell'osservazione. La ripresa GraphQL è stata verificata anche dal vivo. **Non è una promessa di estrarre 100.000 commenti o tutti quelli dichiarati dal sito.** Endpoint e formati possono cambiare; il dettaglio cronologico resta nel diario privato del progetto.

- Camoufox è il default; `--browser chromium` usa Playwright Chromium e `--browser chrome` il Chrome installato. Profili separati; nessun fallback silenzioso. Nessuna configurazione stealth aggiuntiva.
- Il browser osserva JSON. Per avviare la raccolta può essere necessario aprire manualmente i commenti. Il collector riconosce il formato REST `comments` del media selezionato e connessioni GraphQL `edge_media_to_parent_comment` / `edge_media_to_comment` all'interno di un media identificato.
- REST rimane disponibile soltanto per GET osservate e riconosciute. Le prove reali hanno usato GraphQL: `--replay-graph` riusa una `PolarisPostCommentsPaginationQuery` osservata per il media richiesto, cambiando solo `after`. Endpoint, document ID, ordinamento e dimensione pagina non vengono inventati. Timeout 30 secondi e nessun redirect nel replay.
- `--expand-replies` apre i controlli disponibili delle risposte: non garantisce l'esplorazione di ogni thread. `coverage_details` conta separatamente padri, risposte e risposte dichiarate nei thread ma ancora mancanti.
- **Il conteggio dichiarato non è il bersaglio.** `comment_count` somma Instagram e la copia in crosspost su Facebook, e la pagina stessa lo scrive in fondo, `This reel has N comments from Facebook.` I commenti di Facebook non esistono su Instagram e da lì non sono raggiungibili. `coverage_ratio` si misura quindi su `comment_count - fb_comment_count`, e il totale dichiarato resta visibile a parte come `declared_comment_count`. Misurato il 17 settembre 2026 su cinque Reel della stessa testata: 1.916 commenti raccolti su 2.062 raggiungibili, **92,9 per cento**, con quattro post su cinque fra il 96,4 e il 98,5. La quota di discussione che vive su Facebook varia molto, dal 41 all'87 per cento, quindi il rapporto sul dichiarato oscilla senza che cambi nulla nella raccolta.
- Il divario fra commenti contati e commenti serviti, quando resta dopo aver tolto la quota Facebook, è un indizio di moderazione in corso: commenti cancellati dagli autori, rimossi dalla redazione o trattenuti dai filtri restano nel contatore e non nella lista. Su un post polemico è stato del 42 per cento, sugli altri quattro sotto il 4. Va registrato per post, non mediato.
- La ripresa riapre il post e richiede una nuova richiesta riconosciuta dalla UI: riusa il cursore salvato con credenziali fresche in memoria. Non prosegue in autonomia dopo logout/challenge. Un cursore scaduto richiede un nuovo giro senza `--resume`; deduplica sempre attiva. Non cambiare ordinamento durante un giro.
- `--resume` vale ora anche per GraphQL: checkpoint atomico nello stream `graphql-pagination`, vincolato alla query, al media, all'ordinamento e alla dimensione pagina. I vecchi checkpoint osservativi di Claude non vengono spacciati per cursori compatibili. Un checkpoint esaurito non cerca commenti pubblicati dopo: per aggiornare il corpus esegui un nuovo giro senza `--resume`.

## Cosa si è osservato dal vivo, 16 settembre 2026

Prima verifica reale su un profilo pubblico, con sessione personale e browser Camoufox. Vale per quel giorno; Instagram può cambiare formato.

- Sul profilo e sul post esaminati non sono state osservate richieste REST di commenti, ma `POST /api/graphql` e `POST /graphql/query`. Questo non dimostra che tutti i client Instagram usino lo stesso formato.
- La prima pagina di commenti non arriva dalla rete. Sta nel JSON incorporato nella pagina, dentro `script[type="application/json"]`, al percorso `require[][][].__bbox.require[][][].__bbox.result.data.xdt_api__v1__media__media_id__comments__connection`. Per questo il collector ora legge anche i blob della pagina, non solo le risposte.
- Quel payload non contiene nessuna identità del media: né shortcode né id numerico. L'unico legame con il post è l'URL aperto. Le righe che ne derivano sono quindi attribuite per contesto di pagina e non per contenuto, sono marcate con lo stream `page-embedded` e vengono lette solo finché l'URL aperto è ancora quello del post richiesto.
- Il nodo commento porta `pk`, `text`, `created_at`, `comment_like_count`, `child_comment_count`, `parent_comment_id` e `user`, quindi il normalizzatore esistente lo legge senza modifiche.
- La connessione espone `page_info.end_cursor` e `has_next_page`. La versione iniziale leggeva solo il bootstrap; le prove successive hanno aggiunto scorrimento opzionale per innescare le richieste e replay della query osservata. I risultati iniziali riportati sotto sono storici, non il limite attuale.
- Prova eseguita su un post con 290 commenti dichiarati: 9 righe raccolte dal bootstrap, complete di autore, data, like e numero di risposte, con zero richieste generate dal collector.

## Installazione Windows (PowerShell)

```powershell
cd C:\dev\Progetti\instagram-comments
.\setup.ps1
```

Lo script crea `.venv`, installa il progetto con Camoufox e scarica il browser. Non cambia la policy PowerShell del computer. Se la policy locale impedisce lo script, usa manualmente Python 3.11+:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[camoufox]"
.\.venv\Scripts\python.exe -m camoufox fetch
```

Se `python` non è nel PATH, `setup.ps1` cerca il runtime Codex locale; puoi anche passare `-Python 'C:\percorso\python.exe'`. I comandi successivi non richiedono attivazione del virtualenv. `.env.example` è facoltativo: copialo in `.env` per cambiare percorsi/default, senza password o token.

Se il download incontra errori di certificato o si blocca nel caricamento dello store di certificati, usa `.\setup.ps1 -UseWindowsCertificates`: esporta le CA già attendibili di Windows in `.venv/windows-ca.pem` e le usa per questa sessione PowerShell. La verifica TLS resta attiva; non usa `trusted-host` o `verify=False`. Per rigenerare il file dopo aggiornamenti delle CA, ripeti il comando.

## Scheda del profilo

```powershell
.\.venv\Scripts\ig-comments.exe profile esperia_italia
```

Salva in SQLite, tabella `profiles`, biografia, nome, follower, seguiti e numero di post. Ogni
campo porta la sua provenienza nella colonna `source`, perché le fonti sono diverse e non valgono
uguale. I contatori si leggono dall'intestazione resa, con il numero esatto preso dall'attributo
`title` quando è coerente con quello arrotondato. La biografia del profilo visitato non compare in
nessun payload e si legge dal meta tag `description`, che però riporta contatori di una copia
vecchia: da lì si prende solo il testo. L'unico nodo con `biography` nei dati della pagina è la
scheda dell'account con cui si è loggati, e viene scartato dal confronto sullo username.

## Trovare il post più recente di un profilo

```powershell
.\.venv\Scripts\ig-comments.exe latest esperia_italia

# Ricerca + primo benchmark con le opzioni validate nel percorso di raccolta
.\.venv\Scripts\ig-comments.exe latest esperia_italia --collect --scroll --replay-graph --replay-replies --pace 10 --seconds 240 --max-requests 90
```

Apre il profilo, confronta le date dei post ricevuti nei dati del profilo e sceglie il più recente, senza dare per scontato che il primo riquadro sia l'ultimo pubblicato. Si ferma invece di scegliere a caso se non riesce a verificare autore, data o visibilità pubblica. Con `--collect` prosegue con la raccolta iniziale da 100 commenti. Il rapporto della ricerca resta in `data/reports/latest-<username>.json` e contiene solo nomi di chiave e conteggi.

Se un browser è già aperto sullo stesso profilo, per esempio la finestra lasciata dal comando `login`, i comandi si fermano subito con un messaggio esplicito: un profilo non si apre due volte.

## Primo login

```powershell
.\.venv\Scripts\ig-comments.exe login
```

Inserisci personalmente credenziali/2FA nel browser. Rifiuta il salvataggio password del browser. Chiudi la scheda aperta dal comando dopo il login: il contesto viene chiuso e la sessione resta in `profiles/camoufox`. Il programma non legge campi password né registra credenziali. I profili contengono però cookie/sessioni sensibili e il browser può conservarli su disco: non sono una cassaforte cifrata dal progetto. Non condividerli, non usare cartelle sincronizzate/pubbliche, limita l'accesso Windows. Non aprire due processi sullo stesso profilo.

## Primo test e benchmark progressivi

Scegli un post **pubblico** con almeno circa 100 commenti. Sostituisci l'URL segnaposto. Il programma non verifica da solo la visibilità pubblica del profilo: evita post privati accessibili al tuo account.

```powershell
# Osservazione senza richieste di paginazione aggiuntive (5 minuti)
.\.venv\Scripts\ig-comments.exe test "https://www.instagram.com/reel/CODICE/" --seconds 300

# Primo benchmark: target 100 unici, 10 minuti, massimo 100 richieste rilevanti
.\.venv\Scripts\ig-comments.exe benchmark "https://www.instagram.com/reel/CODICE/" --stage small --pace 10

# Solo dopo small riuscito sullo stesso media/browser
.\.venv\Scripts\ig-comments.exe benchmark "https://www.instagram.com/reel/CODICE/" --stage 10k --resume --seconds 3600 --max-requests 300 --pace 15

# Solo dopo 10k riuscito: target sperimentale, può richiedere più sessioni
.\.venv\Scripts\ig-comments.exe benchmark "https://www.instagram.com/reel/CODICE/" --stage 100k --resume --seconds 7200 --max-requests 500 --pace 20
```

Apri i commenti nel browser quando richiesto. Non fare altre operazioni su Instagram durante la raccolta. Il pacing (minimo 5 secondi, default 10) riguarda le richieste create dal collector; il browser genera proprie richieste di pagina. I budget non garantiscono che si raggiunga il target; il numero massimo può essere superato dalle richieste iniziali simultanee della pagina. Il target è sul totale deduplicato del media nel database e può essere superato dall'ultima pagina. Si possono ripetere le fasi con `--resume` dopo un arresto per budget; dopo 401/403/429/challenge interrompi i test e verifica manualmente l'account, senza retry ravvicinati.

`--expected-count 12345` registra il conteggio visibile che hai trascritto dalla UI; altrimenti usa quello della risposta dati se presente, o lascia la completezza sconosciuta. Il test passivo può essere abilitato alla paginazione con `--paginate`, e con `--open-comments` apre i commenti cliccando il controllo di lettura invece di aspettare che lo faccia una persona. I budget documentati per `10k` e `100k` non bastano da soli a raggiungere quei bersagli: a venti commenti per pagina, 300 e 500 richieste valgono circa 6.000 e 10.000 righe. Ctrl+C salva quanto già elaborato. Exit code 0: target raggiunto; 2: risultato parziale, arresto o errore; leggi `stop_reason`.

Stop automatico su 401/403/429, challenge riconosciuta, errori HTTP, redirect di replay, cursori ripetuti, tre pagine senza nuovi ID, budget di tempo/richieste. Non vengono ritentate richieste fallite. Una challenge in un formato non riconosciuto può richiedere intervento manuale; nessun bypass implementato.

## Confrontare i browser

```powershell
.\setup.ps1 -Browser chromium
.\.venv\Scripts\ig-comments.exe --browser chromium login
.\.venv\Scripts\ig-comments.exe --browser chromium benchmark "https://www.instagram.com/reel/CODICE/" --stage small
```

Per un confronto pulito usa stesso post, account e rete, tempi separati e database distinti: prima di ogni comando imposta `$env:IG_DATA_DIR = 'data-chromium'` oppure `'data-camoufox'`. Non confrontare incrementi su un database già riempito dall'altro browser. Chrome richiede un'installazione locale e `--browser chrome`. Non eseguire i benchmark simultaneamente.

## Il muro della paginazione dei commenti

Come si percorrono le pagine osservate, verificato il 17 settembre 2026 con
Camoufox e sessione personale. Il comando completo:

```powershell
.\.venv\Scripts\ig-comments.exe test "https://www.instagram.com/p/CODICE/" `
  --open-comments --scroll --replay-graph --expand-replies `
  --target 400 --pace 5 --seconds 420 --max-requests 900
```

Tre meccanismi disponibili; la loro necessità dipende dalle risposte della pagina.

1. `--scroll` porta lo spinner di caricamento dentro la vista con `scrollIntoView`. La lista dei
   commenti sta in un contenitore proprio e non risponde né a `scrollTop` impostato da codice né
   alla rotella sulla finestra: solo l'ingresso dello spinner nella vista innesca la pagina
   successiva. Serve anche ad allontanarsi e tornare, perché l'osservatore scatta sul passaggio.
2. `--replay-graph` rigioca la query che il browser ha già fatto, `PolarisPostCommentsPaginationQuery`,
   cambiando solo il cursore che il server ha restituito. L'interfaccia smette di chiedere verso
   gli 82 commenti mentre il cursore dichiara ancora `has_next_page: true`. La richiesta parte
   **dalla pagina**, con `fetch` e `credentials: 'include'`: ricostruita da fuori viene respinta
   con `error 1357054`.
3. `--expand-replies` apre i thread cliccando i controlli "View all N replies", che caricano
   `PolarisPostChildCommentsQuery`. I nodi portano `parent_comment_id`, quindi la struttura del
   thread è nei dati.

Due dettagli che fanno la differenza fra zero righe e tutte le righe. Le pagine di commenti
arrivano con `content-type: text/javascript`, non `application/json`, e un filtro che cerca la
parola json le scarta tutte. Alcune risposte portano il prefisso anti hijacking `for (;;);`
prima del JSON.

**Quanto si è osservato.** La prova registrata da Claude sul primo post ha raccolto 85 commenti
principali e 34 risposte su 303 dichiarati, circa il 39 per cento. Le catene provate terminavano
con `has_next_page: false`, ma questo non dimostra un tetto generale del servizio né la causa
dei commenti mancanti. Il controllo locale successivo ha trovato due risposte dichiarate nei
thread ma non presenti nel corpus. Moderazione, filtri, sessione, contatori o limiti del
collector restano ipotesi da verificare. `observed_top_level_exhausted` e
`observed_controls_exhausted` descrivono soltanto ciò che è stato percorso;
`completeness: not_verified` evita di dichiarare il corpus completo.


## Risposte annidate e velocità

```powershell
.\.venv\Scripts\ig-comments.exe test "https://www.instagram.com/p/CODICE/" --open-comments --scroll --replay-graph --replay-replies --target 1000 --pace 10 --seconds 360 --max-requests 100
```

`--replay-replies` apre un controllo di lettura per osservare la query reale delle risposte,
poi percorre i padri già nel database anche quando non sono visibili nella pagina. Usa solo
gli ID raccolti per quel media e i cursori restituiti; preserva username, autore, like e padre.
Accoda anche risposte che dichiarano figli. I checkpoint sono separati per thread e vengono
salvati nella stessa transazione delle righe. `--resume` recupera quelli compatibili dopo aver
osservato una richiesta fresca; per cercare nuove risposte in thread già esauriti, ometti il flag.
Disponibile anche con `latest --collect`. I limiti di target, tempo e richieste restano attivi:
un target raggiunto può fermare il giro prima che tutti i thread siano stati percorsi.

Misurazione del 17 settembre: 125 distinti in 216,14 secondi, **34,7 commenti/minuto** con passo
10 secondi. Di questi, 4 erano nuovi nel database già popolato. `comments_per_minute` conta gli
ID distinti letti in quel giro, inclusi quelli già archiviati; `new_comments_per_minute` conta
solo gli ID aggiunti. `normalized_rows` può includere duplicati e non va usato come velocità
di raccolta unica. Le durate includono avvio del browser, navigazione e attese.

`field_coverage` documenta presenza di username, author_id e like_count; zero like è un valore
valido, NULL significa non disponibile. `reply_pagination` riporta thread noti, esauriti,
pendenti e ripresi. `observed_reply_threads_exhausted` significa soltanto che le catene dei
thread individuati sono finite, non che tutti i commenti dichiarati da Instagram siano accessibili.
La prova live ha completato 10 thread; fixture coprono anche thread su più pagine e figli di risposte.

Non è stata misurata una soglia di blocco: i piccoli test senza errori non garantiscono che
sessioni da 10k/100k funzionino. Nessuna ricerca intenzionale del limite o retry aggressivo.

## Output e architettura

- `src/ig_comments/browser.py`: adapter browser e profili persistenti.
- `pagination.py`: riconoscimento allowlist e gestione cursori osservati.
- `replies.py`: query figlia osservata, coda dei thread e checkpoint per padre.
- `normalize.py`, `models.py`: modelli e normalizzatori espliciti.
- `storage.py`: SQLite WAL, upsert per comment_id e checkpoint nella stessa transazione; schema versione 1, indice media.
- `collector.py`: raccolta, pacing, stop, logging e metriche.
- `cli.py`: login, profile, latest, test, benchmark a fasi con prerequisiti.
- `facts.py`: biografia, caption e contatori, ognuno con la sua provenienza.
- `discovery.py`: post più recente di un profilo, per data e non per posizione nella griglia.
- `shapes.py`: nomi di chiave dei payload che il parser non riesce a leggere, per riconoscere un formato nuovo senza salvarne il contenuto.
- `data/comments.sqlite3`: tabelle `comments`, `checkpoints`, `runs`, `profiles` e `media`. In `comments`: comment_id, post_id (shortcode), media_id (ID numerico), username/author_id, text, timestamp UTC, like_count, parent_comment_id, reply_count e scraped_at UTC. I campi mancanti sono NULL.
- `data/reports/<run_id>.json`: metriche e motivo arresto; `.jsonl`: richieste rilevanti (path, metodo, status, origine), errori per tipo, quantità riconosciute. Nessun header, query string, corpo o testo commento nei log. Non viene salvato raw JSON per ridurre dati e segreti persistenti.

Le metriche includono unici nuovi/totali, righe normalizzate, richieste rilevanti che hanno restituito risposta e richieste emesse dal collector, durata, 401/403/429/challenge, errori, conteggio osservato e rapporto di copertura. `response_body_bytes` misura solo i corpi JSON ispezionati, non traffico totale su rete/compressione/media; richieste fallite senza risposta non entrano nel conteggio browser. Non è una stima del consumo dati domestico totale.

La copertura è sconosciuta se manca la quota Facebook (salvo zero commenti dichiarati).
Le nuove sessioni riportano `coverage_basis`; un conteggio manuale resta distinto dal
denominatore derivato dai dati. Il rapporto aggregato della console include soltanto
i post con denominatore noto, senza dichiarare una completezza certificata.

Schema tabellare e `Comment.record()` permettono la futura migrazione a PostgreSQL/Parquet; nessun exporter è incluso in questo MVP. I checkpoint sono locali al media e allo stream riconosciuto. Le transazioni evitano avanzamenti senza commenti; riavvio e deduplica evitano duplicati. Usa una sola raccolta per database/profilo alla volta.

## Test locali senza Instagram

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

52 test automatici verificati il 17 settembre 2026: includono ripresa GraphQL, compatibilità del checkpoint, pagina terminale vuota, errori GraphQL HTTP 200, conteggio delle risposte mancanti e prevenzione del riavvio della catena durante il caricamento delle risposte. Non aprono browser né usano credenziali. Le prove live, limitate ai post registrati, sono documentate nel diario privato del progetto.

## Termini e privacy

Prima dell'uso controlla i [termini Instagram](https://help.instagram.com/termsofuse) e le autorizzazioni applicabili alla raccolta automatizzata. La pubblicità di un commento non equivale a libero riutilizzo dei dati personali. Definisci finalità, minimizzazione, accessi e tempi di conservazione per il tuo progetto; evita la diffusione dei dataset nominativi. Login e automazione possono causare limitazioni/challenge anche con pacing prudente. Non usare un account essenziale per i primi test.

Documentazione tecnica consultata: [Camoufox persistent context](https://camoufox.com/python/usage/), [Playwright persistent context](https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch-persistent-context), [Playwright APIRequestContext](https://playwright.dev/python/docs/api/class-apirequestcontext). Queste API descrivono il browser, non garantiscono la compatibilità degli endpoint interni Instagram.


## Raccolta di un profilo per intervallo di date

Il modulo `history` crea un inventario persistente dai dati strutturati del feed pubblico.
Scorre soltanto il profilo per attivare le normali risposte della UI, verifica autore e data,
esclude i post fuori intervallo (anche quelli fissati in alto). Due pagine successive di
nuovi post anteriori al periodo fermano la ricerca: questo e' un confine osservato, non
una certificazione di completezza del feed. Uno stallo resta esplicitamente parziale.

Esempio Windows, dalla cartella del progetto (date UTC, termine escluso):

```powershell
.\.venv\Scripts\python.exe -m ig_comments.history esperia_italia --since 2026-06-17 --until 2026-09-18 --collect
```

Per riprendere senza rifare l'inventario:

```powershell
.\.venv\Scripts\python.exe -m ig_comments.history esperia_italia --since 2026-06-17 --until 2026-09-18 --reuse-inventory --collect
```

Manifesto e risultati per post sono in `data/campaigns/USERNAME-INIZIO-FINE/`.
Testi dei post, contatori, commenti e risposte restano nel database SQLite esistente.
La sessione browser e' riutilizzata sequenzialmente; pausa di dieci secondi tra post e
tra richieste generate. Il batch si arresta su HTTP 401/403/429, challenge ed errori.
Un post senza commenti dichiarati viene registrato e saltato. Lo stallo di un singolo
post viene registrato come parziale e non impedisce di visitare gli altri.
I budget per post sono 900 secondi e 150 richieste rilevanti. `--seconds` cambia il tetto di
tempo per post, `--pace` il minimo fra una richiesta e la successiva, `--max-posts N` visita
solo i primi N post del periodo partendo dal piu' recente.

## Console locale

Una pagina su `127.0.0.1` per mettere in coda le campagne e leggere i numeri, senza ricordare
i comandi. Solo libreria standard, nessuna dipendenza in piu'.

```powershell
.\avvia-ui.ps1
```

Apre `http://127.0.0.1:8765`. Con `-Porta 9000` cambia porta, con `-NoBrowser` non apre il
browser da sola.

**Raccolta.** Si scelgono uno o piu' profili, l'intervallo di date, quanti post al massimo,
il pacing e il tetto per post. Ogni profilo diventa un lavoro e i lavori scorrono in fila,
uno alla volta: il profilo del browser prende un lock solo, quindi due campagne insieme si
ucciderebbero a vicenda. Ogni scheda mostra l'ultima riga di log, il log intero, e da quanto
il lavoro e' muto. Il silenzio e' il segnale che conta: il tetto di tempo si controlla a ogni
giro del ciclo e una chiamata appesa lo scavalca, come e' successo per trenta minuti il
17 settembre 2026. Il pulsante `ferma` uccide l'albero di processi.

**Risultati.** Conteggi per profilo, campagne e sessioni, con durata, velocità e motivo
di arresto. Il rapporto raccolti / Instagram si calcola soltanto sui post con quota
Facebook nota; gli altri restano visibili senza percentuale. La fine di un percorso
osservato non certifica la completezza. Le vecchie esportazioni non vengono riscritte.

La pagina non riceve mai credenziali: il pulsante di accesso lancia lo stesso comando `login`
e le credenziali si inseriscono soltanto nel browser. Lo stato dei lavori sta in
`data/web/jobs.json`, i log in `data/web/logs/`. La chiusura normale interrompe i processi attivi; dopo un arresto forzato occorre verificare il browser. I lavori non conclusi vengono segnati come interrotti al riavvio.
