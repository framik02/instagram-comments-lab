import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qsl, urlencode
from unittest.mock import patch

from ig_comments.collector import Options, collect
from ig_comments.graph import signature
from ig_comments.normalize import normalize, CHILD_CONNECTION, COMMENTS_CONNECTION
from ig_comments.replies import ReplyPager, ReplyError, reply_seed_from, for_parent, child_state
from ig_comments.storage import Store
from test_graph_recovery import GraphResponse, GraphBrowser


def child_page(ids=(), cursor=None, more=False, parent=None):
    nodes = [{"node": {"pk": cid, "text": "synthetic reply", "user": {"username": "sample", "pk": "55"},
                       "comment_like_count": 0, "parent_comment_id": parent}}
             for cid in ids]
    return {"data": {CHILD_CONNECTION: {"edges": nodes, "page_info": {
        "end_cursor": cursor, "has_next_page": more, "has_previous_page": False}}}}


class ChildResponse(GraphResponse):
    def __init__(self, data, parent="1", cursor=None):
        super().__init__(data)
        fields = dict(parse_qsl(self.post_data))
        fields['fb_api_req_friendly_name'] = 'PolarisPostChildCommentsQuery'
        fields['variables'] = json.dumps(dict(media_id="1", parent_comment_id=parent, after=cursor,
                                              before=None, first=None, last=None, is_chronological=False))
        self.post_data = urlencode(fields)


def parents():
    return {"data": {COMMENTS_CONNECTION: {"edges": [
        {"node": {"pk": "1", "text": "parent one", "child_comment_count": 2}},
        {"node": {"pk": "2", "text": "parent two", "child_comment_count": 1}}],
        "page_info": {"end_cursor": None, "has_next_page": False}}}}


class ReplyTests(unittest.TestCase):
    def make_store(self, folder):
        db = Store(Path(folder)/'comments.sqlite3')
        db.save(normalize(parents(), 'B', '1', trusted_page=True)[0], '1', 'initial', None)
        return db

    def test_username_like_zero_and_parent_fallback(self):
        rows = normalize(child_page(['10']), 'B', '1', trusted_page=True, trusted_parent='1')[0]
        self.assertEqual((rows[0].username, rows[0].author_id, rows[0].like_count, rows[0].parent_comment_id),
                         ('sample', '55', 0, '1'))

    def test_explicit_nested_parent_preserved(self):
        row = normalize(child_page(['11'], parent='10'), 'B', '1', trusted_page=True, trusted_parent='1')[0][0]
        self.assertEqual(row.parent_comment_id, '10')

    def test_only_observed_query_for_same_media(self):
        r = ChildResponse(child_page())
        self.assertIsNotNone(reply_seed_from(r, '1'))
        self.assertIsNone(reply_seed_from(r, '9'))
        self.assertIsNone(reply_seed_from(GraphResponse({}), '1'))

    def test_resume_per_thread(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_store(d)
            seed = reply_seed_from(ChildResponse(child_page()), '1')
            db.save([], '1', 'graphql-replies:1', dict(cursor='saved', exhausted=False, signature=signature(seed)))
            pager = ReplyPager(db, '1', resume=True)
            pager.observe(seed, child_page(['10'], 'fresh', True), [])
            bound, cursor = pager.next_job()
            self.assertEqual((bound['parent'], cursor), ('1','saved'))
            self.assertEqual(pager.stats()['resumed_threads'], 1)
            db.close()

    def test_unknown_parent_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_store(d)
            pager = ReplyPager(db, '1')
            with self.assertRaises(ReplyError):
                pager.observe(reply_seed_from(ChildResponse(child_page(), '999'), '1'), child_page(), [])
            self.assertIsNone(pager.seed)
            db.close()

    def test_repeated_child_cursor_stops(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_store(d)
            pager = ReplyPager(db, '1')
            seed = reply_seed_from(ChildResponse(child_page()), '1')
            pager.observe(seed, child_page(['10'], 'same', True), [])
            pager.sent(*pager.next_job())
            pager.observe(seed, child_page(['10'], 'same', True), [])
            with self.assertRaises(ReplyError): pager.next_job()
            db.close()

    def test_pagination_including_non_rendered_parent(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            browser = GraphBrowser(
                [GraphResponse(parents()), ChildResponse(child_page(['10'], 'next', True))],
                [ChildResponse(child_page(['11']), cursor='next'), ChildResponse(child_page(['12']), parent='2')])
            with patch('ig_comments.collector.open_browser', return_value=contextlib.nullcontext(browser)), contextlib.redirect_stdout(io.StringIO()):
                result = collect(Options('https://www.instagram.com/p/B/', 'chromium', folder, folder,
                                         seconds=2, pace=0, replay_graph=True, replay_replies=True, target=100))
            self.assertEqual(result['stop_reason'], 'observed_reply_threads_exhausted')
            self.assertEqual(result['total_unique_comments'], 5)
            self.assertEqual(result['observed_unique_comments'], 5)
            self.assertEqual(result['reply_pages_replayed'], 2)
            self.assertEqual(result['reply_pagination']['pending_threads'], 0)
            self.assertEqual([call['parent_comment_id'] for call in browser.calls], ['1', '2'])
            self.assertEqual([call['after'] for call in browser.calls], ['next', None])
            self.assertEqual(result['coverage_details']['known_missing_replies'], 0)
            self.assertGreater(result['comments_per_minute'], 0)

    def test_new_nested_thread_is_queued(self):
        with tempfile.TemporaryDirectory() as d:
            db = self.make_store(d)
            pager = ReplyPager(db, '1')
            seed = reply_seed_from(ChildResponse(child_page()), '1')
            data = child_page(['10'], parent='1')
            data['data'][CHILD_CONNECTION]['edges'][0]['node']['child_comment_count'] = 1
            rows = normalize(data, 'B', '1', trusted_page=True)[0]
            pager.observe(seed, data, rows)
            self.assertEqual(pager.next_job()[0]['parent'], '10')
            self.assertEqual(db.coverage('1')['known_missing_replies'], 3)
            db.close()

    def test_last_forward_page_can_have_previous_pages(self):
        data = child_page(['10'])
        data['data'][CHILD_CONNECTION]['page_info']['has_previous_page'] = True
        self.assertTrue(child_state(data)['exhausted'])
