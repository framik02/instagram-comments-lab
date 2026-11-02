import argparse
import json
import os
from pathlib import Path
from .browser import open_browser, busy
from .collector import Options, collect
from .models import target_url
from .storage import Store
from .config import settings

ROOT = Path(__file__).resolve().parents[2]


def positive(value):
    n = int(value)
    if n <= 0:
        raise argparse.ArgumentTypeError("Usa un intero positivo")
    return n


def main():
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description="Instagram comments lab — sessione manuale e raccolta incrementale")
    parser.add_argument("--browser", choices=["camoufox", "chromium", "chrome"], default=os.getenv("IG_BROWSER", "camoufox"))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="Apri Instagram e accedi personalmente; chiudi la finestra per salvare")
    scheda = sub.add_parser("profile", help="Salva scheda del profilo: biografia, follower, seguiti, numero di post")
    scheda.add_argument("username")
    latest = sub.add_parser("latest", help="Trova il post pubblico più recente osservato per username")
    latest.add_argument("username")
    latest.add_argument("--collect", action="store_true", help="Avvia anche il benchmark iniziale da 100 commenti")
    latest.add_argument("--seconds", type=positive, default=600, help="Durata massima della raccolta commenti")
    latest.add_argument("--pace", type=float, default=10)
    latest.add_argument("--max-requests", type=positive, default=100)
    latest.add_argument("--resume", action="store_true")
    latest.add_argument("--scroll", action="store_true", help="Innesca le pagine con scorrimento prudente")
    latest.add_argument("--replay-graph", action="store_true", help="Riusa soltanto la query commenti osservata")
    latest.add_argument("--expand-replies", action="store_true", help="Apri i controlli delle risposte visibili")
    latest.add_argument("--replay-replies", action="store_true", help="Pagina tutti i thread noti usando la query risposte osservata")
    for name in ("test", "benchmark"):
        p = sub.add_parser(name)
        p.add_argument("url")
        p.add_argument("--seconds", type=positive, default=600)
        p.add_argument("--max-requests", type=positive, default=100)
        p.add_argument("--pace", type=float, default=float(os.getenv("IG_PACE_SECONDS", "10")))
        p.add_argument("--expected-count", type=positive, help="Conteggio visibile trascritto dalla UI, se disponibile")
        p.add_argument("--resume", action="store_true", help="Riprendi cursore salvato usando una nuova richiesta osservata")
        p.add_argument("--open-comments", action="store_true", help="Apri i commenti cliccando il controllo di lettura, senza scrivere nulla")
        p.add_argument("--expand-replies", action="store_true", help="Apri le risposte annidate cliccando i controlli di lettura")
        p.add_argument("--replay-replies", action="store_true", help="Pagina anche i thread non resi nella UI usando una query risposte osservata")
        p.add_argument("--replay-graph", action="store_true", help="Rigioca la query dei commenti gia' osservata cambiando solo il cursore del server")
        p.add_argument("--scroll", action="store_true", help="Scorri la lista dei commenti al passo indicato da --pace; deroga esplicita al principio di non scorrere da soli")
        if name == "test":
            p.add_argument("--target", type=positive, default=100)
            p.add_argument("--paginate", action="store_true", help="Abilita paginazione GET osservata e riconosciuta")
        else:
            p.add_argument("--stage", choices=["small", "10k", "100k"], default="small")
    args = parser.parse_args()
    config = settings()
    data, profile = config.data, config.profile(args.browser)
    if busy(profile):
        parser.exit(2, f"Il profilo {args.browser} e' gia' aperto in un altro processo. Chiudi la finestra "
                       "del browser lasciata aperta dal comando login e riprova; la sessione resta salvata.\n")
    if args.command == "profile":
        from .discovery import scan_profile, DiscoveryError, username
        try:
            facts = scan_profile(username(args.username), args.browser, profile, data)
        except (ValueError, DiscoveryError) as exc:
            parser.exit(2, str(exc) + "\n")
        except KeyboardInterrupt:
            parser.exit(2, "Lettura interrotta.\n")
        except Exception as exc:
            parser.exit(2, f"Lettura non riuscita ({type(exc).__name__}). Vedi data/reports/profile-*.json\n")
        print(f"@{facts['username']}"
              f" | follower {facts.get('follower_count')}"
              f" | seguiti {facts.get('following_count')}"
              f" | post {facts.get('media_count')}"
              f" | biografia {len(facts.get('biography') or '')} caratteri")
        print(f"Salvato in {data / 'comments.sqlite3'}, tabella profiles. Fonti: {facts.get('source')}")
        return
    if args.command == "latest":
        from .discovery import discover_latest, DiscoveryError, username
        try:
            handle = username(args.username)
            if not 5 <= args.pace <= 3600:
                parser.error("Il pacing deve essere tra 5 e 3600 secondi")
            selected = discover_latest(handle, args.browser, profile, data)
        except (ValueError, DiscoveryError) as exc:
            parser.exit(2, str(exc) + "\n")
        except KeyboardInterrupt:
            parser.exit(2, "Ricerca interrotta.\n")
        except Exception as exc:
            parser.exit(2, f"Ricerca non riuscita ({type(exc).__name__}). Chiudi il browser del login prima di riprovare.\n")
        if args.collect:
            result = collect(Options(selected["url"], args.browser, profile, data,
                                    target=100, seconds=args.seconds, pace=args.pace,
                                    paginate=True, stage="small", open_comments=True,
                                    max_requests=args.max_requests, resume=args.resume, scroll=args.scroll,
                                    replay_graph=args.replay_graph, expand_replies=args.expand_replies or args.replay_replies,
                                    replay_replies=args.replay_replies))
            if result["stop_reason"] != "target_reached":
                raise SystemExit(2)
        return
    if args.command == "login":
        try:
            with open_browser(args.browser, profile) as context:
                page = context.new_page()
                page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded")
                print("Inserisci credenziali e 2FA solo nel browser. Rifiuta il salvataggio password. Chiudi questa scheda dopo il login.")
                while not page.is_closed():
                    try:
                        page.wait_for_timeout(500)
                    except Exception:
                        if page.is_closed():
                            break
                        raise
        except KeyboardInterrupt:
            pass
        except Exception as exc:
            parser.exit(2, f"Browser non avviato o sessione interrotta ({type(exc).__name__}). Vedi installazione nel README.\n")
        return
    try:
        _, _, media = target_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))
    if not 5 <= args.pace <= 3600:
        parser.error("Il pacing deve essere tra 5 e 3600 secondi")
    stage = getattr(args, "stage", "test")
    target = {"small": 100, "10k": 10_000, "100k": 100_000}.get(stage, getattr(args, "target", 100))
    if stage in ("10k", "100k"):
        previous = {"10k": "small", "100k": "10k"}[stage]
        db = Store(data / "comments.sqlite3")
        runs = [json.loads(row[0]) for row in db.db.execute("SELECT metrics_json FROM runs WHERE media_id=?", (media,))]
        db.close()
        if not any(r.get("engine") == args.browser and r.get("stage") == previous and r.get("stop_reason") == "target_reached" and r.get("normalized_rows", 0) > 0 for r in runs):
            parser.error(f"Prima completa benchmark --stage {previous} sullo stesso post/browser con commenti osservati.")
    result = collect(Options(args.url, args.browser, profile, data, target=target,
                            seconds=args.seconds, max_requests=args.max_requests,
                            pace=args.pace, paginate=args.command == "benchmark" or args.paginate,
                            resume=args.resume, expected_count=args.expected_count, stage=stage,
                            open_comments=args.open_comments, scroll=args.scroll,
                            replay_graph=args.replay_graph, expand_replies=args.expand_replies or args.replay_replies,
                            replay_replies=args.replay_replies))
    if result["stop_reason"] != "target_reached":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
