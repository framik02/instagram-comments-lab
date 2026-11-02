"""Trasporto HTTP della console locale; servizi indipendenti in ig_comments."""
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from ig_comments.analytics import Analytics
from ig_comments.browser import busy
from ig_comments.config import settings
from ig_comments.jobs import HANDLE, JobManager, now

WEB = ROOT / 'web'


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, config):
        self.config = config
        self.jobs = JobManager(config)
        self.analytics = Analytics(config)
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def send_body(self, body, kind, status=200):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, payload, status=200):
        self.send_body(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8'),
                       'application/json; charset=utf-8', status)

    def local_request(self, mutation=False):
        allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
        origin = self.headers.get('Origin')
        if (self.headers.get('Host') not in allowed
                or (origin and origin not in {f'http://{host}' for host in allowed})
                or (mutation and self.headers.get('Sec-Fetch-Site') == 'cross-site')):
            self.send_json(dict(error='Origine della richiesta non consentita'),403)
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        url = urlparse(self.path)
        query = parse_qs(url.query)
        files = {'/': ('index.html','text/html'), '/index.html': ('index.html','text/html'),
                 '/app.js': ('app.js','text/javascript'), '/styles.css': ('styles.css','text/css')}
        try:
            if url.path in files:
                name, kind = files[url.path]
                return self.send_body((WEB/name).read_bytes(), kind+'; charset=utf-8')
            jobs, analytics = self.server.jobs, self.server.analytics
            profile = self.server.config.profile()
            if url.path == '/api/bootstrap':
                today = datetime.now(timezone.utc).date()
                return self.send_json(dict(profiles=analytics.profiles(), database_exists=analytics.database.exists(),
                    session_ready=profile.exists() and any(profile.iterdir()), browser_busy=busy(profile),
                    defaults=dict(since=str(today-timedelta(days=30)), until=str(today+timedelta(days=1)), pace=10, seconds=900)))
            if url.path == '/api/state':
                snapshot = jobs.snapshot()
                return self.send_json(dict(jobs=snapshot, stats=analytics.job_stats(snapshot),
                    unattended=analytics.unattended(snapshot), browser_busy=busy(profile), now=now()))
            if url.path == '/api/log':
                return self.send_json(dict(lines=jobs.read_log((query.get('id') or [''])[0])))
            if url.path == '/api/analytics':
                username = (query.get('username') or [''])[0].strip().lower() or None
                if username and not HANDLE.fullmatch(username):
                    raise ValueError('Profilo non valido')
                return self.send_json(analytics.read(username))
            self.send_json(dict(error='Risorsa non trovata'),404)
        except ValueError as exc:
            self.send_json(dict(error=str(exc)),400)
        except (OSError, sqlite3.Error):
            self.send_json(dict(error='Dati temporaneamente non leggibili. Riprova.'),503)

    def do_POST(self):
        self.close_connection = True
        if not self.local_request(mutation=True):
            return
        if self.headers.get('Content-Type','').split(';')[0].strip().lower() != 'application/json':
            return self.send_json(dict(error='Invia un corpo JSON'),415)
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0 < length <= 65536 or self.headers.get('Transfer-Encoding'):
                return self.send_json(dict(error='Dimensione della richiesta non valida'),413)
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError('La richiesta deve essere un oggetto')
            path = urlparse(self.path).path
            if path == '/api/jobs':
                return self.send_json(dict(created=self.server.jobs.enqueue(payload)),201)
            if path == '/api/login':
                return self.send_json(dict(created=self.server.jobs.enqueue(login=True)),201)
            if path == '/api/cancel':
                return self.send_json(dict(result=self.server.jobs.cancel(str(payload.get('id','')))))
            self.send_json(dict(error='Risorsa non trovata'),404)
        except (ValueError, TypeError, OverflowError) as exc:
            self.send_json(dict(error=str(exc)),400)
        except (OSError, TimeoutError, subprocess.SubprocessError):
            self.send_json(dict(error='Operazione non riuscita. Controlla lo stato e riprova.'),503)


def main():
    config = settings(ROOT)
    server = ConsoleServer(('127.0.0.1', int(os.getenv('IG_UI_PORT','8765'))), config)
    try:
        server.jobs.start()
        print(f'Console su http://127.0.0.1:{server.server_port}', flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        print('Chiusura della console e dei lavori attivi.', flush=True)
    finally:
        server.jobs.close()
        server.server_close()
