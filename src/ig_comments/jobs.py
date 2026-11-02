"""Coda persistente, un solo processo alla volta, arresto dell'intero albero."""
from collections import deque
from datetime import date, datetime, timezone
import json
import math
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import threading
import uuid

HANDLE = re.compile(r"[a-z0-9_.]{1,30}")
JOB_ID = re.compile(r"[a-f0-9]{12}")


def now():
    return datetime.now(timezone.utc).isoformat()


def validate(payload):
    if not isinstance(payload, dict):
        raise ValueError("La richiesta deve essere un oggetto")
    raw_handles = payload.get("usernames")
    if not isinstance(raw_handles, list) or not 1 <= len(raw_handles) <= 50:
        raise ValueError("Indica da 1 a 50 profili")
    handles = []
    for raw in raw_handles:
        if not isinstance(raw, str):
            raise ValueError("Username non valido")
        handle = raw.strip().lstrip("@").lower()
        if not HANDLE.fullmatch(handle):
            raise ValueError(f"Username non valido: {raw}")
        if handle not in handles:
            handles.append(handle)
    for key in ("since", "until"):
        value = payload.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("Usa date nel formato AAAA-MM-GG")
        date.fromisoformat(value)
    if payload["since"] >= payload["until"]:
        raise ValueError("La data di inizio deve precedere quella di fine")
    def number(key, default, minimum, maximum, integral=False):
        raw = payload.get(key, default)
        if isinstance(raw, bool) or raw is None:
            raise ValueError(f"Valore non valido: {key}")
        value = float(raw)
        if not math.isfinite(value) or not minimum <= value <= maximum or (integral and not value.is_integer()):
            raise ValueError(f"{key}: indica un valore fra {minimum} e {maximum}")
        return int(value) if integral else value
    pace = number("pace", 10, 5, 3600)
    seconds = number("seconds", 900, 60, 7200, True)
    max_posts = None if payload.get("max_posts") in (None, "") else number("max_posts", 0, 1, 100000, True)
    kind = payload.get("kind", "campaign")
    if kind not in ("campaign", "inventory"):
        raise ValueError("Tipo di lavoro sconosciuto")
    reuse = payload.get("reuse_inventory", False)
    if not isinstance(reuse, bool):
        raise ValueError("Riusa censimento deve essere un valore booleano")
    return handles, dict(kind=kind, since=payload["since"], until=payload["until"],
                         pace=pace, seconds=seconds, max_posts=max_posts, reuse_inventory=reuse)


class JobManager:
    def __init__(self, settings):
        self.settings = settings
        self.state = settings.data / "web"
        self.logs = self.state / "logs"
        self.jobs_file = self.state / "jobs.json"
        self.jobs = {}
        self.queue = queue.Queue()
        self.lock = threading.RLock()
        self.current = None
        self.closing = False
        self.thread = None

    def interpreter(self):
        candidate = self.settings.root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        return str(candidate) if candidate.exists() else sys.executable

    def save(self):
        self.state.mkdir(parents=True, exist_ok=True)
        temporary = self.jobs_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(list(self.jobs.values()), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.jobs_file)

    def start(self):
        with self.lock:
            if self.jobs_file.exists():
                saved = json.loads(self.jobs_file.read_text(encoding="utf-8"))
                if not isinstance(saved, list):
                    raise ValueError("Archivio lavori non valido")
                for job in saved:
                    if not JOB_ID.fullmatch(str(job.get("id", ""))):
                        raise ValueError("Identificativo lavoro non valido nell'archivio")
                    if job["status"] in ("running", "stopping", "queued"):
                        job.update(status="interrupted", finished_at=now())
                    self.jobs[job["id"]] = job
                self.save()
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()

    def enqueue(self, payload=None, login=False):
        handles, common = ([None], dict(kind="login", since=None, until=None, pace=10, seconds=0, max_posts=None)) if login else validate(payload)
        with self.lock:
            if self.closing:
                raise ValueError("La console si sta chiudendo")
            if login:
                existing = [j["id"] for j in self.jobs.values() if j["kind"] == "login" and j["status"] in ("queued", "running", "stopping")]
                if existing:
                    return existing
            created = []
            for handle in handles:
                job = dict(id=uuid.uuid4().hex[:12], username=handle, status="queued", created_at=now(), lines=0, **common)
                self.jobs[job["id"]] = job
                created.append(job["id"])
            try:
                self.save()
            except Exception:
                for job_id in created:
                    del self.jobs[job_id]
                raise
            for job_id in created:
                self.queue.put(job_id)
            return created

    def command(self, job):
        if job["kind"] == "login":
            return [self.interpreter(), "-u", "-m", "ig_comments.cli", "--browser", "camoufox", "login"]
        argv = [self.interpreter(), "-u", "-m", "ig_comments.history", job["username"],
                "--since", job["since"], "--until", job["until"], "--pace", str(job["pace"]),
                "--seconds", str(job["seconds"]), "--job-id", job["id"]]
        if job["kind"] == "campaign":
            argv.append("--collect")
            if job.get("max_posts"):
                argv.extend(["--max-posts", str(job["max_posts"])])
        if job.get("reuse_inventory"):
            argv.append("--reuse-inventory")
        return argv

    def snapshot(self, limit=60):
        with self.lock:
            jobs = [dict(j) for j in self.jobs.values()]
        if limit is not None:
            active = [j for j in jobs if j["status"] in ("queued", "running", "stopping")]
            jobs = active + [j for j in jobs if j["status"] not in ("queued", "running", "stopping")][-limit:]
        for job in jobs:
            if job["status"] in ("running", "stopping") and job.get("last_line_at"):
                job["silent_seconds"] = int((datetime.now(timezone.utc) - datetime.fromisoformat(job["last_line_at"])).total_seconds())
        return jobs

    def read_log(self, job_id):
        if not JOB_ID.fullmatch(job_id) or job_id not in self.jobs:
            raise ValueError("Lavoro sconosciuto")
        path = self.logs / f"{job_id}.log"
        if not path.exists():
            return []
        # Lettura limitata anche dopo un riavvio, senza caricare log interi in memoria.
        with path.open("rb") as source:
            size = source.seek(0, 2)
            source.seek(max(0, size - 131072))
            if size > 131072:
                source.readline()
            return source.read().decode("utf-8", errors="replace").splitlines()[-400:]

    def _terminate(self, process):
        if process.poll() is not None:
            return
        if os.name == "nt":
            result = subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=15)
            if result.returncode and process.poll() is None:
                raise OSError("Impossibile arrestare il processo")
        else:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)

    def cancel(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise ValueError("Lavoro sconosciuto")
            if job["status"] == "queued":
                job.update(status="cancelled", finished_at=now())
                self.save()
                return "Tolto dalla coda"
            if job["status"] not in ("running", "stopping"):
                return "Già concluso"
            # Avvio e cancellazione condividono il lock: nessuna finestra senza processo.
            job["status"] = "stopping"
            self.save()
            if self.current and self.current[0] == job_id:
                self._terminate(self.current[1])
            return "Arresto richiesto"

    def _execute(self, job_id):
        process = None
        self.logs.mkdir(parents=True, exist_ok=True)
        try:
            with self.lock:
                job = self.jobs[job_id]
                if self.closing or job["status"] != "queued":
                    return
                env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
                           IG_DATA_DIR=str(self.settings.data), IG_PROFILE_DIR=str(self.settings.profiles))
                process = subprocess.Popen(self.command(job), cwd=self.settings.root, env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                    start_new_session=os.name != "nt")
                self.current = (job_id, process)
                job.update(status="running", started_at=now(), last_line_at=now())
                self.save()
            with (self.logs / f"{job_id}.log").open("w", encoding="utf-8") as sink:
                for line in process.stdout:
                    sink.write(line)
                    sink.flush()
                    with self.lock:
                        job.update(lines=job["lines"] + 1, last_line=line.rstrip()[:400], last_line_at=now())
            code = process.wait()
            with self.lock:
                status = "cancelled" if job["status"] == "stopping" else {0: "done", 2: "partial"}.get(code, "failed")
                job.update(status=status, finished_at=now(), exit_code=code)
        except Exception as exc:
            with self.lock:
                self.jobs[job_id].update(status="failed", finished_at=now(), last_line=f"Errore: {type(exc).__name__}")
        finally:
            if process:
                try:
                    self._terminate(process)
                finally:
                    if process.stdout:
                        process.stdout.close()
            with self.lock:
                if self.current and self.current[0] == job_id:
                    self.current = None
                self.save()

    def _worker(self):
        while True:
            job_id = self.queue.get()
            try:
                if job_id is None:
                    return
                try:
                    self._execute(job_id)
                except Exception:
                    # Se la pulizia o la persistenza falliscono, non avviare un altro browser.
                    with self.lock:
                        self.closing = True
                        self.jobs[job_id].update(status="failed", finished_at=now(),
                            last_line="Coda sospesa: errore di salvataggio o arresto del processo. Riavvia la console.")
                    return
            finally:
                self.queue.task_done()

    def close(self):
        with self.lock:
            self.closing = True
            for job in self.jobs.values():
                if job["status"] == "queued":
                    job.update(status="interrupted", finished_at=now())
            current = self.current
            self.save()
        if current:
            self.cancel(current[0])
        self.queue.put(None)
        if self.thread:
            self.thread.join(timeout=20)
