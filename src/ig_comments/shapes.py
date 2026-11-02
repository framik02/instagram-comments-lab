"""Where a payload keeps its lists, by key name only. Never records values or comment text."""


def comment_like(node):
    return isinstance(node, dict) and isinstance(node.get("text"), str) and (node.get("pk") is not None or node.get("id") is not None)


def connections(payload, limit=60, depth_limit=14):
    """Key names that hold a connection or a comment-like list, to teach the parser a new shape."""
    names = set()

    def edges_of(value):
        edges = value.get("edges")
        return edges if isinstance(edges, list) else []

    def visit(obj, depth=0):
        if len(names) >= limit or depth > depth_limit:
            return
        if isinstance(obj, dict):
            for key, value in obj.items():
                if isinstance(value, dict) and {"edges", "nodes", "items", "page_info"} & value.keys():
                    carries = any(comment_like(edge.get("node")) for edge in edges_of(value) if isinstance(edge, dict))
                    carries = carries or any(comment_like(node) for node in (value.get("nodes") or value.get("items") or [])[:5] if isinstance(node, dict))
                    names.add(f"{key}[connection:comments]" if carries else f"{key}[connection]")
                elif isinstance(value, list) and any(comment_like(item) for item in value[:5]):
                    names.add(f"{key}[comments]")
                visit(value, depth + 1)
        elif isinstance(obj, list):
            for item in obj[:20]:
                visit(item, depth + 1)

    visit(payload)
    return sorted(names)


def outline(payload, limit=8, depth_limit=14):
    """Dotted path of every comment-carrying connection, with the key names of one node."""
    found = []

    def note(path, value, scope):
        edges = value.get("edges") if isinstance(value.get("edges"), list) else []
        node = next((e.get("node") for e in edges if isinstance(e, dict) and comment_like(e.get("node"))), None)
        if node is None:
            pool = value.get("nodes") or value.get("items") or []
            node = next((n for n in pool if comment_like(n)), None)
        if node is None:
            return
        entry = dict(path=path, scope_keys=sorted(scope)[:20], connection_keys=sorted(value)[:20],
                     node_keys=sorted(node)[:40], page_info_keys=sorted(value.get("page_info") or {})[:20])
        author = node.get("user") or node.get("owner")
        if isinstance(author, dict):
            entry["author_keys"] = sorted(author)[:20]
        found.append(entry)

    def visit(obj, path="", depth=0):
        if len(found) >= limit or depth > depth_limit:
            return
        if isinstance(obj, dict):
            for key, value in obj.items():
                child = f"{path}.{key}" if path else key
                if isinstance(value, dict) and {"edges", "nodes", "items"} & value.keys():
                    note(child, value, obj)
                if isinstance(value, (dict, list)):
                    visit(value, child, depth + 1)
        elif isinstance(obj, list):
            for index, item in enumerate(obj[:20]):
                visit(item, f"{path}[]", depth + 1)

    visit(payload)
    return found


def carries_media(payload, code, media, depth_limit=16):
    """True when the payload identifies the media we asked for: shortcode or numeric id."""
    def visit(obj, depth=0):
        if depth > depth_limit:
            return False
        if isinstance(obj, dict):
            if obj.get("shortcode") == code or obj.get("code") == code:
                return True
            ident = obj.get("pk", obj.get("id"))
            if ident is not None and str(ident).split("_")[0] == media:
                return True
            return any(visit(v, depth + 1) for v in obj.values() if isinstance(v, (dict, list)))
        if isinstance(obj, list):
            return any(visit(item, depth + 1) for item in obj)
        return False

    return visit(payload)
