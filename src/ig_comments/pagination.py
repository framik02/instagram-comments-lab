"""Only replay a GET comments endpoint actually observed for the chosen media."""
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
import re


def jsonish(content_type):
    """Instagram answers /api/graphql with text/javascript; the body is still JSON."""
    content_type = (content_type or "").lower()
    return "json" in content_type or "javascript" in content_type


def relevant(url):
    u = urlparse(url)
    return u.scheme == "https" and u.hostname in {"www.instagram.com", "instagram.com", "i.instagram.com"} and (u.path.startswith("/api/") or "graphql" in u.path)


def rest_stream(url, method, media):
    u = urlparse(url)
    if relevant(url) and method == "GET" and re.fullmatch(rf"/api/v1/media/{re.escape(media)}/comments/", u.path):
        return u.path
    return None


def next_state(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("comments"), list):
        return None
    if payload.get("has_more_comments") is False:
        return {"exhausted": True}
    candidates = [("min_id", payload.get("next_min_id")), ("max_id", payload.get("next_max_id"))]
    present = [(k, str(v)) for k, v in candidates if v is not None and str(v)]
    # Ambiguous direction is deliberately unsupported.
    if len(present) != 1:
        return None
    return {"param": present[0][0], "cursor": present[0][1], "exhausted": False}


def with_cursor(url, state):
    if state.get("param") not in {"min_id", "max_id"} or not isinstance(state.get("cursor"), str):
        raise ValueError("Checkpoint non compatibile")
    u = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k not in {"min_id", "max_id"}]
    query.append((state["param"], state["cursor"]))
    return urlunparse(u._replace(query=urlencode(query)))
