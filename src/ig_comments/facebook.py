"""Facebook: lettura delle risposte GraphQL osservate. Funzioni pure, nessun browser.

Le forme sono quelle viste il 5-6 ottobre 2026 (diario privato del progetto). Un oggetto che non ha la
forma attesa non viene indovinato come commento.
"""
import base64
import json
import re
from datetime import datetime, timezone

from .models import Comment, utcnow

TOP_QUERIES = ("CommentListComponentsRootQuery", "CommentsListComponentsPaginationQuery")
PAGINATION = "CommentsListComponentsPaginationQuery"
DEPTH1 = "Depth1CommentsListPaginationQuery"
DEPTH2 = "Depth2CommentsListPaginationQuery"
COMMENT_QUERIES = TOP_QUERIES + (DEPTH1, DEPTH2)
# Il cursore che ogni query accetta, osservato nelle variabili.
CURSOR_FIELD = {PAGINATION: "commentsAfterCursor", DEPTH1: "repliesAfterCursor", DEPTH2: "subRepliesAfterCursor"}

FEEDBACK = re.compile(r'"comments":\{"total_count":(\d+)\}\},"cross_universe_feedback_info":\{[^{}]*\},'
                      r'"id":"([A-Za-z0-9+/=]+)"')


def lines_of(text):
    """Facebook risponde spesso con più oggetti JSON, uno per riga, a volte col prefisso for (;;);."""
    text = (text or "").lstrip()
    if text.startswith("for (;;);"):
        text = text[len("for (;;);"):]
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def html_blocks(html):
    """I blocchi JSON che la pagina porta già dentro l'HTML."""
    out = []
    for block in re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', html or "", re.S):
        if '"Comment"' in block or "feedback" in block:
            try:
                out.append(json.loads(block))
            except ValueError:
                pass
    return out


def b64(value):
    try:
        return base64.b64decode(str(value) + "==").decode()
    except Exception:
        return ""


def feed_posts(text):
    """{id post: commenti dichiarati} dai blocchi feedback, ovunque compaiano."""
    out = {}
    for n, encoded in FEEDBACK.findall(text or ""):
        decoded = b64(encoded)
        if decoded.startswith("feedback:") and decoded[9:].isdigit():
            out[decoded[9:]] = int(n)
    return out


def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)


def integer(value):
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def stamp(value):
    try:
        return datetime.fromtimestamp(int(value), timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def split_comment_id(encoded):
    """comment:<post>_<commento> in base64 -> (post, commento)."""
    decoded = b64(encoded)
    if not decoded.startswith("comment:") or "_" not in decoded:
        return None, None
    post, cid = decoded[8:].split("_", 1)
    return post, cid


def comments(objs, post_id):
    """Commenti del post richiesto. Ritorna (righe, espansioni, scartati).

    espansioni: {comment_id: {feedback, token, depth, replies}} per chi ha risposte da chiedere.
    Un commento che dichiara un altro post viene scartato: l'attribuzione si verifica, non si presume.
    """
    rows, expand, dropped = {}, {}, 0
    for obj in objs:
        for node in walk(obj):
            if node.get("__typename") != "Comment" or not isinstance((node.get("body") or {}).get("text"), str):
                continue
            post, cid = split_comment_id(node.get("id"))
            cid = str(node.get("legacy_fbid") or cid or "")
            if not cid.isdigit():
                continue
            if post != str(post_id):
                dropped += 1
                continue
            depth = node.get("depth")
            parent = None
            if depth:
                _, parent = split_comment_id((node.get("comment_direct_parent") or {}).get("id"))
            author = node.get("author") or {}
            feedback = node.get("feedback") or {}
            reactors = feedback.get("reactors") or {}
            replies = integer((feedback.get("replies_fields") or {}).get("total_count"))
            rows[cid] = Comment(cid, str(post_id), str(post_id), author.get("name"),
                                str(author["id"]) if author.get("id") else None, node["body"]["text"],
                                stamp(node.get("created_time")),
                                integer(reactors.get("count")) if reactors.get("count") is not None
                                else integer(reactors.get("count_reduced")),
                                parent, replies, utcnow())
            token = (feedback.get("expansion_info") or {}).get("expansion_token")
            if replies and feedback.get("id") and token:
                expand[cid] = {"feedback": feedback["id"], "token": token, "depth": depth or 0, "replies": replies}
    return list(rows.values()), expand, dropped


def top_page_info(objs):
    """page_info della lista dei commenti di primo livello, se c'è."""
    for obj in objs:
        for node in walk(obj):
            inst = node.get("comment_rendering_instance_for_feed_location")
            if isinstance(inst, dict):
                info = (inst.get("comments") or {}).get("page_info")
                if isinstance(info, dict):
                    return info
    return None


def replies_page_info(objs):
    """page_info della lista di risposte chiesta (node.replies_connection)."""
    for obj in objs:
        node = (obj.get("data") or {}).get("node") if isinstance(obj, dict) else None
        if isinstance(node, dict):
            info = (node.get("replies_connection") or {}).get("page_info")
            if isinstance(info, dict):
                return info
    return None


def errors(objs):
    return [o.get("errors") for o in objs if isinstance(o, dict) and o.get("errors")]


def stories(objs):
    """Post del feed di una pagina: {post_id: {created, comments, text, url}}."""
    out = {}
    for obj in objs:
        for node in walk(obj):
            if node.get("__typename") != "Story" or not str(node.get("post_id") or "").isdigit():
                continue
            pid = str(node["post_id"])
            if pid in out:
                continue
            raw = json.dumps(node, separators=(",", ":"), ensure_ascii=False)
            # Una storia condivisa contiene anche la data dell'originale: la propria è la più recente.
            times = [int(t) for t in re.findall(r'"creation_time":\s*(\d{9,10})', raw)]
            counts = feed_posts(raw)
            texts = [n["message"]["text"] for n in walk(node)
                     if isinstance(n.get("message"), dict) and isinstance(n["message"].get("text"), str)]
            urls = re.findall(r'"url":\s*"(https://www\.facebook\.com/[^"]+/posts/[^"]+)"', raw)
            out[pid] = {"created": max(times) if times else None, "comments": counts.get(pid),
                        "text": texts[0] if texts else None, "url": urls[0] if urls else None}
    return out


def with_variables(seed, **changes):
    """Il corpo osservato, con le sole variabili indicate cambiate."""
    fields = dict(seed["fields"])
    variables = json.loads(fields["variables"])
    variables.update(changes)
    fields["variables"] = json.dumps(variables, separators=(",", ":"))
    return fields
