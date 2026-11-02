import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, parse_qsl

from ig_comments.collector import Options, collect
from ig_comments.graph import seed_from, signature, resume_state, page_state, parse_body
from ig_comments.normalize import normalize, COMMENTS_CONNECTION
from ig_comments.storage import Store
from test_core import FakeBrowser, Response, payload


class GraphResponse(Response):
    def __init__(self, data, **variables):
        super().__init__(data)
        self.url = "https://www.instagram.com/api/graphql"
        self.method = "POST"
        self.post_data = urlencode({"doc_id": "observed-123", "fb_api_req_friendly_name": "PolarisPostCommentsPaginationQuery",
                                    "variables": json.dumps(dict(media_id="1", after="ui-cursor", first=10, **variables))})


def graph_page(cid=None, cursor=None, more=False):
    nodes = [{"node": {"pk": cid, "text": "synthetic", "user": {"pk": "u"}}}] if cid else []
    return {"data": {COMMENTS_CONNECTION: {"edges": nodes, "page_info": {"end_cursor": cursor, "has_next_page": more}}}}


class GraphBrowser(FakeBrowser):
    def evaluate(self, script, args):
        self.calls.append(json.loads(dict(parse_qsl(args["body"]))["variables"]))
        self.callback(self.replies.pop(0))
        return 200


class GraphRecoveryTests(unittest.TestCase):
    def test_replay_allowlist(self):
        request = GraphResponse({})
        self.assertIsNotNone(seed_from(request, "1"))
        self.assertIsNone(seed_from(request, "2"))
        request.url = "https://other.example/api/graphql"
        self.assertIsNone(seed_from(request, "1"))
        request.url = "https://www.instagram.com/api/graphql"
        request.post_data = request.post_data.replace("PolarisPostCommentsPaginationQuery", "SomeMutation")
        self.assertIsNone(seed_from(request, "1"))

    def test_checkpoint_requires_same_query(self):
        seed = seed_from(GraphResponse({}), "1")
        saved = {"signature": signature(seed), "cursor": "saved", "exhausted": False}
        self.assertEqual(resume_state(saved, seed)["cursor"], "saved")
        changed = seed_from(GraphResponse({}, sort_order="recent"), "1")
        self.assertIsNone(resume_state(saved, changed))

    def test_empty_terminal_page(self):
        rows, cursors, _ = normalize(graph_page(), "B", "1", trusted_page=True)
        self.assertEqual(rows, [])
        self.assertTrue(page_state(cursors)["exhausted"])

    def test_antihijack_and_invalid_body(self):
        self.assertEqual(parse_body('for (;;);{"error":123}'), {"error": 123})
        self.assertIsNone(parse_body('<html>{"data": "not a JSON response"}</html>'))

    def run_graph(self, folder, browser, resume=False):
        with patch("ig_comments.collector.open_browser", return_value=contextlib.nullcontext(browser)), contextlib.redirect_stdout(io.StringIO()):
            return collect(Options("https://www.instagram.com/p/B/", "chromium", folder, folder,
                                   seconds=2, pace=0, replay_graph=True, resume=resume, target=100))

    def test_resume_and_empty_last_page_end_to_end(self):
        initial = GraphResponse(graph_page("1", "initial", True))
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            db = Store(folder / "comments.sqlite3")
            db.save([], "1", "graphql-pagination", {"cursor": "saved", "exhausted": False,
                                                    "signature": signature(seed_from(initial, "1"))})
            db.close()
            browser = GraphBrowser([initial], [GraphResponse(graph_page())])
            result = self.run_graph(folder, browser, resume=True)
            self.assertEqual(browser.calls[0]["after"], "saved")
            self.assertTrue(result["graphql_resume_used"])
            self.assertTrue(result["graph_top_level_exhausted"])
            self.assertEqual(result["stop_reason"], "observed_top_level_exhausted")
            db = Store(folder / "comments.sqlite3")
            self.assertTrue(db.checkpoint("1", "graphql-pagination")["exhausted"])
            self.assertEqual(db.count("1"), 1)
            db.close()

    def test_fresh_run_starts_from_first_page(self):
        with tempfile.TemporaryDirectory() as d:
            browser = GraphBrowser([GraphResponse(graph_page("1", "initial", True))], [GraphResponse(graph_page("2", None, False))])
            result = self.run_graph(Path(d), browser)
            self.assertIsNone(browser.calls[0]["after"])
            self.assertEqual(result["total_unique_comments"], 2)

    def test_replay_failure_records_the_message(self):
        # Il tipo dell'eccezione da solo non distingue un contesto morto da una pagina lenta.
        class BrokenBrowser(GraphBrowser):
            def evaluate(self, script, args):
                raise Exception("Execution context was destroyed https://www.instagram.com/api/graphql?token=SECRET")

        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            browser = BrokenBrowser([GraphResponse(graph_page("1", "initial", True))], [])
            result = self.run_graph(folder, browser)
            self.assertEqual(result["stop_reason"], "replay_error")
            self.assertIn("Execution context was destroyed", result["stop_detail"])
            self.assertNotIn("SECRET", result["stop_detail"])
            logs = "".join(f.read_text(encoding="utf-8") for f in (folder / "reports").glob("*.jsonl"))
            self.assertIn("Execution context was destroyed", logs)
            self.assertNotIn("SECRET", logs)

    def test_graphql_error_is_not_exhaustion(self):
        with tempfile.TemporaryDirectory() as d:
            browser = GraphBrowser([GraphResponse(graph_page("1", "initial", True))], [GraphResponse({"error": 123})])
            result = self.run_graph(Path(d), browser)
            self.assertEqual(result["stop_reason"], "graphql_error")
            self.assertFalse(result["graph_top_level_exhausted"])

    def test_ui_refresh_does_not_reopen_exhausted_chain(self):
        with tempfile.TemporaryDirectory() as d:
            browser = GraphBrowser([GraphResponse(graph_page("1", None, False)),
                                    GraphResponse(graph_page("2", "refreshed", True))], [])
            result = self.run_graph(Path(d), browser)
            self.assertEqual(browser.calls, [])
            self.assertTrue(result["graph_top_level_exhausted"])
            self.assertEqual(result["stop_reason"], "observed_top_level_exhausted")

    def test_known_reply_gap(self):
        with tempfile.TemporaryDirectory() as d:
            db = Store(Path(d) / "db.sqlite3")
            p = payload()
            p["comments"][0]["child_comment_count"] = 2
            p["comments"][0]["preview_child_comments"] = [{"pk": "2", "text": "reply"}]
            db.save(normalize(p, "B", "1", trusted_rest=True)[0], "1", "test", None)
            stats = db.coverage("1")
            self.assertEqual(stats["known_missing_replies"], 1)
            self.assertEqual(stats["threads_with_known_missing_replies"], 1)
            self.assertEqual(stats["replies"], 1)
            db.close()
