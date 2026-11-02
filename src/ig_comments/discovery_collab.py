"""Resolve the newest observed public profile post without assuming grid order."""
from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import re
import time

from .browser import open_browser
from .collector import challenge
from .models import redact, target_url, utcnow
from .pagination import jsonish, relevant


# Structural names only: connection/field keys, never values or user text.
STRUCTURE = re.compile(r'"(xdt_api__[a-z0-9_]+|edge_[a-z0-9_]+)"')
FEED_KEYS = {"edge_owner_to_timeline_media", "edge_felix_video_timeline",
             "xdt_api__v1__feed__user_timeline_graphql_connection"}
PRIVATE_NOTICE = re.compile(r"(account is private|account è privato)", re.I)


class DiscoveryError(RuntimeError):
    pass


def username(value):
    value = value.strip().replace("\\_", "_").lstrip("@").lower()
    if not re.fullmatch(r"[a-z0-9_.]{1,30}", value):
        raise ValueError("Indica uno username Instagram, per esempio esperia_italia.")
    return value


def post_content(obj):
    """What the post says, as the feed payload carries it. Empty fields are left out."""
    out = {}
    cap = obj.get("caption")
    if isinstance(cap, dict) and isinstance(cap.get("text"), str):
        out["caption"] = cap["text"]
    edges = (obj.get("edge_media_to_caption") or {}).get("edges") if isinstance(obj.get("edge_media_to_caption"), dict) else None
    if "caption" not in out and edges and isinstance(edges[0], dict):
        text = (edges[0].get("node") or {}).get("text")
        if isinstance(text, str):
            out["caption"] = text
    for key in ("media_type", "product_type", "like_count", "comment_count", "play_count",
                "view_count", "accessibility_caption", "carousel_media_count"):
        if isinstance(obj.get(key), (int, str)) and not isinstance(obj.get(key), bool):
            out[key] = obj[key]
    authors = [a.get("username") for a in obj.get("coauthor_producers") or [] if isinstance(a, dict)]
    if authors:
        out["coauthors"] = [a for a in authors if isinstance(a, str)]
    alts = [c.get("accessibility_caption") for c in obj.get("carousel_media") or []
            if isinstance(c, dict) and isinstance(c.get("accessibility_caption"), str)]
    if alts:
        out["carousel_alt"] = alts
    images = []
    for c in (obj.get("carousel_media") or [obj]):
        cands = ((c.get("image_versions2") or {}).get("candidates") or []) if isinstance(c, dict) else []
        if cands and isinstance(cands[0], dict) and isinstance(cands[0].get("url"), str):
            images.append(cands[0]["url"])
    if images:
        out["images"] = images
    return out


def merge_post(old, new):
    """Several payloads describe the same post; keep what any of them said."""
    merged = dict(old or {})
    merged.update({k: v for k, v in new.items() if v not in (None, "", [])})
    return merged


def extract_posts(payload, handle):
    posts = {}
    visibility = None

    def walk(obj, owner=None, in_feed=False):
        nonlocal visibility
        if isinstance(obj, list):
            for item in obj:
                walk(item, owner, in_feed)
        elif isinstance(obj, dict):
            current = obj.get("username")
            if isinstance(current, str):
                owner = current.lower()
                if owner == handle and isinstance(obj.get("is_private"), bool):
                    visibility = not obj["is_private"]
            author = obj.get("owner") or obj.get("user")
            author_name = author.get("username") if isinstance(author, dict) else None
            if isinstance(author_name, str):
                owner = author_name.lower()
            code = obj.get("shortcode") or obj.get("code")
            stamp = obj.get("taken_at_timestamp", obj.get("taken_at"))
            # A collab post sits in every coauthor's grid but its owner is the creator only.
            coauthors = {a.get("username", "").lower() for a in obj.get("coauthor_producers") or [] if isinstance(a, dict)}
            if in_feed and (owner == handle or handle in coauthors) and isinstance(code, str) and isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                if 0 < stamp <= time.time() + 300:
                    try:
                        url, _, media_id = target_url(f"https://www.instagram.com/p/{code}/")
                        taken_at = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
                    except (ValueError, OverflowError, OSError):
                        pass
                    else:
                        posts[code] = merge_post(posts.get(code), dict(
                            url=url, shortcode=code, media_id=media_id, owner=owner,
                            timestamp=stamp, published_at=taken_at, **post_content(obj)))
            for key, value in obj.items():
                if isinstance(value, (dict, list)):
                    # Only profile-feed connections; never suggested posts or stories.
                    feed = key in FEED_KEYS
                    keep = in_feed and key in {"edges", "node", "media", "items"}
                    walk(value, owner, feed or keep)

    walk(payload)
    return list(posts.values()), visibility


def choose_latest(posts):
    if not posts:
        raise DiscoveryError("Nessun post con autore e data verificabili nei dati del profilo. Nessun post scelto a caso.")
    return max(posts, key=lambda p: (p["timestamp"], int(p["media_id"])))


def discover_latest(handle, engine, profile, data, seconds=30):
    handle = username(handle)
    queue = deque()
    posts = {}
    public = None
    selected = None
    seen_blobs = set()
    names = set()
    diagnostics = dict(api_paths=[], payloads_parsed=0, blobs_parsed=0, handle_in_payloads=False,
                       is_private_present=False, feed_keys_present=[], connection_names=[],
                       evaluate_errors=0, final_path=None, private_notice=False, error_message=None)
    metrics = dict(username=handle, observed_at=utcnow(), responses=0, body_bytes=0,
                   parse_errors=0, source="profile_network_and_embedded_json",
                   scope="newest dated post in the observed initial profile feed; no exhaustive scan",
                   diagnostics=diagnostics)
    blocked = None

    def inspect(text):
        """Record the shape of a payload, never its content."""
        if handle in text.lower():
            diagnostics["handle_in_payloads"] = True
        if '"is_private"' in text:
            diagnostics["is_private_present"] = True
        names.update(STRUCTURE.findall(text))

    def capture(response):
        nonlocal blocked
        if relevant(response.url):
            metrics["responses"] += 1
            path = response.url.split("?")[0].split("instagram.com", 1)[-1]
            if path not in diagnostics["api_paths"] and len(diagnostics["api_paths"]) < 40:
                diagnostics["api_paths"].append(path)
            if response.status in (401, 403, 429):
                blocked = f"HTTP {response.status}: raccolta fermata."
            elif len(queue) < 100:
                queue.append(response)
            else:
                blocked = "Troppe risposte del profilo: raccolta fermata."

    def consume(payload):
        nonlocal public
        if challenge(payload):
            raise DiscoveryError("Instagram richiede login/verifica: completa la verifica manualmente.")
        found, visibility = extract_posts(payload, handle)
        if visibility is False:
            raise DiscoveryError("Il profilo risulta privato: nessuna raccolta.")
        if visibility is True:
            public = True
        posts.update({p["shortcode"]: p for p in found})

    try:
        with open_browser(engine, profile) as context:
            page = context.new_page()
            page.on("response", capture)
            print(f"Apro @{handle}; cerco date dei post nei dati del profilo...", flush=True)
            response = page.goto(f"https://www.instagram.com/{handle}/", wait_until="domcontentloaded", timeout=60_000)
            if response and response.status >= 400:
                raise DiscoveryError(f"Pagina profilo: HTTP {response.status}.")
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if page.is_closed():
                    raise DiscoveryError("Browser chiuso durante la ricerca.")
                diagnostics["final_path"] = page.url.split("?")[0]
                if any(x in page.url for x in ("/accounts/login", "/challenge", "/checkpoint")):
                    raise DiscoveryError("Sessione assente o verifica richiesta. Esegui prima il comando login.")
                if blocked:
                    raise DiscoveryError(blocked)
                while queue:
                    r = queue.popleft()
                    if not jsonish(r.headers.get("content-type", "")):
                        continue
                    try:
                        if int(r.headers.get("content-length", "0")) > 16_000_000:
                            continue
                        body = r.body()
                        metrics["body_bytes"] += len(body)
                        if len(body) > 16_000_000:
                            continue
                        text = body.decode("utf-8", "replace")
                        payload = json.loads(text)
                    except Exception:
                        metrics["parse_errors"] += 1
                        continue
                    diagnostics["payloads_parsed"] += 1
                    inspect(text)
                    consume(payload)
                # Instagram may embed initial structured data in script elements.
                try:
                    blobs = page.locator('script[type="application/json"]').evaluate_all(
                        "nodes => nodes.slice(0,100).map(n => n.textContent).filter(t => t.length < 16000000)")
                except Exception as exc:
                    # A client-side navigation destroys the execution context; retry on the next tick.
                    diagnostics["evaluate_errors"] += 1
                    diagnostics["error_message"] = redact(exc)
                    blobs = []
                for blob in blobs:
                    digest = hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()
                    if digest in seen_blobs:
                        continue
                    seen_blobs.add(digest)
                    try:
                        payload = json.loads(blob)
                    except (ValueError, TypeError):
                        continue
                    diagnostics["blobs_parsed"] += 1
                    inspect(blob)
                    consume(payload)
                if posts and public is True:
                    break
                page.wait_for_timeout(1000)
            if blocked:
                raise DiscoveryError(blocked)
            try:
                diagnostics["private_notice"] = bool(PRIVATE_NOTICE.search(page.locator("body").inner_text(timeout=5_000)))
            except Exception:
                pass
            if public is not True:
                raise DiscoveryError("Non riesco a verificare che il profilo sia pubblico dai dati ricevuti; ricerca interrotta.")
            selected = choose_latest(list(posts.values()))
            metrics.update(status="selected", candidates=len(posts), selected=selected)
    except BaseException as exc:
        metrics.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "error", error_type=type(exc).__name__)
        if not isinstance(exc, KeyboardInterrupt):
            diagnostics["error_message"] = redact(exc)
        raise
    finally:
        diagnostics["connection_names"] = sorted(names)[:40]
        diagnostics["feed_keys_present"] = sorted(FEED_KEYS & names)
        folder = data / "reports"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"latest-{handle}.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(f"Post piu' recente osservato: {selected['url']} - {selected['published_at']} ({len(posts)} candidati)", flush=True)
    return selected


HEADER_SCRIPT = """
() => {
  const header = document.querySelector('header');
  return {
    text: header ? header.innerText : '',
    titles: header ? [...header.querySelectorAll('[title]')].map(e => e.getAttribute('title')) : [],
    meta: (document.querySelector('meta[name=description]') || {}).content || null
  };
}
"""


def scan_profile(handle, engine, profile, data, seconds=25):
    """Biography from the payloads, follower and following from the rendered header."""
    from .facts import from_meta, header_counts, profile_facts
    from .storage import Store

    handle = username(handle)
    responses = []
    facts = None
    header = {}
    metrics = dict(username=handle, observed_at=utcnow(), payloads=0, blobs=0,
                   source_biography=None, source_counts=None)

    try:
        with open_browser(engine, profile) as context:
            page = context.new_page()
            page.set_viewport_size({"width": 1400, "height": 950})
            page.on("response", lambda r: responses.append(r) if relevant(r.url) else None)
            print(f"Apro @{handle}; leggo scheda e contatori...", flush=True)
            opened = page.goto(f"https://www.instagram.com/{handle}/", wait_until="domcontentloaded", timeout=60_000)
            if opened and opened.status >= 400:
                raise DiscoveryError(f"Pagina profilo: HTTP {opened.status}.")
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline and facts is None:
                if any(x in page.url for x in ("/accounts/login", "/challenge", "/checkpoint")):
                    raise DiscoveryError("Sessione assente o verifica richiesta. Esegui prima il comando login.")
                payloads = []
                for response in list(responses):
                    if not jsonish(response.headers.get("content-type", "")):
                        continue
                    try:
                        payloads.append(json.loads(response.body()))
                    except Exception:
                        continue
                metrics["payloads"] = len(payloads)
                try:
                    blobs = page.locator('script[type="application/json"]').evaluate_all(
                        "nodes => nodes.slice(0,120).map(n => n.textContent).filter(t => t.length < 16000000)")
                except Exception:
                    blobs = []
                metrics["blobs"] = len(blobs)
                for blob in blobs:
                    try:
                        payloads.append(json.loads(blob))
                    except (ValueError, TypeError):
                        continue
                for payload in payloads:
                    if challenge(payload):
                        raise DiscoveryError("Instagram richiede login/verifica: completa la verifica manualmente.")
                    facts = profile_facts(payload, handle)
                    if facts:
                        break
                if facts is None:
                    page.wait_for_timeout(1500)
            try:
                header = page.evaluate(HEADER_SCRIPT)
            except Exception:
                header = {}
    except BaseException as exc:
        metrics.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "error",
                       error_type=type(exc).__name__, error_message=redact(exc))
        folder = data / "reports"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"profile-{handle}.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        raise

    counts = header_counts(header.get("text"), header.get("titles") or [])
    facts = facts or dict(username=handle, source="header")
    metrics["source_biography"] = "payload" if facts.get("biography") else None
    # The visited profile states its biography only in the page description.
    meta = from_meta(header.get("meta"), handle)
    if not facts.get("biography") and meta.get("biography"):
        facts["biography"] = meta["biography"]
        metrics["source_biography"] = "meta_description"
    if not facts.get("full_name") and meta.get("full_name"):
        facts["full_name"] = meta["full_name"]
    if facts.get("follower_count") is None and counts.get("followers"):
        facts["follower_count"] = counts.get("followers_exact") or counts["followers"]
        metrics["source_counts"] = "header_exact" if counts.get("followers_exact") else "header_rounded"
    else:
        metrics["source_counts"] = "payload" if facts.get("follower_count") else None
    if facts.get("following_count") is None and counts.get("following"):
        facts["following_count"] = counts["following"]
    if facts.get("media_count") is None and counts.get("posts"):
        facts["media_count"] = counts["posts"]
    facts["source"] = f"biography={metrics['source_biography']}; counts={metrics['source_counts']}"

    store = Store(data / "comments.sqlite3")
    store.save_profile(facts)
    store.close()

    metrics.update(status="saved", follower_count=facts.get("follower_count"),
                   following_count=facts.get("following_count"), media_count=facts.get("media_count"),
                   biography_chars=len(facts.get("biography") or ""),
                   full_name_present=bool(facts.get("full_name")), is_private=facts.get("is_private"))
    folder = data / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"profile-{handle}.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    return facts
