"""Raccolta commenti Facebook con il metodo di Instagram.

Login personale nel browser (profilo separato), si osserva la query che la pagina fa e la si
rigioca dalla pagina con fetch, cambiando solo cursore e, per le risposte, il commento padre
con il suo expansion_token. Nessun doc_id indovinato: se una query non è stata osservata,
quel tratto non si raccoglie e il rapporto lo dichiara.

    python -m ig_comments.fb_collect post <url o id>
    python -m ig_comments.fb_collect page <pagina> --since 2026-09-01 --until 2026-10-06
    python -m ig_comments.fb_collect page <pagina> --since ... --list-only
"""
import argparse
import json
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlparse

from . import facebook as fb
from .browser import busy, open_browser
from .config import settings
from .models import utcnow
from .storage import Store

IN_PAGE_FETCH = """
async ({url, body, headers}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const r = await fetch(url, {method: 'POST', body, headers, credentials: 'include',
      mode: 'same-origin', redirect: 'error', signal: controller.signal});
    return {status: r.status, text: await r.text()};
  } finally { clearTimeout(timer); }
}
"""

# Il post si apre in un dialogo: i commenti successivi arrivano scorrendo i suoi riquadri.
SCROLL_BOXES = """
() => {
  const boxes = [...document.querySelectorAll('div')].filter(d => d.scrollHeight > d.clientHeight + 100
      && /auto|scroll/.test(getComputedStyle(d).overflowY));
  for (const b of boxes) b.scrollTop = b.scrollHeight;
  window.scrollTo(0, document.body.scrollHeight);
  return boxes.length;
}
"""

# Etichette visibili, per sapere quale ordinamento dei commenti è attivo.
LABELS = """
(wanted) => [...document.querySelectorAll('span[dir="auto"], div[role=button] span, div[role=menuitem] span')]
  .map(e => (e.innerText || '').trim()).filter(t => wanted.includes(t))
"""

CLICK_LABEL = """
(labels) => {
  for (const el of document.querySelectorAll('span[dir="auto"], div[role=button] span, div[role=menuitem] span')) {
    if (labels.includes((el.innerText || '').trim())) { el.scrollIntoView({block: 'center'}); el.click(); return el.innerText.trim(); }
  }
  return null;
}
"""

EXPAND_REPLIES = """
() => {
  const wanted = /^Visualizza (tutte le )?\\d+ rispost|^View (all )?\\d+ repl/i;
  for (const el of document.querySelectorAll('span[dir="auto"], div[role=button]')) {
    const t = (el.innerText || '').trim();
    if (t.length < 50 && wanted.test(t) && !el.dataset.fbClicked) {
      el.dataset.fbClicked = '1'; el.scrollIntoView({block: 'center'}); el.click(); return t;
    }
  }
  return null;
}
"""

ALL_COMMENTS = ["Tutti i commenti", "All comments"]
RELEVANT = ["Più pertinenti", "Most relevant", "Più recenti", "Newest"]


class Stop(RuntimeError):
    """Un segnale che ferma tutta la campagna: blocco, login, errore del server."""


def log(message):
    print(message, flush=True)


class PostCollector:
    def __init__(self, page, store, post_id, opt, facts=None):
        self.page, self.store, self.post_id, self.opt = page, store, str(post_id), opt
        self.facts = facts or {}
        self.seeds = {}
        self.expand = {}
        self.top = None
        self.seen = set()
        self.m = dict(post_id=self.post_id, started_at=utcnow(), declared=None, order=None,
                      top_exhausted=False, replays=0, dropped_other_post=0,
                      reply_threads=0, reply_threads_done=0, reply_threads_unreachable=0,
                      missing_seeds=[], stop_reason=None)

    # --- ciò che passa sul filo -------------------------------------------------------------
    def ingest(self, objs, name=None):
        rows, expand, dropped = fb.comments(objs, self.post_id)
        self.m["dropped_other_post"] += dropped
        if rows:
            self.store.save(rows, self.post_id, "facebook", None)
            self.seen.update(r.comment_id for r in rows)
        for cid, info in expand.items():
            self.expand.setdefault(cid, info)
        if name is None or name in fb.TOP_QUERIES:
            info = fb.top_page_info(objs)
            if info is not None:
                self.top = info

    def on_response(self, response):
        u = urlparse(response.url)
        if u.hostname not in {"www.facebook.com", "web.facebook.com"} or u.path != "/api/graphql/":
            return
        fields = dict(parse_qsl(response.request.post_data or "", keep_blank_values=True))
        name = fields.get("fb_api_req_friendly_name")
        if name not in fb.COMMENT_QUERIES:
            return
        if response.status in (401, 403, 429):
            self.m["stop_reason"] = f"http_{response.status}"
            return
        try:
            objs = fb.lines_of(response.text())
        except Exception:
            return
        if name in fb.CURSOR_FIELD and name not in self.seeds and not fb.errors(objs):
            self.seeds[name] = {"url": response.url, "fields": fields,
                                "headers": {k: v for k, v in response.request.all_headers().items()
                                            if k.lower().startswith("x-")}}
        self.ingest(objs, name)

    # --- replay ------------------------------------------------------------------------------
    def replay(self, name, **variables):
        seed = self.seeds[name]
        body = urlencode(fb.with_variables(seed, **variables))
        headers = dict(seed["headers"], **{"content-type": "application/x-www-form-urlencoded"})
        r = self.page.evaluate(IN_PAGE_FETCH, {"url": seed["url"], "body": body, "headers": headers})
        self.m["replays"] += 1
        if r["status"] in (401, 403, 429):
            raise Stop(f"http_{r['status']}")
        if r["status"] != 200:
            raise Stop(f"http_{r['status']}")
        objs = fb.lines_of(r["text"])
        if not objs:
            raise Stop("risposta_non_json")
        if fb.errors(objs):
            raise Stop("graphql_error: " + json.dumps(fb.errors(objs))[:200])
        time.sleep(self.opt.pace)
        return objs

    # --- passaggi ----------------------------------------------------------------------------
    def open(self):
        self.page.goto(f"https://www.facebook.com/{self.post_id}", wait_until="domcontentloaded")
        time.sleep(6)
        url = self.page.url
        if any(k in url for k in ("/login", "/checkpoint")):
            raise Stop("login_o_checkpoint")
        html = self.page.content()
        blocks = fb.html_blocks(html)
        self.ingest(blocks)
        self.m["declared"] = fb.feed_posts(html).get(self.post_id)
        if self.m["declared"] is None and "comments" in self.facts:
            self.m["declared"] = self.facts["comments"]

    def order_all(self):
        """Si chiede "Tutti i commenti": il default "Più pertinenti" ne nasconde una parte."""
        if self.page.evaluate(LABELS, ALL_COMMENTS):
            self.m["order"] = "tutti"
            return
        if not self.page.evaluate(CLICK_LABEL, RELEVANT):
            self.m["order"] = "non_trovato"
            return
        time.sleep(2)
        clicked = self.page.evaluate(CLICK_LABEL, ALL_COMMENTS)
        self.m["order"] = "tutti" if clicked else "pertinenti"
        time.sleep(4)

    def top_level(self):
        if self.top is None or not self.top.get("has_next_page"):
            self.m["top_exhausted"] = self.top is not None
            return
        for _ in range(self.opt.scrolls):
            if fb.PAGINATION in self.seeds:
                break
            self.page.evaluate(SCROLL_BOXES)
            time.sleep(4)
        if fb.PAGINATION not in self.seeds:
            self.m["missing_seeds"].append(fb.PAGINATION)
            return
        # La pagina può aver già chiesto qualche pagina scorrendo: si riparte dall'ultimo cursore.
        pages = 0
        while self.top.get("has_next_page") and self.top.get("end_cursor") and pages < self.opt.max_pages:
            before = len(self.seen)
            objs = self.replay(fb.PAGINATION, commentsAfterCursor=self.top["end_cursor"])
            self.ingest(objs, fb.PAGINATION)
            pages += 1
            if len(self.seen) == before:
                break
        self.m["top_exhausted"] = not self.top.get("has_next_page")

    def observe_reply_seeds(self):
        needed = {fb.DEPTH1} | ({fb.DEPTH2} if any(i["depth"] >= 1 for i in self.expand.values()) else set())
        for _ in range(8):
            if needed <= set(self.seeds):
                return
            if not self.page.evaluate(EXPAND_REPLIES):
                return
            time.sleep(4)
            needed |= {fb.DEPTH2} if any(i["depth"] >= 1 for i in self.expand.values()) else set()

    def replies(self):
        done = set()
        while True:
            todo = [cid for cid in self.expand if cid not in done]
            if not todo:
                break
            if fb.DEPTH1 not in self.seeds or fb.DEPTH2 not in self.seeds:
                self.observe_reply_seeds()
            for cid in todo:
                done.add(cid)
                info = self.expand[cid]
                name = fb.DEPTH1 if info["depth"] == 0 else fb.DEPTH2
                self.m["reply_threads"] += 1
                if name not in self.seeds:
                    self.m["reply_threads_unreachable"] += 1
                    if name not in self.m["missing_seeds"]:
                        self.m["missing_seeds"].append(name)
                    continue
                cursor, pages = None, 0
                while pages < self.opt.max_pages:
                    objs = self.replay(name, id=info["feedback"], expansionToken=info["token"],
                                       **{fb.CURSOR_FIELD[name]: cursor})
                    self.ingest(objs, name)
                    pages += 1
                    page_info = fb.replies_page_info(objs) or {}
                    if page_info.get("has_next_page") and page_info.get("end_cursor"):
                        cursor = page_info["end_cursor"]
                    else:
                        break
                self.m["reply_threads_done"] += 1

    def run(self):
        self.page.on("response", self.on_response)
        try:
            self.open()
            self.order_all()
            if self.m["stop_reason"]:
                raise Stop(self.m["stop_reason"])
            self.top_level()
            if self.opt.replies:
                self.replies()
        except Stop as exc:
            self.m["stop_reason"] = str(exc)
            raise
        finally:
            self.page.remove_listener("response", self.on_response)
            self.finish()
        return self.m

    def finish(self):
        cov = self.store.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(parent_comment_id IS NULL),0) FROM comments WHERE media_id=?",
            (self.post_id,)).fetchone()
        self.m.update(collected=cov[0], top_level=cov[1], replies=cov[0] - cov[1], finished_at=utcnow())
        if self.m["declared"]:
            self.m["coverage"] = round(cov[0] / self.m["declared"], 3)
        facts = {"media_id": self.post_id, "shortcode": self.post_id, "comment_count": self.m["declared"],
                 "caption": self.facts.get("text"), "owner_username": self.facts.get("page"),
                 "taken_at": fb.stamp(self.facts.get("created")) if self.facts.get("created") else None,
                 "source": "facebook"}
        self.store.save_media(facts)
        self.store.run(uuid.uuid4().hex, self.post_id, self.m)
        if self.m["stop_reason"] is None and self.m["top_exhausted"] and not self.m["missing_seeds"]:
            self.store.save([], self.post_id, "facebook-done", {"exhausted": True, "at": utcnow()})


def post_id_from(value):
    value = value.strip()
    if value.isdigit():
        return value
    m = re.search(r"facebook\.com/(?:[^/]+/posts/|permalink\.php\?story_fbid=|photo\.php\?fbid=|)(\d{8,})", value)
    if m:
        return m.group(1)
    return None


def resolve_post(page, url):
    """Un URL con pfbid non porta l'id numerico: si apre e lo si legge dalla pagina."""
    page.goto(url, wait_until="domcontentloaded")
    time.sleep(6)
    m = re.search(r'"post_id":"(\d+)"', page.content())
    return m.group(1) if m else None


def owner_of(text):
    m = re.search(r'"owning_profile":\{"__typename":"(\w+)","name":"([^"]*)"', text or "")
    return (m.group(1), m.group(2)) if m else (None, None)


def discover(page, slug, since, until, max_scrolls, shots=None):
    """Post di una pagina fra since e until, dalle risposte del feed (i link nel DOM non bastano)."""
    found, texts = {}, []

    def on_response(response):
        if urlparse(response.url).path == "/api/graphql/":
            try:
                texts.append(response.text())
            except Exception:
                pass

    page.on("response", on_response)
    page.goto(f"https://www.facebook.com/{slug}", wait_until="domcontentloaded")
    time.sleep(8)
    html = page.content()
    kind, name = owner_of(html)
    # Con le pagine del nuovo formato anche una pagina si presenta come User: il nome è il controllo.
    log(f"Proprietario: {name}" if name else "Proprietario non letto")
    found.update(fb.stories(fb.html_blocks(html)))
    stale = 0
    for i in range(max_scrolls):
        before = len(found)
        # La rotella del mouse in Camoufox può bloccarsi e non sempre arriva al feed.
        page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(4)
        while texts:
            found.update(fb.stories(fb.lines_of(texts.pop(0))))
        fresh = [v for k, v in list(found.items())[before:]]
        stale = stale + 1 if not fresh else 0
        dated = [v["created"] for v in fresh if v["created"]]
        log(f"  feed {i + 1}: {len(found)} post, il più vecchio nuovo "
            f"{datetime.fromtimestamp(min(dated), timezone.utc).date() if dated else '-'}")
        # Il primo post può essere fissato e vecchio: ci si ferma quando un intero blocco nuovo è prima di since.
        if dated and max(dated) < since.timestamp():
            break
        if stale == 2 and shots is not None:
            page.screenshot(path=str(shots / f"feed-{slug}.png"))
            buttons = page.evaluate("""() => [...new Set([...document.querySelectorAll('[role=button], [role=dialog] span')]
                .map(e => (e.innerText || '').trim()).filter(t => t && t.length < 40))].slice(0, 40)""")
            log(f"  feed fermo, pulsanti visibili: {buttons}")
        if stale >= 5:
            break
    page.remove_listener("response", on_response)
    for v in found.values():
        v["page"] = slug
    return {k: v for k, v in found.items()
            if v["created"] and since.timestamp() <= v["created"] < until.timestamp()}


def date(value):
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ig_comments.fb_collect")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("post")
    p.add_argument("target", help="URL del post o id numerico")
    g = sub.add_parser("page")
    g.add_argument("slug", help="nome della pagina nell'URL, es. nomepagina")
    g.add_argument("--since", type=date, required=True)
    g.add_argument("--until", type=date, default=None, help="esclusa; default domani")
    g.add_argument("--list-only", action="store_true")
    g.add_argument("--feed-scrolls", type=int, default=60)
    g.add_argument("--max-posts", type=int, default=500)
    g.add_argument("--redo", action="store_true", help="riprende anche i post già chiusi")
    for s in (p, g):
        s.add_argument("--pace", type=float, default=2.5, help="secondi fra due richieste rigiocate")
        s.add_argument("--scrolls", type=int, default=12)
        s.add_argument("--max-pages", type=int, default=500)
        s.add_argument("--no-replies", dest="replies", action="store_false")
        s.add_argument("--restart-every", type=int, default=5, help="post fra due riavvii del browser")
        s.add_argument("--login-wait", type=int, default=300)
    opt = ap.parse_args(argv)

    cfg = settings()
    profile = cfg.profiles / "camoufox-facebook"
    if busy(profile):
        sys.exit("Profilo Facebook occupato da un altro processo.")
    data = cfg.data / "facebook"
    store = Store(data / "comments.sqlite3")
    reports = data / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    report = {"started_at": utcnow(), "command": vars(opt) | {"since": str(getattr(opt, "since", "")),
                                                               "until": str(getattr(opt, "until", ""))},
              "posts": [], "stop_reason": None}
    report_path = reports / f"{time.strftime('%Y%m%d-%H%M%S')}.json"

    def save_report():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    def logged_in(context, page):
        page.set_default_navigation_timeout(90000)
        page.goto("https://www.facebook.com/", wait_until="domcontentloaded")
        deadline = time.monotonic() + opt.login_wait
        while not any(c["name"] == "c_user" for c in context.cookies("https://www.facebook.com")):
            if time.monotonic() > deadline:
                raise Stop("login_mancante")
            log("In attesa del login nella finestra del browser...")
            time.sleep(10)

    queue = []
    try:
        with open_browser("camoufox", profile) as context:
            page = context.pages[0] if context.pages else context.new_page()
            logged_in(context, page)
            if opt.cmd == "post":
                pid = post_id_from(opt.target) or resolve_post(page, opt.target)
                if not pid:
                    raise Stop("id_post_non_trovato")
                queue = [(pid, {})]
            else:
                until = opt.until or datetime.fromtimestamp(time.time() + 86400, timezone.utc)
                posts = discover(page, opt.slug, opt.since, until, opt.feed_scrolls, reports)
                ordered = sorted(posts.items(), key=lambda kv: kv[1]["created"])
                log(f"Post nel periodo: {len(ordered)}, commenti dichiarati "
                    f"{sum(v['comments'] or 0 for _, v in ordered)}")
                report["inventory"] = {k: v for k, v in ordered}
                save_report()
                if opt.list_only:
                    for k, v in ordered:
                        log(f"  {k}  {datetime.fromtimestamp(v['created'], timezone.utc):%Y-%m-%d}  "
                            f"{v['comments']}  {(v['text'] or '')[:60]!r}")
                    return
                if not opt.redo:
                    ordered = [(k, v) for k, v in ordered if not store.checkpoint(k, "facebook-done")]
                queue = ordered[:opt.max_posts]
    except Stop as exc:
        report["stop_reason"] = str(exc)
        save_report()
        sys.exit(f"Fermato: {exc}")

    # Il browser si riapre ogni pochi post: la memoria della macchina è il limite vero.
    for start in range(0, len(queue), opt.restart_every):
        chunk = queue[start:start + opt.restart_every]
        try:
            with open_browser("camoufox", profile) as context:
                page = context.pages[0] if context.pages else context.new_page()
                page.set_default_navigation_timeout(90000)
                for pid, facts in chunk:
                    log(f"Post {pid} ({start + chunk.index((pid, facts)) + 1}/{len(queue)})")
                    m = PostCollector(page, store, pid, opt, facts).run()
                    report["posts"].append(m)
                    save_report()
                    log(f"  dichiarati {m['declared']}, raccolti {m['collected']} "
                        f"({m['top_level']} + {m['replies']} risposte), primo livello esaurito "
                        f"{m['top_exhausted']}, ordine {m['order']}, richieste {m['replays']}"
                        + (f", query mai osservate {m['missing_seeds']}" if m["missing_seeds"] else ""))
        except Stop as exc:
            report["stop_reason"] = str(exc)
            save_report()
            sys.exit(f"Fermato: {exc}")
        except Exception as exc:
            report["stop_reason"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            save_report()
            raise
    report["finished_at"] = utcnow()
    save_report()
    total = sum(m["collected"] for m in report["posts"])
    log(f"\nFatto: {len(report['posts'])} post, {total} commenti in archivio per questi post. "
        f"Rapporto {report_path}")


if __name__ == "__main__":
    main()
