import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ig_comments.models import target_url
from ig_comments.normalize import normalize
from ig_comments.pagination import next_state, rest_stream, with_cursor
from ig_comments.storage import Store
from ig_comments.collector import collect, Options


def payload(cid="1", **extra):
    return dict(comments=[dict(pk=cid, text="ciao 👋", created_at=1700000000,
                              user={"pk": "u1", "username": "test"}, comment_like_count=2)], **extra)


class CoreTests(unittest.TestCase):
    def test_target_validation(self):
        self.assertEqual(target_url("https://www.instagram.com/reel/B/?x=tracking")[2], "1")
        for u in ["https://evil.test/p/B/", "http://instagram.com/p/B/", "https://www.instagram.com.evil/p/B/", "https://instagram.com/direct/inbox/"]:
            with self.assertRaises(ValueError):
                target_url(u)

    def test_normalization_replies(self):
        p = payload()
        p["comments"][0]["preview_child_comments"] = [{"pk": "2", "text": "risposta"}]
        rows, _, _ = normalize(p, "B", "1", True)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1].parent_comment_id, "1")
        self.assertEqual(rows[0].author_id, "u1")
        self.assertTrue(rows[0].timestamp.endswith("+00:00"))

    def test_graphql_attribution(self):
        connection = {"count": 3, "edges": [{"node": {"id": "5", "text": "ok"}}], "page_info": {"end_cursor": "abc", "has_next_page": True}}
        p = {"data": {"shortcode_media": {"shortcode": "B", "edge_media_to_parent_comment": connection}}}
        rows, cursors, count = normalize(p, "B", "1")
        self.assertEqual((len(rows), count), (1, 3))
        self.assertEqual(cursors[0]["value"], "abc")
        self.assertEqual(normalize(p, "C", "2")[0], [])
        self.assertEqual(normalize({"text": "caption", "id": "1"}, "B", "1")[0], [])

    def test_dedup_checkpoint_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "db.sqlite3"
            db = Store(path)
            rows = normalize(payload(), "B", "1", True)[0]
            for _ in range(2):
                db.save(rows, "1", "s", {"cursor": "two"})
            db.close()
            db = Store(path)
            self.assertEqual(db.count("1"), 1)
            self.assertEqual(db.checkpoint("1", "s")["cursor"], "two")
            db.close()

    def test_cursor_guardrails(self):
        u = "https://www.instagram.com/api/v1/media/1/comments/?min_id=old&sort_order=popular"
        self.assertIsNotNone(rest_stream(u, "GET", "1"))
        self.assertIsNone(rest_stream(u, "POST", "1"))
        self.assertIsNone(rest_stream(u, "GET", "2"))
        self.assertIsNone(rest_stream(u.replace("www.instagram.com", "evil.test"), "GET", "1"))
        s = next_state(payload(next_min_id="a+b/=", has_more_comments=True))
        self.assertIn("min_id=a%2Bb%2F%3D", with_cursor(u, s))
        self.assertNotIn("old", with_cursor(u, s))
        self.assertIsNone(next_state(payload(next_min_id="x", next_max_id="y")))
        self.assertTrue(next_state(payload(has_more_comments=False))["exhausted"])


URL = "https://www.instagram.com/api/v1/media/1/comments/"


class Response:
    def __init__(self, p, status=200):
        self.url, self.status = URL, status
        self.headers = {"content-type": "application/json"}
        self.request = self
        self.method = "GET"
        self.p = p
    def all_headers(self):
        return {"x-csrftoken": "SECRET_TOKEN", "cookie": "SECRET_COOKIE"}
    def body(self):
        return json.dumps(self.p).encode()
    def dispose(self):
        pass


class FakeBrowser:
    def __init__(self, initial, replies):
        self.initial, self.replies, self.calls = initial, list(replies), []
        self.request = self
        self.url = "https://www.instagram.com/p/B/"
    def set_default_timeout(self, x): pass
    def new_page(self): return self
    def on(self, event, callback): self.callback = callback
    def goto(self, *a, **kw):
        for r in self.initial: self.callback(r)
    def is_closed(self): return False
    def remove_listener(self, *a): pass
    def wait_for_timeout(self, x): pass
    def get(self, url, **kwargs):
        self.calls.append(url)
        return self.replies.pop(0)


class CollectorTests(unittest.TestCase):
    def run_fake(self, browser, root, target=2, resume=False):
        with patch("ig_comments.collector.open_browser", return_value=contextlib.nullcontext(browser)), contextlib.redirect_stdout(io.StringIO()):
            return collect(Options("https://www.instagram.com/p/B/", "chromium", root / "profiles", root,
                                   target=target, seconds=2, pace=0, paginate=True, resume=resume))

    def test_pagination_and_redacted_logs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            b = FakeBrowser([Response(payload(next_min_id="next", has_more_comments=True))], [Response(payload("2", has_more_comments=False))])
            m = self.run_fake(b, root)
            self.assertEqual(m["stop_reason"], "target_reached")
            self.assertEqual(m["new_unique_comments"], 2)
            self.assertEqual(m["collector_requests"], 1)
            logs = ''.join(p.read_text() for p in (root / "reports").glob("*"))
            self.assertNotIn("SECRET", logs)
            self.assertNotIn("ciao", logs)

    def test_stop_on_status(self):
        for status in [401, 403, 429]:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as d:
                b = FakeBrowser([Response({}, status)], [])
                m = self.run_fake(b, Path(d))
                self.assertEqual(m["stop_reason"], f"http_{status}")
                self.assertEqual(b.calls, [])

    def test_challenge_stops(self):
        with tempfile.TemporaryDirectory() as d:
            b = FakeBrowser([Response({"message": "challenge_required"})], [])
            self.assertEqual(self.run_fake(b, Path(d))["stop_reason"], "challenge")
            self.assertEqual(b.calls, [])

    def test_resume_uses_saved_cursor(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            db = Store(root / "comments.sqlite3")
            db.save([], "1", "/api/v1/media/1/comments/", {"param": "min_id", "cursor": "saved", "exhausted": False})
            db.close()
            b = FakeBrowser([Response(payload(next_min_id="first"))], [Response(payload("2", has_more_comments=False))])
            self.run_fake(b, root, resume=True)
            self.assertIn("min_id=saved", b.calls[0])

    def test_repeated_cursor_stops(self):
        with tempfile.TemporaryDirectory() as d:
            b = FakeBrowser([Response(payload(next_min_id="same"))], [Response(payload("2", next_min_id="same"))])
            self.assertEqual(self.run_fake(b, Path(d), target=10)["stop_reason"], "repeated_cursor")
            self.assertEqual(len(b.calls), 1)

    def test_request_budget(self):
        with tempfile.TemporaryDirectory() as d:
            b = FakeBrowser([Response(payload(next_min_id="next"))], [])
            with patch("ig_comments.collector.open_browser", return_value=contextlib.nullcontext(b)), contextlib.redirect_stdout(io.StringIO()):
                m = collect(Options("https://www.instagram.com/p/B/", "chromium", Path(d), Path(d), max_requests=1, pace=0, paginate=True))
            self.assertEqual(m["stop_reason"], "request_budget")
            self.assertEqual(b.calls, [])


if __name__ == "__main__":
    unittest.main()
