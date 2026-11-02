"""Regressioni console: solo fixture locali, nessuna richiesta a Instagram."""
from contextlib import closing
from datetime import datetime, timezone
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from ig_comments.analytics import Analytics
from ig_comments.config import Settings, settings
from ig_comments.jobs import JobManager, validate
from ig_comments.policy import reachable_count
from ig_comments.storage import Store

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('console_transport', ROOT/'web'/'transport.py')
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)


def payload(**values):
    return dict(usernames=['@prova'], since='2026-08-01', until='2026-09-01', **values)


class ValidationTests(unittest.TestCase):
    def test_normalization_and_deduplication(self):
        body = payload()
        body['usernames'] = ['@Prova', 'prova', 'altro']
        self.assertEqual(validate(body)[0], ['prova', 'altro'])

    def test_malformed_requests(self):
        cases = [[], None, {'usernames': 'prova'}, payload(pace=0), payload(pace=float('nan')),
                 payload(seconds=60.9), payload(seconds=True), payload(max_posts=-1),
                 payload(max_posts=False), payload(reuse_inventory='false')]
        for body in cases:
            with self.subTest(body=body), self.assertRaises((ValueError, TypeError)):
                validate(body)

    def test_dates_must_be_days_and_ordered(self):
        for value in ['2026-08-01T10:00:00', '20260801', '2026-02-30', '2026-10-01']:
            body = payload()
            body['since'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate(body)

    def test_unknown_and_inconsistent_counts(self):
        self.assertIsNone(reachable_count(100, None))
        self.assertIsNone(reachable_count(10, 20))
        self.assertEqual(reachable_count(100, 20),80)
        self.assertEqual(reachable_count(0, None),0)

    def test_shared_relative_configuration(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'IG_DATA_DIR':'custom', 'IG_PROFILE_DIR':'sessions'}):
            config = settings(tmp)
            self.assertEqual(config.data, Path(tmp)/'custom')
            self.assertEqual(config.profile(),Path(tmp)/'sessions'/'camoufox')


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Settings(root, root/'data', root/'profiles')
        self.manager = JobManager(self.config)

    def tearDown(self):
        self.manager.close()
        self.tmp.cleanup()

    def test_cancel_before_worker_never_starts_process(self):
        job_id = self.manager.enqueue(payload())[0]
        self.manager.cancel(job_id)
        with patch('ig_comments.jobs.subprocess.Popen') as launch:
            self.manager._execute(job_id)
        launch.assert_not_called()
        self.assertEqual(self.manager.jobs[job_id]['status'],'cancelled')

    def test_restart_marks_unfinished_jobs_interrupted(self):
        job_id = self.manager.enqueue(payload())[0]
        other = JobManager(self.config)
        try:
            other.start()
            self.assertEqual(other.jobs[job_id]['status'], 'interrupted')
            saved = json.loads(other.jobs_file.read_text(encoding='utf-8'))
            self.assertEqual(saved[0]['status'], 'interrupted')
        finally:
            other.close()

    def test_login_is_not_queued_twice(self):
        first = self.manager.enqueue(login=True)
        self.assertEqual(self.manager.enqueue(login=True), first)

    def test_logs_reject_traversal(self):
        with self.assertRaises(ValueError):
            self.manager.read_log('../../private')

    def test_command_has_explicit_job_id(self):
        job_id = self.manager.enqueue(payload())[0]
        command = self.manager.command(self.manager.jobs[job_id])
        self.assertEqual(command[command.index('--job-id')+1], job_id)

    def test_nonzero_partial_exit_is_visible(self):
        job_id = self.manager.enqueue(payload())[0]
        with patch.object(self.manager,'command',return_value=[sys.executable,'-u','-c','print("parziale"); raise SystemExit(2)']):
            self.manager._execute(job_id)
        self.assertEqual(self.manager.jobs[job_id]['status'],'partial')
        self.assertIsNone(self.manager.current)
        self.assertEqual(self.manager.read_log(job_id), ['parziale'])

    def test_cancellation_during_start_kills_the_registered_process(self):
        job_id = self.manager.enqueue(payload())[0]
        entered, release = threading.Event(), threading.Event()
        real_popen = subprocess.Popen
        def delayed(*args, **kwargs):
            entered.set()
            release.wait(5)
            return real_popen(*args, **kwargs)
        with patch.object(self.manager,'command',return_value=[sys.executable,'-u','-c','import time; time.sleep(60)']), patch('ig_comments.jobs.subprocess.Popen',side_effect=delayed):
            worker = threading.Thread(target=self.manager._execute,args=(job_id,))
            worker.start()
            self.assertTrue(entered.wait(5))
            canceller = threading.Thread(target=self.manager.cancel,args=(job_id,))
            canceller.start()
            release.set()
            canceller.join(10)
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertFalse(canceller.is_alive())
        self.assertEqual(self.manager.jobs[job_id]['status'],'cancelled')

    def fixture_db(self):
        store = Store(self.config.data/'comments.sqlite3')
        for media_id, owner, declared, fb in [('1','prova',100,None),('2','altro',100,50)]:
            store.db.execute('INSERT INTO media(media_id,shortcode,owner_username,comment_count,fb_comment_count,observed_at) VALUES(?,?,?,?,?,?)',
                             (media_id,media_id,owner,declared,fb,'2026-09-20'))
        for c_id, media_id in [('a','1'),('b','2')]:
            store.db.execute('INSERT INTO comments(comment_id,post_id,media_id,text,scraped_at) VALUES(?,?,?,?,?)',(c_id,media_id,media_id,'fixture','2026-09-20'))
        store.db.commit()
        return store

    def test_unknown_posts_are_excluded_from_both_sides_of_coverage(self):
        store = self.fixture_db()
        store.close()
        report = Analytics(self.config).read()
        self.assertEqual(report['totals']['coverage'],1/50)
        self.assertEqual(report['totals']['collected'],2)
        self.assertEqual(report['totals']['unknown_coverage_posts'],1)
        filtered = Analytics(self.config).read('prova')
        self.assertEqual(len(filtered['per_profile']),1)
        self.assertIsNone(filtered['totals']['coverage'])

    def test_jobs_do_not_borrow_legacy_runs(self):
        store = self.fixture_db()
        for run_id, job_id in [('a',None),('b','123456789abc')]:
            store.run(run_id,'1',dict(job_id=job_id, new_unique_comments=3, elapsed_seconds=60, stop_reason='time_budget'))
        store.close()
        result = Analytics(self.config).job_stats([{'id':'123456789abc'},{'id':'abcdef123456'}])
        self.assertEqual(result['123456789abc']['new_comments'],3)
        self.assertNotIn('abcdef123456', result)

    def campaign(self, name, state):
        folder = self.config.data/'campaigns'/name
        folder.mkdir(parents=True, exist_ok=True)
        (folder/'collection.json').write_text(json.dumps(state), encoding='utf-8')
        return folder

    def test_campaign_running_outside_the_console_is_surfaced(self):
        self.campaign('prova-2026-08-01-2026-09-01', dict(status='running', job_id=None,
            posts={'B': dict(stop_reason='observed_zero_comments', total_unique_comments=7),
                   'C': dict(stop_reason='replay_error', total_unique_comments=3)}))
        rows = Analytics(self.config).unattended([{'id':'123456789abc','status':'failed','username':'prova'}])
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['username'],rows[0]['since'],rows[0]['until']),('prova','2026-08-01','2026-09-01'))
        self.assertEqual((rows[0]['visited'],rows[0]['complete'],rows[0]['comments']),(2,1,10))

    def test_console_does_not_duplicate_the_job_it_is_already_following(self):
        self.campaign('prova-2026-08-01-2026-09-01', dict(status='running', job_id='123456789abc', posts={}))
        service = Analytics(self.config)
        self.assertEqual(service.unattended([{'id':'123456789abc','status':'running','username':'prova'}]),[])
        # Le sessioni precedenti al job_id nello stato restano coperte dal profilo in corso.
        self.campaign('prova-2026-08-01-2026-09-01', dict(status='running', job_id=None, posts={}))
        self.assertEqual(service.unattended([{'id':'abcdef123456','status':'running','username':'prova'}]),[])

    def test_finished_campaign_is_not_reported_as_running(self):
        self.campaign('prova-2026-08-01-2026-09-01', dict(status='stopped', stop_reason='replay_error', posts={}))
        self.assertEqual(Analytics(self.config).unattended([]),[])

    def test_campaign_state_is_reread_only_when_it_changes(self):
        folder = self.campaign('prova-2026-08-01-2026-09-01', dict(status='running', job_id=None, posts={}))
        service = Analytics(self.config)
        self.assertEqual(len(service.unattended([])),1)
        letture = []
        original = Path.read_text
        with patch.object(Path,'read_text',lambda self,*a,**kw: (letture.append(self), original(self,*a,**kw))[1]):
            service.unattended([])
            self.assertEqual(letture,[])
            (folder/'collection.json').write_text(json.dumps(dict(status='running', job_id=None,
                posts={'B': dict(stop_reason='time_budget', total_unique_comments=1)})), encoding='utf-8')
            rows = service.unattended([])
            self.assertEqual(len(letture),1)
        self.assertEqual(rows[0]['visited'],1)

    def test_aggregate_queries_not_per_post(self):
        store = self.fixture_db()
        store.close()
        service = Analytics(self.config)
        with closing(service.connect()) as db:
            calls=[]
            db.set_trace_callback(calls.append)
            service.posts(db)
        self.assertEqual(len(calls),1)


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.server = transport.ConsoleServer(('127.0.0.1',0),Settings(root,root/'data',root/'profiles'))
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.jobs.close()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port,timeout=5)
        try:
            conn.request(method,path,body,headers or {})
            response=conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_empty_state_and_assets(self):
        for path in ['/','/app.js','/styles.css','/api/state','/api/bootstrap','/api/analytics']:
            self.assertEqual(self.request('GET',path)[0],200,path)

    def test_host_and_origin_protection(self):
        self.assertEqual(self.request('GET','/api/state',headers={'Host':'foreign.test'})[0],403)
        self.assertEqual(self.request('POST','/api/login','{}',{'Content-Type':'application/json','Origin':'https://foreign.test'})[0],403)
        self.assertEqual(len(self.server.jobs.jobs),0)

    def test_malformed_bodies_and_log_path(self):
        self.assertEqual(self.request('POST','/api/jobs','[]',{'Content-Type':'application/json'})[0],400)
        self.assertEqual(self.request('POST','/api/login','{}',{'Content-Type':'text/plain'})[0],415)
        self.assertEqual(self.request('POST','/api/login','{}',{'Content-Type':'application/json','Content-Length':'bad'})[0],400)
        self.assertEqual(self.request('GET','/api/log?id=../../private')[0],400)

    def test_queue_and_cancel_without_starting_browser(self):
        status, body = self.request('POST','/api/jobs',json.dumps(payload()),{'Content-Type':'application/json'})
        self.assertEqual(status,201)
        job_id=json.loads(body)['created'][0]
        status, _ = self.request('POST','/api/cancel',json.dumps({'id':job_id}),{'Content-Type':'application/json'})
        self.assertEqual(status,200)
        self.assertEqual(self.server.jobs.jobs[job_id]['status'],'cancelled')


if __name__ == '__main__':
    unittest.main()
