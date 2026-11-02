"""Profile and media facts. Every fact records where it came from, payload or rendered header."""
import json
import re

from .normalize import integer, timestamp

# The header is the only place today's web states follower and following counts.
COUNTS = re.compile(r"([\d.,]+\s*[KMB]?)\s+(posts?|followers?|following|post|follower|seguiti|seguendo)", re.I)
LABELS = {"post": "posts", "posts": "posts", "follower": "followers", "followers": "followers",
          "following": "following", "seguiti": "following", "seguendo": "following"}
EXACT = re.compile(r"^[\d.,]+$")
# The visited profile publishes its biography only in the page meta tag; its counts there are cached.
META_BIO = re.compile(r"on Instagram:\s*[\"“](.*)[\"”]\s*$", re.S)
META_NAME = re.compile(r"-\s*(.+?)\s*\(@([A-Za-z0-9_.]+)\)")


def number(token):
    """1,562 -> 1562; 180K -> 180000; 1.7M -> 1700000."""
    token = token.strip().upper().replace(" ", "")
    scale = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(token[-1:] if token else "")
    if scale:
        try:
            return int(float(token[:-1].replace(",", "")) * scale)
        except ValueError:
            return None
    try:
        return int(token.replace(",", "").replace(".", ""))
    except ValueError:
        return None


def walk_dicts(payload, depth_limit=22, string_limit=1_000_000, node_budget=400_000, parse_budget=400):
    """Every dict in the payload, descending into JSON serialised inside a string.

    Instagram nests serialised payloads several levels deep, so both the number of visited
    nodes and the number of nested parses are bounded: an unbounded walk can hang.
    """
    stack = [(payload, 0)]
    nodes = parses = 0
    while stack and nodes < node_budget:
        obj, depth = stack.pop()
        if depth > depth_limit:
            continue
        if isinstance(obj, dict):
            nodes += 1
            yield obj
            for value in obj.values():
                if isinstance(value, (dict, list)):
                    stack.append((value, depth + 1))
                elif (isinstance(value, str) and parses < parse_budget
                      and 2 < len(value) < string_limit and value[0] in "{["):
                    parses += 1
                    try:
                        stack.append((json.loads(value), depth + 1))
                    except (ValueError, TypeError):
                        pass
        elif isinstance(obj, list):
            nodes += 1
            for item in obj:
                stack.append((item, depth + 1))


def media_facts(payload, code):
    """Caption and counters of the media, read from the node that names our shortcode."""
    for node in walk_dicts(payload):
        if node.get("code") != code or "caption" not in node or "comment_count" not in node:
            continue
        caption = node.get("caption")
        text = caption.get("text") if isinstance(caption, dict) else caption if isinstance(caption, str) else None
        author = node.get("user") if isinstance(node.get("user"), dict) else {}
        return dict(
            shortcode=code,
            media_id=str(node.get("pk")) if node.get("pk") is not None else None,
            full_id=node.get("id"),
            caption=text,
            caption_created_at=timestamp(caption.get("created_at")) if isinstance(caption, dict) else None,
            # comment_count sums Instagram and the cross posted Facebook copy; only the
            # Instagram share is reachable from here, so keep both and let callers subtract.
            comment_count=integer(node.get("comment_count")),
            fb_comment_count=integer(node.get("fb_comment_count")),
            like_count=integer(node.get("like_count")),
            fb_like_count=integer(node.get("fb_like_count")),
            taken_at=timestamp(node.get("taken_at")),
            owner_username=author.get("username"),
            owner_full_name=author.get("full_name"),
            owner_is_verified=author.get("is_verified"),
            source="payload:xdt_api__v1__media__shortcode__web_info",
        )
    return None


def instagram_comment_count(facts):
    """The comments actually reachable here: the declared total minus the Facebook share."""
    if not facts:
        return None
    total, fb = facts.get("comment_count"), facts.get("fb_comment_count")
    from .policy import reachable_count
    return reachable_count(total, fb)


def profile_facts(payload, handle):
    """Biography and identity of the profile, when a payload states them."""
    for node in walk_dicts(payload):
        if str(node.get("username", "")).lower() != handle or "biography" not in node:
            continue
        followers = integer(node.get("follower_count"))
        if followers is None:
            followers = integer((node.get("edge_followed_by") or {}).get("count"))
        following = integer(node.get("following_count"))
        if following is None:
            following = integer((node.get("edge_follow") or {}).get("count"))
        media = integer(node.get("media_count"))
        if media is None:
            media = integer((node.get("edge_owner_to_timeline_media") or {}).get("count"))
        return dict(username=handle, full_name=node.get("full_name"), biography=node.get("biography"),
                    user_id=str(node.get("id") or node.get("pk") or "") or None,
                    is_private=node.get("is_private"), is_verified=node.get("is_verified"),
                    external_url=node.get("external_url"), follower_count=followers,
                    following_count=following, media_count=media, source="payload")
    return None


def header_counts(text, titles=()):
    """Counts as the profile header renders them; a title attribute gives the exact follower number."""
    found = {}
    for token, label in COUNTS.findall(text or ""):
        key = LABELS.get(label.lower())
        value = number(token)
        if key and value is not None and key not in found:
            found[key] = value
    exact = [number(t) for t in titles if EXACT.fullmatch(str(t).strip())]
    exact = [n for n in exact if n is not None]
    approx = found.get("followers")
    if approx:
        # A rounded 180K next to a title of 180,238 is the same number stated twice.
        close = [n for n in exact if abs(n - approx) <= max(1000, approx * 0.05)]
        if close:
            found["followers_exact"] = close[0]
    return found


def from_meta(meta, handle):
    """Biography and full name from the page description, checked against the handle."""
    if not meta or f"@{handle}".lower() not in meta.lower():
        return {}
    out = {}
    name = META_NAME.search(meta)
    if name and name.group(2).lower() == handle:
        out["full_name"] = name.group(1).strip()
    bio = META_BIO.search(meta.strip())
    if bio:
        out["biography"] = bio.group(1).strip()
    return out
