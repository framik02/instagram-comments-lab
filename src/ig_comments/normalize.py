"""Explicit response shapes. Unknown objects are never guessed to be comments."""
from datetime import datetime, timezone
from .models import Comment, utcnow


def integer(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def timestamp(value):
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def one(node, code, media, parent=None):
    if not isinstance(node, dict):
        return None
    cid = node.get("pk", node.get("id"))
    if cid is None or not isinstance(node.get("text"), str):
        return None
    author = node.get("user") or node.get("owner") or {}
    if not isinstance(author, dict):
        author = {}
    aid = author.get("pk", author.get("id"))
    likes = node.get("comment_like_count", node.get("like_count"))
    if likes is None:
        likes = (node.get("edge_liked_by") or {}).get("count")
    parent = node.get("parent_comment_id") or parent
    return Comment(str(cid), code, media, author.get("username"),
                   str(aid) if aid is not None else None, node["text"],
                   timestamp(node.get("created_at", node.get("created_at_utc"))),
                   integer(likes), str(parent) if parent else None,
                   integer(node.get("child_comment_count", (node.get("edge_threaded_comments") or {}).get("count"))), utcnow())


COMMENTS_CONNECTION = "xdt_api__v1__media__media_id__comments__connection"
CHILD_CONNECTION = "xdt_api__v1__media__media_id__comments__parent_comment_id__child_comments__connection"
PAGE_CONNECTIONS = (COMMENTS_CONNECTION, CHILD_CONNECTION)


def normalize(payload, code, media, trusted_rest=False, trusted_page=False, trusted_parent=None):
    comments, cursors, counts = {}, [], []

    def add(node, parent=None):
        c = one(node, code, media, parent)
        if not c:
            return
        comments[c.comment_id] = c
        for child in node.get("preview_child_comments", []) or []:
            add(child, c.comment_id)
        for edge in (node.get("edge_threaded_comments") or {}).get("edges", []):
            add(edge.get("node"), c.comment_id)

    if trusted_rest and isinstance(payload, dict):
        for node in payload.get("comments", []) or []:
            add(node)
        if integer(payload.get("comment_count")) is not None:
            counts.append(integer(payload["comment_count"]))
        for key in ("next_min_id", "next_max_id"):
            if payload.get(key) is not None:
                cursors.append({"kind": "rest", "key": key, "value": str(payload[key])})

    def bootstrap(obj):
        """The page bootstrap carries no media identity; the caller vouches for the open URL."""
        if isinstance(obj, list):
            for item in obj:
                bootstrap(item)
        elif isinstance(obj, dict):
            for name in PAGE_CONNECTIONS:
                connection = obj.get(name)
                if not isinstance(connection, dict):
                    continue
                for edge in connection.get("edges") or []:
                    if isinstance(edge, dict):
                        # Reply nodes carry parent_comment_id, so the thread is explicit in the data.
                        add(edge.get("node"), trusted_parent if name == CHILD_CONNECTION else None)
                page = connection.get("page_info") or {}
                if page.get("end_cursor") or page.get("has_next_page") is False:
                    cursors.append({"kind": name, "value": str(page["end_cursor"]) if page.get("end_cursor") else None,
                                    "has_next_page": page.get("has_next_page")})
            for value in obj.values():
                if isinstance(value, (dict, list)):
                    bootstrap(value)

    if trusted_page:
        bootstrap(payload)

    def walk(obj, associated=False):
        if isinstance(obj, list):
            for item in obj:
                walk(item, associated)
        elif isinstance(obj, dict):
            ident = obj.get("pk", obj.get("id"))
            own = obj.get("shortcode") == code or (ident is not None and str(ident).split("_")[0] == media)
            # A media container with another shortcode must reset attribution.
            associated = own or (associated and "shortcode" not in obj)
            if associated:
                for key in ("edge_media_to_parent_comment", "edge_media_to_comment"):
                    connection = obj.get(key)
                    if not isinstance(connection, dict):
                        continue
                    for edge in connection.get("edges", []):
                        add(edge.get("node"))
                    count = integer(connection.get("count"))
                    if count is not None:
                        counts.append(count)
                    page = connection.get("page_info") or {}
                    if page.get("end_cursor"):
                        cursors.append({"kind": key, "value": str(page["end_cursor"]), "has_next_page": page.get("has_next_page")})
            for value in obj.values():
                if isinstance(value, (dict, list)):
                    walk(value, associated)

    walk(payload)
    return list(comments.values()), cursors, max(counts) if counts else None
