"""'Informazioni su questo account' per gli autori dei commenti.

La scheda che Instagram apre dal menu del profilo dichiara mese di iscrizione, paese
dell'account e, se ci sono, i cambi di nome. La richiesta si osserva aprendo la scheda
del profilo raccolto e si rigioca dalla pagina cambiando solo `target_user_id`, che per
ogni autore e' l'`author_id` gia' salvato con il commento.
"""
import argparse
import json
import re
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlparse

from .browser import open_browser, busy
from .collector import challenge
from .config import settings
from .discovery import username
from .graph import parse_body
from .models import redact, utcnow
from .storage import Store

APP_ID = "com.bloks.www.ig.about_this_account"

SCHEMA = """
CREATE TABLE IF NOT EXISTS account_about(
 user_id TEXT PRIMARY KEY, username TEXT, date_joined TEXT, joined_month TEXT,
 country TEXT, former_usernames INTEGER, verified_since TEXT, labels_json TEXT,
 status TEXT NOT NULL, observed_at TEXT NOT NULL
);
"""

MONTHS = {name: i + 1 for i, names in enumerate([
    ("january", "gennaio"), ("february", "febbraio"), ("march", "marzo"), ("april", "aprile"),
    ("may", "maggio"), ("june", "giugno"), ("july", "luglio"), ("august", "agosto"),
    ("september", "settembre"), ("october", "ottobre"), ("november", "novembre"),
    ("december", "dicembre")]) for name in names}
JOINED = re.compile(r"^(date joined|data di iscrizione)\s+(.+)$", re.I)
VERIFIED = re.compile(r"^(verified|verificato)\s+(.+)$", re.I)
FORMER = re.compile(r"^(former usernames|nomi utente precedenti)\s*(\d+)?", re.I)
LABEL = re.compile(r'AccessibilityExtension":\{"enabled":true,"label":"((?:[^"\\]|\\.)*)"')
COUNTRY = re.compile(r'"key":"IG_ABOUT_THIS_ACCOUNT:about_this_account_country","mode":"p","initial":"((?:[^"\\]|\\.)*)"')
VISIBLE = re.compile(r'"key":"IG_ABOUT_THIS_ACCOUNT:about_this_account_country_visibility","mode":"p","initial":(true|false)')


class AboutError(RuntimeError):
    pass


def seed_from(request):
    """Tieni la richiesta osservata solo se e' la scheda 'about' con un target numerico."""
    url = urlparse(request.url)
    if (request.method != "POST" or url.scheme != "https" or
            url.hostname not in {"instagram.com", "www.instagram.com"} or
            url.path != "/async/wbloks/fetch/" or f"appid={APP_ID}" not in (url.query or "")):
        return None
    fields = dict(parse_qsl(request.post_data or "", keep_blank_values=True))
    try:
        params = json.loads(fields.get("params") or "")
    except ValueError:
        return None
    if not isinstance(params, dict) or not str(params.get("target_user_id", "")).isdigit():
        return None
    return {"url": request.url, "fields": fields}


def body_for(seed, user_id):
    fields = dict(seed["fields"])
    params = json.loads(fields["params"])
    params["target_user_id"] = str(user_id)
    fields["params"] = json.dumps(params, separators=(",", ":"))
    return urlencode(fields)


def month(text):
    parts = (text or "").strip().lower().split()
    if len(parts) == 2 and parts[0] in MONTHS and parts[1].isdigit():
        return f"{int(parts[1]):04d}-{MONTHS[parts[0]]:02d}"
    return None


def unescape(value):
    try:
        return json.loads(f'"{value}"')
    except ValueError:
        return value


def parse(text):
    """Legge le etichette di accessibilita', le stesse che la scheda mostra a schermo."""
    labels = list(dict.fromkeys(unescape(v) for v in LABEL.findall(text or "")))
    out = dict(date_joined=None, joined_month=None, verified_since=None, former_usernames=None,
               country=None, labels=labels)
    for label in labels:
        if (m := JOINED.match(label)) and not out["date_joined"]:
            out["date_joined"], out["joined_month"] = m[2].strip(), month(m[2])
        elif (m := VERIFIED.match(label)) and not out["verified_since"]:
            out["verified_since"] = m[2].strip()
        elif (m := FORMER.match(label)) and out["former_usernames"] is None:
            out["former_usernames"] = int(m[2]) if m[2] else None
    visible = VISIBLE.search(text or "")
    country = COUNTRY.search(text or "")
    if country and not (visible and visible[1] == "false"):
        out["country"] = unescape(country[1])
    return out


IN_PAGE_FETCH = """
async ({url, body}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(url, {method: 'POST', body: body,
      headers: {'content-type': 'application/x-www-form-urlencoded'},
      credentials: 'include', mode: 'same-origin', redirect: 'error', signal: controller.signal});
    return {status: response.status, text: await response.text()};
  } finally { clearTimeout(timer); }
}
"""

OPEN_ABOUT = """
async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const icon = document.querySelector('svg[aria-label="Options"], svg[aria-label="Opzioni"]');
  if (!icon) return 'no_options';
  icon.closest('[role=button]').click();
  for (let i = 0; i < 20; i++) {
    await wait(250);
    for (const el of document.querySelectorAll('button, [role=button], span, div')) {
      const t = (el.innerText || '').trim();
      if (el.children.length <= 1 && /^(About this account|Informazioni su questo account)$/i.test(t)) {
        (el.closest('button,[role=button]') || el).click();
        return 'clicked';
      }
    }
  }
  return 'no_menu_item';
}
"""


def pending_authors(store, handle):
    return store.db.execute(
        "SELECT c.author_id, MAX(c.username) FROM comments c JOIN media m USING(media_id) "
        "LEFT JOIN account_about a ON a.user_id=c.author_id "
        "WHERE m.owner_username=? AND c.author_id IS NOT NULL AND (a.user_id IS NULL OR a.status!='ok') "
        "GROUP BY c.author_id ORDER BY MIN(c.timestamp)", (handle,)).fetchall()


def save(store, user_id, name, facts, status):
    with store.db:
        store.db.execute(
            "INSERT OR REPLACE INTO account_about VALUES(?,?,?,?,?,?,?,?,?,?)",
            (user_id, name, facts.get("date_joined"), facts.get("joined_month"), facts.get("country"),
             facts.get("former_usernames"), facts.get("verified_since"),
             json.dumps(facts.get("labels") or [], ensure_ascii=False), status, utcnow()))


def run(handle, engine, profile, data, limit, pace, log=print):
    store = Store(data / "comments.sqlite3")
    store.db.executescript(SCHEMA)
    todo = pending_authors(store, handle)[:limit]
    log(f"@{handle}: {len(todo)} autori da leggere in questo giro, passo {pace}s")
    seeds, done, counts = [], 0, {}
    try:
        with open_browser(engine, profile) as context:
            page = context.new_page()
            page.on("request", lambda req: (s := seed_from(req)) and seeds.append(s))
            page.goto(f"https://www.instagram.com/{handle}/", wait_until="domcontentloaded")
            page.wait_for_timeout(5000)
            outcome = page.evaluate(OPEN_ABOUT)
            page.wait_for_timeout(4000)
            if not seeds:
                raise AboutError(f"Richiesta della scheda non osservata ({outcome}).")
            page.keyboard.press("Escape")
            seed = seeds[0]
            for user_id, name in todo:
                time.sleep(pace)
                reply = page.evaluate(IN_PAGE_FETCH, {"url": seed["url"], "body": body_for(seed, user_id)})
                status = reply.get("status")
                if status in (401, 403, 429):
                    raise AboutError(f"HTTP {status} dopo {done} autori: lettura fermata.")
                payload = parse_body(reply.get("text"))
                if challenge(payload) or (isinstance(payload, dict) and payload.get("error")):
                    detail = payload.get("errorSummary") or payload.get("error") if isinstance(payload, dict) else None
                    raise AboutError(f"Risposta di blocco dopo {done} autori: {redact(detail)}")
                facts = parse(reply.get("text"))
                state = "ok" if facts["date_joined"] else ("empty" if status == 200 else f"http_{status}")
                save(store, user_id, name, facts, state)
                done += 1
                counts[state] = counts.get(state, 0) + 1
                if done % 25 == 0 or done == len(todo):
                    log(f"  {done}/{len(todo)} {counts}")
    finally:
        store.close()
    return done, counts


def main():
    parser = argparse.ArgumentParser(description="Mese di iscrizione e paese degli autori dei commenti")
    parser.add_argument("username")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--pace", type=float, default=6)
    parser.add_argument("--browser", default="camoufox")
    args = parser.parse_args()
    if not 3 <= args.pace <= 3600:
        parser.error("Il passo deve stare fra 3 e 3600 secondi")
    config = settings()
    profile = config.profile(args.browser)
    if busy(profile):
        parser.exit(2, "Il profilo del browser e' aperto in un altro processo.\n")
    try:
        done, counts = run(username(args.username), args.browser, profile, config.data, args.limit, args.pace)
    except AboutError as exc:
        parser.exit(2, str(exc) + "\n")
    print(f"Letti {done} autori: {counts}")


if __name__ == "__main__":
    sys.exit(main())
