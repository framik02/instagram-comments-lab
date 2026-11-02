import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from contextlib import redirect_stdout
import io
import itertools
from ig_comments.collector import Options, collect
from ig_comments.history import in_period, save


class HistoryTests(unittest.TestCase):
    def test_ui_stall_still_attempts_reply_controls_without_main_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = MagicMock()
            page = context.new_page.return_value
            page.url = 'https://www.instagram.com/p/B/'
            page.is_closed.return_value = False
            page.locator.return_value.evaluate_all.return_value = [json.dumps({'items':[{
                'code':'B','pk':'1','caption':{'text':'A post'},'comment_count':1,
                'user':{'username':'esperia_italia'}}]})]
            from ig_comments.collector import EXPAND_REPLIES, SCROLL_COMMENTS
            page.evaluate.side_effect = lambda script: {'ok':True} if script == SCROLL_COMMENTS else None
            with patch('ig_comments.collector.time.monotonic',side_effect=itertools.count(0,6)), redirect_stdout(io.StringIO()):
                result = collect(Options(page.url,'camoufox',Path(tmp)/'profile',Path(tmp)/'data',seconds=600,
                    pace=5,scroll=True,replay_graph=True,expand_replies=True,replay_replies=True),browser_context=context)
            self.assertEqual(result['stop_reason'],'observed_controls_exhausted')
            self.assertTrue(result['ui_top_level_stalled'])
            self.assertFalse(result['graph_top_level_exhausted'])
            self.assertIn(((EXPAND_REPLIES,),{}),page.evaluate.call_args_list)

    def test_zero_comment_post_reuses_context_and_closes_only_its_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = MagicMock()
            page = context.new_page.return_value
            page.url = 'https://www.instagram.com/p/B/'
            page.is_closed.return_value = False
            page.locator.return_value.evaluate_all.return_value = [json.dumps({'items':[{
                'code':'B','pk':'1','caption':{'text':'A post'},'comment_count':0,
                'user':{'username':'esperia_italia'}}]})]
            with patch('ig_comments.collector.open_browser') as launch, redirect_stdout(io.StringIO()):
                result = collect(Options(page.url,'camoufox',Path(tmp)/'profile',Path(tmp)/'data',seconds=2),browser_context=context)
            self.assertEqual(result['stop_reason'],'observed_zero_comments')
            self.assertEqual(result['collection_errors'],0)
            self.assertEqual(result['total_unique_comments'],0)
            launch.assert_not_called()
            page.close.assert_called_once()
            context.close.assert_not_called()

    def test_interval_boundaries(self):
        for stamp, expected in [(9,False),(10,True),(19,True),(20,False)]:
            self.assertEqual(in_period({'timestamp':stamp},10,20),expected)

    def test_pinned_old_post_does_not_change_date_selection(self):
        rows = [{'timestamp':5},{'timestamp':15},{'timestamp':25},{'timestamp':11}]
        self.assertEqual([p['timestamp'] for p in rows if in_period(p,10,20)],[15,11])

    def test_manifest_replacement_retains_unicode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'campaign'/'inventory.json'
            save(path, {'posts':[]})
            save(path, {'posts':['città']})
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')),{'posts':['città']})
            self.assertFalse(path.with_suffix('.tmp').exists())
