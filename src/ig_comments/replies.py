"""Traverse known reply-bearing comments using a live-observed child-query template."""
import json
import time
from .graph import seed_from, signature, resume_state
from .normalize import CHILD_CONNECTION
from .facts import walk_dicts

CHILD_QUERY = "PolarisPostChildCommentsQuery"


class ReplyError(RuntimeError):
    pass


def reply_seed_from(request, media):
    seed = seed_from(request, media, CHILD_QUERY)
    if seed is None:
        return None
    variables = json.loads(seed["fields"]["variables"])
    parent = variables.get("parent_comment_id")
    if not isinstance(parent, (str, int)) or not str(parent).isdigit():
        return None
    seed["parent"] = str(parent)
    return seed


def for_parent(seed, parent):
    """Parent IDs come only from stored comments for this media; caller validates."""
    bound = dict(seed, fields=dict(seed["fields"]), parent=str(parent))
    variables = json.loads(bound["fields"]["variables"])
    variables["parent_comment_id"] = str(parent)
    bound["fields"]["variables"] = json.dumps(variables, separators=(",", ":"))
    return bound


def child_state(payload):
    for obj in walk_dicts(payload):
        connection = obj.get(CHILD_CONNECTION)
        if not isinstance(connection, dict):
            continue
        if not isinstance(connection.get("edges"), list):
            raise ReplyError("unsupported_reply_response")
        page = connection.get("page_info") or {}
        if page.get("has_next_page") is False:
            return dict(cursor=page.get("end_cursor"), exhausted=True)
        if page.get("has_next_page") is True and isinstance(page.get("end_cursor"), str) and page["end_cursor"]:
            return dict(cursor=page["end_cursor"], exhausted=False)
    raise ReplyError("unsupported_reply_response")


class ReplyPager:
    def __init__(self, store, media, resume=False):
        self.store, self.media, self.resume = store, media, resume
        self.seed = None
        self.states = {}
        self.attempted = set()
        self.pending = None
        self.pending_at = None
        self.resumed = set()

    def stream(self, parent):
        return "graphql-replies:" + str(parent)

    def load(self, parent):
        if parent in self.states:
            return
        bound = for_parent(self.seed, parent)
        saved = resume_state(self.store.checkpoint(self.media, self.stream(parent)), bound) if self.resume else None
        self.states[parent] = saved
        if saved is not None:
            self.resumed.add(parent)

    def observe(self, seed, payload, rows):
        parent = seed["parent"]
        if not self.store.has_comment(self.media, parent):
            raise ReplyError("reply_parent_not_collected")
        fresh = child_state(payload)
        if self.seed is None:
            self.seed = seed
        first = parent not in self.states
        self.load(parent)
        # A UI bootstrap must not rewind a compatible saved cursor.
        state = self.states[parent] if first and parent in self.resumed else fresh
        self.states[parent] = state
        self.store.save(rows, self.media, self.stream(parent), dict(state, signature=signature(for_parent(seed, parent))))
        if self.pending and self.pending[0] == parent:
            self.pending = None
            self.pending_at = None

    def next_job(self):
        if self.pending:
            if time.monotonic() - self.pending_at > 35:
                raise ReplyError("reply_response_timeout")
            return None
        if self.seed is None:
            return None
        for parent in self.store.reply_parents(self.media):
            self.load(parent)
            state = self.states[parent]
            if state and state.get("exhausted"):
                continue
            cursor = state.get("cursor") if state else None
            if (parent, cursor) in self.attempted:
                raise ReplyError("repeated_reply_cursor")
            return for_parent(self.seed, parent), cursor
        return None

    def sent(self, seed, cursor):
        self.pending = (seed["parent"], cursor)
        self.pending_at = time.monotonic()
        self.attempted.add(self.pending)

    def stats(self):
        parents = self.store.reply_parents(self.media)
        completed = sum(bool(self.states.get(p) and self.states[p].get("exhausted")) for p in parents)
        return dict(known_threads=len(parents), exhausted_threads=completed,
                    pending_threads=len(parents)-completed, resumed_threads=len(self.resumed))
