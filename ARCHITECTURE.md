# Architettura e verifica — 20 settembre 2026

La console avvia campagne sequenziali; la raccolta conserva gli adapter REST/GraphQL,
la verifica dell'attribuzione dei commenti, la deduplica e i checkpoint atomici esistenti.
Il refactoring riguarda il coordinamento, la configurazione e la lettura dei risultati.

## Responsabilità

| Modulo | Responsabilità |
|---|---|
| `config.py` | Percorsi condivisi, `.env`, `IG_DATA_DIR`, `IG_PROFILE_DIR` |
| `jobs.py` | Validazione, archivio dei lavori, un worker, processi, annullamento e log |
| `history.py` | Inventario pubblico e campagna sequenziale; associazione con il lavoro della UI |
| `collector.py` | Orchestrazione di una raccolta; adapter, budget e metriche |
| `policy.py` | Esiti osservati e denominatore Instagram quando i contatori sono noti |
| `analytics.py` | Query SQLite in sola lettura, aggregazione per profilo e lavoro |
| `web/transport.py` | HTTP locale, controllo di origine, limiti delle richieste, risposte JSON |
| `web/server.py` | Avvio compatibile con `avvia-ui.ps1` |
| `web/index.html`, `app.js`, `styles.css` | Struttura, interazioni e presentazione |

## Problemi risolti

- La campagna ignorava i percorsi configurati nella console. Ora CLI, campagna e UI
  usano la stessa configurazione; il processo figlio riceve i percorsi assoluti.
- Un annullamento fra assegnazione dello stato e creazione del processo poteva perdere
  il processo. Creazione, registrazione e annullamento sono ora coordinati dallo stesso lock.
- I lavori venivano attribuiti alle sessioni in base all'orario. Le nuove sessioni
  portano `job_id` fino al database. Quelle precedenti senza ID non vengono attribuite per inferenza.
- Le campagne parziali terminavano con successo. Il codice 2 indica ora un risultato
  parziale, distinto dall'errore e dal lavoro concluso. Un blocco 401/403/429 o una challenge
  impedisce il riavvio automatico anche se il collector ha registrato `collection_error`.
- Un browser che moriva a meta' post fermava tutta la campagna. `replay_error` e
  `reply_replay_error` valgono ora come `collection_error`: secondo tentativo su istanza
  nuova, e se cade di nuovo si perde quel post, non l'inventario. Tre cadute di fila
  fermano comunque la campagna, perche' a quel punto il guasto non e' del singolo post.
  Il riavvio periodico del browser passa da ogni dodici post a ogni tre, e i tre punti
  che registravano solo il tipo dell'eccezione ne scrivono ora anche il messaggio
  ripulito, nel log e nel campo `stop_detail` del rapporto.
- La console vedeva solo i lavori che aveva lanciato lei. Una campagna avviata da riga di
  comando lasciava in vista l'ultima scheda fallita e un chip "Browser occupato" senza spiegazione.
  `/api/state` porta ora anche `unattended`, le campagne che si dichiarano in corso e che la
  console non sta seguendo, lette da `collection.json` e rilette solo quando il file cambia.
  La riga dichiara quello che si osserva, l'ora dell'ultimo post chiuso e lo stato del browser,
  senza soglie inventate sul silenzio.
- La console eseguiva una query aggiuntiva per ogni post. I conteggi sono aggregati
  in una sola query; le statistiche complessive includono tutte le sessioni, la tabella ne mostra fino a 400.
- La quota Facebook mancante veniva trattata come zero. Il rapporto ora usa soltanto
  post con denominatore noto, escludendo gli altri sia dal numeratore sia dal denominatore.
  Contatori incoerenti restano non disponibili. Il totale dei commenti conserva tutte le righe.
- Il parametro dei log consentiva percorsi arbitrari. Si accettano soltanto identificativi
  di lavori presenti nell'archivio; la lettura dal disco è limitata a 128 KiB e 400 righe.
- L'API accettava richieste da origini esterne e corpi non controllati. Ora verifica
  Host/Origin, tipo JSON, dimensione massima di 64 KiB, tipi, date, limiti e numeri finiti.
- La UI nascondeva alcuni errori, perdeva nomi di profilo invalidi e cancellava i dati
  visibili in caso di disconnessione. Ora mostra feedback, conserva i dati precedenti,
  evita aggiornamenti di stato sovrapposti e ignora risposte di filtri ormai superati.

## Stati e persistenza

`queued → running → done | partial | failed`, con `stopping → cancelled` per l'arresto.
La cancellazione di un lavoro in coda non apre il browser. Gli accessi già accodati o
attivi non vengono duplicati. Gli stati si salvano sostituendo atomicamente `jobs.json`.
Alla riapertura, i vecchi lavori attivi o in coda diventano `interrupted`: non ripartono
automaticamente. La coda si sospende se la pulizia di un processo o il salvataggio falliscono.

La chiusura normale arresta il processo attivo e il suo albero. Un arresto forzato del server
o del sistema non garantisce questa pulizia; il lock del profilo browser resta una protezione
ulteriore. La presenza di un profilo salvato non certifica che il login sia ancora valido.

## Verifica riproducibile

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -B scripts\check_console_ui.py
```

Al 20 settembre 2026: 97 test automatici passati. Le regressioni aggiunte coprono
cancellazione durante l'avvio, processi locali reali, ripartenza del server, API HTTP,
conteggi mancanti, associazione dei lavori, configurazione e campagne parziali/bloccate.
Su Windows il test di arresto richiede il permesso di terminare i propri processi con `taskkill`.

Verifica UI con Chrome locale, dati temporanei e worker disattivato: desktop 1440×1080,
mobile 390×844, nessun errore JavaScript e nessuno sforamento orizzontale. Verificati
validazione, coda, log, annullamento, risultati e disconnessione. Le schermate vengono
salvate in una cartella temporanea indicata alla fine del comando.

Non è stata eseguita una nuova raccolta Instagram durante questa revisione. La velocità
e la compatibilità attuale degli endpoint non sono quindi state misurate. I limiti
temporali del collector restano cooperativi: una chiamata browser bloccata può superarli.
Il collector rimane l'orchestratore principale; non sono state riscritte le strategie
di paginazione già coperte dai test. Gli script di report storici conservano le precedenti
definizioni: per nuove letture della copertura usare la console aggiornata.
