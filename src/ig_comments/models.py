from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from urllib.parse import urlparse
import re


def redact(text):
    """Error messages may embed URLs with tokens: keep the path, drop the query."""
    return re.sub(r"\?[^\s\"']*", "?...", str(text).replace("\n", " "))[:300]


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def target_url(value):
    u = urlparse(value)
    match = re.fullmatch(r"/(p|reel|tv)/([A-Za-z0-9_-]+)/?", u.path)
    if u.scheme != "https" or u.hostname not in {"instagram.com", "www.instagram.com"} or not match or u.port not in {None, 443} or u.username:
        raise ValueError("Serve un URL https://www.instagram.com/p/CODICE/ o /reel/CODICE/.")
    code = match[2]
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    media_id = 0
    for char in code:
        media_id = media_id * 64 + alphabet.index(char)
    return f"https://www.instagram.com/{match[1]}/{code}/", code, str(media_id)


@dataclass
class Comment:
    comment_id: str
    post_id: str
    media_id: str
    username: str | None
    author_id: str | None
    text: str
    timestamp: str | None
    like_count: int | None
    parent_comment_id: str | None
    reply_count: int | None
    scraped_at: str

    def record(self):
        return asdict(self)
