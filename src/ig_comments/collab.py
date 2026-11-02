"""Monitor delle collaborazioni Instagram: chi pubblica con chi, giorno per giorno.

  python -m ig_comments.collab importa lista.csv        carica gli account da monitorare
  python -m ig_comments.collab semina                   aggiunge i post delle campagne passate
  python -m ig_comments.collab giro [--ore 8]           passaggio sui profili, dal meno aggiornato
  python -m ig_comments.collab oggi [--giorni 1]        ultime collaborazioni pubblicate
  python -m ig_comments.collab esporta                  dati per la pagina del grafo

Il peso di un arco e' il numero di post pubblicati insieme dai due account. Un post con tre
autori conta 1 per ognuna delle tre coppie. Nessun modello linguistico: i coautori sono un
campo del dato di Instagram.
"""
import argparse
import csv
import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .browser import busy
from .config import settings
from . import history
from .discovery import DiscoveryError, username
from .discovery_collab import extract_posts
from .history import inventory

# Copia di discovery con la correzione sui coautori invitati: vale solo dentro questo processo,
# discovery.py e history.py restano come sono per le altre raccolte.
history.extract_posts = extract_posts

ROMA = ZoneInfo("Europe/Rome")
# Errori che indicano Instagram che frena: dopo pochi di fila ci si ferma invece di insistere.
FRENO = ("http_429", "http_401", "http_403", "challenge_or_login")

SCHEMA = """
create table if not exists account(
  username text primary key, categoria text, follower_foglio integer,
  dichiarate text, attivo integer default 1, aggiunto_il text);
create table if not exists post(
  shortcode text primary key, owner text, published_at text, ts real,
  media_type text, product_type text, caption text, like_count integer,
  comment_count integer, primo_visto text, ultimo_visto text);
create table if not exists autore(shortcode text, username text, primary key(shortcode, username));
create table if not exists follower(username text, giorno text, follower integer, primary key(username, giorno));
create table if not exists passaggio(
  username text, inizio text, fine text, esito text, motivo text,
  da text, post_visti integer, follower integer);
create index if not exists autore_u on autore(username);
create index if not exists post_ts on post(ts);
"""


def apri(data):
    cartella = data / "collab"
    cartella.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(cartella / "collab.sqlite3")
    db.executescript(SCHEMA)
    return db


def adesso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def importa(db, percorso):
    """Il foglio ha una riga per account; 'Collaborazioni' elenca i partner del periodo del foglio."""
    righe = list(csv.DictReader(open(percorso, encoding="utf-8")))
    nuovi = 0
    for r in righe:
        try:
            u = username(r["Nome profilo"])
        except ValueError:
            print("username non valido, saltato:", r["Nome profilo"])
            continue
        partner = sorted({p.strip().lower() for p in r.get("Collaborazioni", "").split(",") if p.strip()})
        follower = r.get("Follower", "").replace(".", "").strip()
        nuovi += db.execute("select count(*) from account where username=?", (u,)).fetchone()[0] == 0
        db.execute("""insert into account(username, categoria, follower_foglio, dichiarate, aggiunto_il)
                      values(?,?,?,?,?) on conflict(username) do update set
                      categoria=excluded.categoria, follower_foglio=excluded.follower_foglio,
                      dichiarate=excluded.dichiarate""",
                   (u, r.get("Tipologia di profilo") or None, int(follower) if follower.isdigit() else None,
                    "|".join(partner), adesso()))
    db.commit()
    print(f"{len(righe)} righe lette, {nuovi} account nuovi, "
          f"{db.execute('select count(*) from account where attivo=1').fetchone()[0]} attivi")


def salva_post(db, p, visto):
    autori = {p.get("owner") or ""} | {a.lower() for a in p.get("coauthors", [])}
    autori.discard("")
    db.execute("""insert into post values(?,?,?,?,?,?,?,?,?,?,?) on conflict(shortcode) do update set
                  owner=coalesce(excluded.owner, post.owner), like_count=excluded.like_count,
                  comment_count=excluded.comment_count, caption=coalesce(excluded.caption, post.caption),
                  ultimo_visto=excluded.ultimo_visto""",
               (p["shortcode"], p.get("owner"), p["published_at"], p["timestamp"],
                str(p.get("media_type", "")), p.get("product_type"), p.get("caption"),
                p.get("like_count"), p.get("comment_count"), visto, visto))
    db.executemany("insert or ignore into autore values(?,?)", [(p["shortcode"], a) for a in autori])


def semina(db, campagne):
    """Inventari delle campagne passate. Prima della correzione sui coautori lo scraper teneva
    solo i post di cui l'account era titolare, quindi il titolare e' l'account della campagna."""
    n = 0
    lista = {r[0] for r in db.execute("select username from account")}
    for f in sorted(campagne.glob("*/inventory.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        u = d.get("username")
        if u not in lista:
            continue
        visto = datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        for p in d.get("posts", []):
            salva_post(db, dict(p, owner=p.get("owner") or u), visto)
            n += 1
    db.commit()
    print(f"{n} post dalle campagne passate")


def da_quando(db, u, giorni):
    """Dall'ultimo passaggio riuscito meno due giorni: una collaborazione accettata in ritardo
    compare nella griglia del coautore con la data originale del post."""
    r = db.execute("select max(inizio) from passaggio where username=? and esito='ok'", (u,)).fetchone()[0]
    if not r:
        # Primo passaggio: esattamente le ultime 'giorni' x 24 ore.
        return datetime.now(timezone.utc) - timedelta(days=giorni)
    return (datetime.fromisoformat(r) - timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)


def giro(db, profilo, cartella, ore, giorni, pace, limite, pausa):
    if busy(profilo):
        raise SystemExit("Il profilo del browser e' aperto da un altro processo: giro non avviato.")
    # Prima chi non e' mai stato visto, poi chi e' fermo da piu' tempo.
    coda = [r[0] for r in db.execute("""
        select a.username from account a left join
          (select username, max(inizio) m from passaggio where esito='ok' group by username) p
          on p.username=a.username where a.attivo=1 order by p.m is not null, p.m""")]
    if limite:
        coda = coda[:limite]
    scadenza = time.monotonic() + ore * 3600
    freni = errori = fatti = 0
    for u in coda:
        if time.monotonic() > scadenza:
            print("tempo finito"); break
        inizio = adesso()
        da = da_quando(db, u, giorni)
        fine = datetime.now(timezone.utc) + timedelta(days=1)
        esito, motivo, report = "ok", None, {}
        try:
            report = inventory(u, profilo, cartella / f"{u}.json", da.timestamp(), fine.timestamp(),
                               pace=pace, max_rounds=30, patience=3)
            if report.get("status") != "date_boundary_observed":
                esito, motivo = "parziale", report.get("status")
        except DiscoveryError as e:
            esito, motivo = "errore", str(e)
        except Exception as e:
            esito, motivo = "errore", type(e).__name__
        if not report:
            try:
                report = json.loads((cartella / f"{u}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report = {}
        for p in report.get("posts", []):
            salva_post(db, p, inizio)
        if isinstance(report.get("followers"), int):
            giorno = datetime.now(ROMA).date().isoformat()
            db.execute("insert or replace into follower values(?,?,?)", (u, giorno, report["followers"]))
        db.execute("insert into passaggio values(?,?,?,?,?,?,?,?)",
                   (u, inizio, adesso(), esito, motivo, da.isoformat(),
                    len(report.get("posts", [])), report.get("followers")))
        db.commit()
        fatti += 1
        collab = sum(1 for p in report.get("posts", []) if p.get("coauthors"))
        print(f"{fatti}/{len(coda)} @{u}: {esito} {motivo or ''} {len(report.get('posts', []))} post, {collab} in collaborazione", flush=True)
        errori = errori + 1 if esito == "errore" else 0
        freni = freni + 1 if motivo in FRENO else 0
        if freni >= 2 or errori >= 5:
            print("Troppi errori di fila: mi fermo. Controlla la sessione nel browser prima di ripartire.")
            return 3
        time.sleep(pausa)
    return 0


def collaborazioni(db, dal=None, al=None):
    """Post con almeno due autori, piu' recenti prima."""
    sql = """select p.shortcode, p.published_at, p.owner, group_concat(a.username, '|'), p.caption
             from post p join autore a on a.shortcode=p.shortcode
             where (? is null or p.published_at >= ?) and (? is null or p.published_at < ?)
             group by p.shortcode having count(*) >= 2 order by p.ts desc"""
    return db.execute(sql, (dal, dal, al, al)).fetchall()


def oggi(db, giorni):
    dal = (datetime.now(ROMA) - timedelta(days=giorni)).replace(hour=0, minute=0, second=0, microsecond=0)
    righe = collaborazioni(db, dal.astimezone(timezone.utc).isoformat())
    monitorati = {r[0] for r in db.execute("select username from account where attivo=1")}
    print(f"{len(righe)} post in collaborazione dal {dal:%d/%m/%Y}")
    for code, quando, owner, autori, caption in righe:
        ora = datetime.fromisoformat(quando).astimezone(ROMA)
        altri = [a for a in sorted(autori.split("|")) if a != owner]
        fuori = [a for a in altri if a not in monitorati]
        nota = f"  (fuori lista: {', '.join(fuori)})" if fuori else ""
        testo = (caption or "").split("\n")[0][:90]
        print(f"{ora:%d/%m %H:%M}  @{owner} con {', '.join('@' + a for a in altri)}{nota}\n"
              f"             https://www.instagram.com/p/{code}/  {testo}")


def esporta(db, uscita):
    nodi = {}
    for u, cat, fol, dich in db.execute("select username, categoria, follower_foglio, dichiarate from account where attivo=1"):
        nodi[u] = dict(id=u, categoria=cat, follower=fol, monitorato=True, dichiarate=dich.split("|") if dich else [])
    for u, fol in db.execute("""select f.username, f.follower from follower f
                                join (select username, max(giorno) g from follower group by username) m
                                on m.username=f.username and m.g=f.giorno"""):
        if u in nodi:
            nodi[u]["follower"] = fol
    post = []
    for code, quando, owner, autori, caption in collaborazioni(db):
        lista = sorted(autori.split("|"))
        for a in lista:
            nodi.setdefault(a, dict(id=a, categoria=None, follower=None, monitorato=False, dichiarate=[]))
        post.append(dict(c=code, t=quando, o=owner, a=lista, x=(caption or "").split("\n")[0][:140]))
    ultimo = db.execute("select max(fine) from passaggio where esito='ok'").fetchone()[0]
    dati = dict(aggiornato=ultimo, nodi=list(nodi.values()), post=post)
    uscita.parent.mkdir(parents=True, exist_ok=True)
    testo = json.dumps(dati, ensure_ascii=False, separators=(",", ":"))
    uscita.write_text(testo, encoding="utf-8")
    # La pagina porta i dati dentro: si apre anche da file, senza server.
    modello = (Path(__file__).parent / "collab_grafo.html").read_text(encoding="utf-8")
    pagina = uscita.with_name("index.html")
    pagina.write_text(modello.replace("/*DATI*/null", testo.replace("</", "<\\/")), encoding="utf-8")
    print(f"{len(post)} post in collaborazione, {len(nodi)} nodi -> {pagina}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("importa"); s.add_argument("csv")
    sub.add_parser("semina", help="carica gli inventari delle campagne passate")
    s = sub.add_parser("giro")
    s.add_argument("--ore", type=float, default=8, help="tetto di durata del giro")
    s.add_argument("--giorni", type=float, default=1, help="finestra in giorni per chi non e' mai stato visto")
    s.add_argument("--pace", type=float, default=6)
    s.add_argument("--pausa", type=float, default=10, help="secondi fra un profilo e il successivo")
    s.add_argument("--limite", type=int, help="solo i primi N profili della coda")
    s = sub.add_parser("oggi"); s.add_argument("--giorni", type=int, default=1)
    s = sub.add_parser("esporta"); s.add_argument("--uscita")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    conf = settings()
    db = apri(conf.data)
    if a.cmd == "importa":
        importa(db, a.csv)
    elif a.cmd == "semina":
        semina(db, conf.data / "campaigns")
    elif a.cmd == "giro":
        return giro(db, conf.profile(), conf.data / "collab" / "inventari", a.ore, a.giorni, a.pace, a.limite, a.pausa)
    elif a.cmd == "oggi":
        oggi(db, a.giorni)
    else:
        esporta(db, Path(a.uscita) if a.uscita else conf.data / "collab" / "web" / "dati.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
