"""Replay of an observed comments query.

The page stops asking for more after roughly eighty comments even while the server keeps
answering `has_next_page: true`. This module repeats the request the browser itself made,
changing nothing but the cursor the server handed back. No endpoint is invented, no document
id is guessed, no header is forged: every field comes from a request observed on the wire.
"""
import json
import hashlib
from urllib.parse import parse_qsl, urlencode, urlparse

# Sent as observed. Cookies and length belong to the request context, not to us.
REPLAY_HEADERS = {"accept", "accept-language", "content-type", "origin", "referer", "user-agent",
                  "x-asbd-id", "x-csrftoken", "x-fb-friendly-name", "x-fb-lsd", "x-ig-app-id",
                  "x-ig-max-touch-points"}
FRIENDLY_NAME = "PolarisPostCommentsPaginationQuery"


def seed_from(request, media, friendly_name=FRIENDLY_NAME):
    """Keep an observed comments query, only if it is the one asking for our media."""
    url = urlparse(request.url)
    if (request.method != "POST" or url.scheme != "https" or
            url.hostname not in {"instagram.com", "www.instagram.com"} or
            url.path not in {"/api/graphql", "/graphql/query"} or url.port not in {None, 443}):
        return None
    body = request.post_data or ""
    if not body:
        return None
    fields = dict(parse_qsl(body, keep_blank_values=True))
    if "variables" not in fields or "doc_id" not in fields or fields.get("fb_api_req_friendly_name") != friendly_name:
        return None
    try:
        variables = json.loads(fields["variables"])
    except (ValueError, TypeError):
        return None
    if (not isinstance(variables, dict) or "after" not in variables or
            str(variables.get("media_id")) != str(media) or
            variables.get("before") is not None or variables.get("last") is not None):
        return None
    headers = {k: v for k, v in request.all_headers().items() if k.lower() in REPLAY_HEADERS}
    return {"url": request.url, "fields": fields, "headers": headers,
            "friendly_name": fields.get("fb_api_req_friendly_name"), "doc_id": fields.get("doc_id")}


def body_with_cursor(seed, cursor):
    """The same body, with the server's own cursor in place of the previous one."""
    fields = dict(seed["fields"])
    variables = json.loads(fields["variables"])
    variables["after"] = cursor
    fields["variables"] = json.dumps(variables, separators=(",", ":"))
    return urlencode(fields)


def signature(seed):
    """Scope a checkpoint to the observed query/order/size; never persist tokens."""
    variables = json.loads(seed["fields"]["variables"])
    variables.pop("after", None)
    raw = json.dumps([seed["url"].split("?")[0], seed["fields"]["doc_id"], variables], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def resume_state(saved, seed):
    if not isinstance(saved, dict) or saved.get("signature") != signature(seed):
        return None
    if saved.get("exhausted") is True or isinstance(saved.get("cursor"), str):
        return {"cursor": saved.get("cursor"), "exhausted": saved.get("exhausted") is True}
    return None


def page_state(cursors):
    """The comments cursor out of what normalize() collected, or None when there is no next page."""
    for cursor in cursors or []:
        kind = str(cursor.get("kind", ""))
        if "comments__connection" not in kind or "child_comments" in kind:
            continue
        if cursor.get("has_next_page") is False:
            return {"cursor": cursor.get("value"), "exhausted": True}
        if cursor.get("value"):
            return {"cursor": str(cursor["value"]), "exhausted": False}
    return None


# Asking from inside the page keeps the browser in charge of cookies, origin and sec-fetch
# headers. The same request rebuilt from outside is rejected with error 1357054.
IN_PAGE_FETCH = """
async ({url, body, headers}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(url, {method: 'POST', body: body, headers: headers,
      credentials: 'include', mode: 'same-origin', redirect: 'error', signal: controller.signal});
    await response.text();
    return response.status;
  } finally { clearTimeout(timer); }
}
"""


def replay_headers(seed):
    """Only the x- headers the page itself sets; the browser adds the rest."""
    headers = {k: v for k, v in seed["headers"].items() if k.lower().startswith("x-")}
    headers["content-type"] = "application/x-www-form-urlencoded"
    return headers


EXPAND_REPLIES = """
() => {
  const wanted = /^View all \\d+ repl|^Visualizza.*rispost/i;
  for (const el of document.querySelectorAll('span, div')) {
    if (el.children.length === 0 && wanted.test((el.innerText || '').trim())) {
      el.scrollIntoView({block: 'center'});
      el.click();
      return (el.innerText || '').trim();
    }
  }
  return null;
}
"""


def parse_body(text):
    """Meta guards some responses with an anti hijacking prefix before the JSON."""
    if not text:
        return None
    text = text.lstrip()
    if text.startswith("for (;;);"):
        text = text[len("for (;;);"):].lstrip()
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None
