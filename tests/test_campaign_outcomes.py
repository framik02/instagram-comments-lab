from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from ig_comments.config import Settings
from ig_comments.history import main


class CampaignOutcomeTests(unittest.TestCase):
    def run_campaign(self, result, inventory_status='date_boundary_observed', shortcodes=('B',)):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = Settings(root, root/'custom-data', root/'custom-profiles')
            folder = config.data/'campaigns'/'prova-2026-08-01-2026-09-01'
            folder.mkdir(parents=True)
            inventory = dict(username='prova', public_verified=True,
                start_utc='2026-08-01T00:00:00+00:00', end_exclusive_utc='2026-09-01T00:00:00+00:00',
                status=inventory_status, posts=[dict(shortcode=c,media_id=str(i+1),
                    url=f'https://www.instagram.com/p/{c}/') for i,c in enumerate(shortcodes)])
            (folder/'inventory.json').write_text(json.dumps(inventory),encoding='utf-8')
            argv=['history','prova','--since','2026-08-01','--until','2026-09-01',
                  '--collect','--reuse-inventory','--job-id','123456789abc']
            with patch('sys.argv',argv), patch('ig_comments.history.settings',return_value=config), \
                 patch('ig_comments.history.open_browser') as browser, \
                 patch('ig_comments.history.collect') as collect, \
                 patch('ig_comments.history.time.sleep'), redirect_stdout(io.StringIO()):
                if isinstance(result,list):
                    collect.side_effect=result
                    code=main()
                elif isinstance(result,Exception):
                    collect.side_effect=result
                    with self.assertRaises(type(result)):
                        main()
                    code=None
                else:
                    collect.return_value=result
                    code=main()
                state=json.loads((folder/'collection.json').read_text(encoding='utf-8'))
                return code,state,collect.call_args.args[0],collect.call_count,browser.call_count

    def test_partial_exit_and_shared_data_paths(self):
        code,state,options,calls,browsers=self.run_campaign(dict(stop_reason='time_budget'))
        self.assertEqual(code,2)
        self.assertEqual(options.job_id,'123456789abc')
        self.assertEqual(options.data.name,'custom-data')
        self.assertEqual(options.profile.parent.name,'custom-profiles')
        self.assertEqual(state['job_id'],options.job_id)

    def test_exhausted_source_does_not_hide_partial_inventory(self):
        code,*_=self.run_campaign(dict(stop_reason='observed_zero_comments'), 'feed_stalled_partial')
        self.assertEqual(code,2)

    def test_error_is_persisted(self):
        _,state,*_=self.run_campaign(RuntimeError('fixture'))
        self.assertEqual(state['status'],'error')
        self.assertEqual(state['stop_reason'],'RuntimeError')

    def test_blocked_collection_is_never_retried(self):
        code,state,_,calls,browsers=self.run_campaign(dict(stop_reason='collection_error',status_429=1))
        self.assertEqual(code,2)
        self.assertEqual(state['status'],'stopped')
        self.assertEqual(calls,1)
        self.assertEqual(browsers,1)

    def test_browser_fault_is_retried_on_a_fresh_instance(self):
        code,state,_,calls,browsers=self.run_campaign([dict(stop_reason='replay_error'),
                                                       dict(stop_reason='observed_zero_comments')])
        self.assertEqual(calls,2)
        self.assertEqual(browsers,2)
        self.assertEqual(state['posts']['B']['stop_reason'],'observed_zero_comments')

    def test_browser_fault_costs_one_post_not_the_campaign(self):
        # Due tentativi falliti su un post non dicono niente sui post successivi.
        results=[dict(stop_reason='replay_error'),dict(stop_reason='replay_error'),
                 dict(stop_reason='observed_zero_comments')]
        code,state,_,calls,_=self.run_campaign(results, shortcodes=('B','C'))
        self.assertEqual(calls,3)
        self.assertEqual(state['status'],'all_inventoried_posts_visited')
        self.assertEqual(state['posts']['C']['stop_reason'],'observed_zero_comments')

    def test_three_faults_in_a_row_stop_the_campaign(self):
        # Tre post di fila caduti non sono incidenti: e' la sessione o la macchina.
        code,state,_,calls,_=self.run_campaign([dict(stop_reason='collection_error')]*6,
                                               shortcodes=('B','C','D','E'))
        self.assertEqual(state['status'],'stopped')
        self.assertEqual(state['stop_reason'],'collection_error')
        self.assertEqual(calls,6)
        self.assertNotIn('E',state['posts'])

    def test_finished_selection_returns_zero(self):
        code,*_=self.run_campaign(dict(stop_reason='observed_zero_comments'))
        self.assertEqual(code,0)


if __name__=='__main__':
    unittest.main()
