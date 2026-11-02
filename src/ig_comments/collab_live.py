"""Cruscotto in diretta del giro delle collaborazioni. Legge il database in sola lettura.

  python -m ig_comments.collab_live [--porta 8766]

Poi apri http://127.0.0.1:8766 . La pagina si aggiorna da sola ogni 10 secondi.
"""
import argparse
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import settings

ROMA = ZoneInfo("Europe/Rome")
PAGINA = Path(__file__).with_name("collab_live.html")


def leggi(percorso, dal=None):
    db = sqlite3.connect(f"file:{percorso}?mode=ro", uri=True, timeout=10)
    try:
        # Il giro si conta da 'dal' (un giro puo' scavalcare la mezzanotte); senza, da mezzanotte di Roma.
        base = datetime.fromisoformat(dal).replace(tzinfo=ROMA) if dal else datetime.now(ROMA).replace(hour=0, minute=0, second=0, microsecond=0)
        inizio = base.astimezone(timezone.utc).isoformat()
        # Tutti gli account, anche quelli in pausa: risultano con l'esito del loro ultimo passaggio.
        account = {u: dict(u=u, c=cat, s="attesa") for u, cat in db.execute(
            "select username, categoria from account order by username")}
        passaggi = db.execute("""select username, inizio, fine, esito, motivo, post_visti from passaggio
                                 where inizio >= ? order by inizio""", (inizio,)).fetchall()
        collab_per = {}
        for code, u in db.execute("""select a.shortcode, a.username from autore a join post p on p.shortcode=a.shortcode
                                     where p.ultimo_visto >= ? and a.shortcode in
                                     (select shortcode from autore group by shortcode having count(*) >= 2)""", (inizio,)):
            collab_per[u] = collab_per.get(u, 0) + 1
        for u, ini, fin, esito, motivo, n in passaggi:
            if u in account:
                a = account[u]
                a.update(s=esito, m=motivo, n=n, k=collab_per.get(u, 0))
        durate = [(datetime.fromisoformat(f) - datetime.fromisoformat(i)).total_seconds()
                  for _, i, f, *_ in passaggi[-30:] if f]
        # Il ritmo vero include la pausa fra profili: distanza media fra inizi consecutivi.
        inizi = [datetime.fromisoformat(p[1]) for p in passaggi[-31:]]
        ritmo = ((inizi[-1] - inizi[0]).total_seconds() / (len(inizi) - 1)) if len(inizi) > 1 else None
        fatti = sum(1 for a in account.values() if a["s"] != "attesa")
        restano = len(account) - fatti
        fine_stimata = (datetime.now(timezone.utc) + timedelta(seconds=ritmo * restano)).isoformat() if ritmo else None
        post = []
        for code, quando, owner, autori, caption, visto in db.execute("""
                select p.shortcode, p.published_at, p.owner, group_concat(a.username, '|'), p.caption, p.ultimo_visto
                from post p join autore a on a.shortcode=p.shortcode where p.ultimo_visto >= ?
                group by p.shortcode having count(*) >= 2 order by p.ultimo_visto desc""", (inizio,)):
            post.append(dict(c=code, t=quando, o=owner, a=sorted(autori.split("|")), v=visto,
                             x=(caption or "").split("\n")[0][:140]))
        ultimi = [dict(u=u, t=f or i, s=e, m=m, n=n) for u, i, f, e, m, n in passaggi[-12:]][::-1]
        conteggi = {}
        for a in account.values():
            conteggi[a["s"]] = conteggi.get(a["s"], 0) + 1
        return dict(ora=datetime.now(timezone.utc).isoformat(), totale=len(account), fatti=fatti,
                    conteggi=conteggi, ritmo=ritmo, durata_media=sum(durate) / len(durate) if durate else None,
                    fine_stimata=fine_stimata, account=list(account.values()), post=post, ultimi=ultimi)
    finally:
        db.close()


def grafo(percorso, giorni):
    """Post in collaborazione pubblicati negli ultimi 'giorni' (0 = tutto lo storico)."""
    db = sqlite3.connect(f"file:{percorso}?mode=ro", uri=True, timeout=10)
    try:
        dal = (datetime.now(timezone.utc) - timedelta(days=giorni)).isoformat() if giorni else ""
        out = []
        for code, quando, owner, autori, caption in db.execute("""
                select p.shortcode, p.published_at, p.owner, group_concat(a.username, '|'), p.caption
                from post p join autore a on a.shortcode=p.shortcode where p.published_at >= ?
                group by p.shortcode having count(*) >= 2 order by p.ts desc""", (dal,)):
            out.append(dict(c=code, t=quando, o=owner, a=sorted(autori.split("|")), x=(caption or "").split("\n")[0][:140]))
        return dict(giorni=giorni, post=out)
    finally:
        db.close()


def registro(cartella, righe=150):
    """Coda del registro del giro piu' recente, senza le righe di scorrimento della griglia."""
    file = sorted(cartella.glob("giro-*.log"), key=lambda f: f.stat().st_mtime)
    if not file:
        return dict(file=None, righe=[])
    testo = file[-1].read_bytes()[-400_000:].decode("utf-8", "replace").splitlines()
    utili = [r for r in testo if r.strip() and not r.startswith("Inventory @")]
    return dict(file=file[-1].name, righe=utili[-righe:])


def servi(porta, percorso, dal=None):
    class Gestore(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/grafo"):
                try:
                    giorni = float(self.path.partition("giorni=")[2] or 0)
                except ValueError:
                    giorni = 0
                corpo = json.dumps(grafo(percorso, giorni), ensure_ascii=False).encode("utf-8")
                tipo, codice = "application/json", 200
            elif self.path.startswith("/registro"):
                corpo = json.dumps(registro(percorso.parent), ensure_ascii=False).encode("utf-8")
                tipo, codice = "application/json", 200
            elif self.path.startswith("/stato"):
                try:
                    corpo = json.dumps(leggi(percorso, dal), ensure_ascii=False).encode("utf-8")
                    tipo, codice = "application/json", 200
                except sqlite3.OperationalError as e:
                    corpo, tipo, codice = json.dumps(dict(errore=str(e))).encode(), "application/json", 503
            elif self.path in ("/", "/index.html"):
                corpo, tipo, codice = PAGINA.read_bytes(), "text/html; charset=utf-8", 200
            else:
                corpo, tipo, codice = b"", "text/plain", 404
            self.send_response(codice)
            self.send_header("Content-Type", tipo)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, *args):
            pass

    print(f"Cruscotto su http://127.0.0.1:{porta}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", porta), Gestore).serve_forever()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--porta", type=int, default=8766)
    ap.add_argument("--dal", help="inizio del giro da contare, ora di Roma, per esempio 2026-10-12 o 2026-10-12T08:30")
    a = ap.parse_args()
    servi(a.porta, settings().data / "collab" / "collab.sqlite3", a.dal)


if __name__ == "__main__":
    main()
