"""Letture SQLite aggregate; nessuna scrittura e nessuna dipendenza dal server HTTP."""
from contextlib import closing
from datetime import datetime, timezone
import json
import re
import sqlite3
from statistics import median

from .policy import SOURCE_EXHAUSTED, reachable_count

CAMPAIGN_NAME = re.compile(r"^(?P<username>.+)-(?P<since>\d{4}-\d{2}-\d{2})-(?P<until>\d{4}-\d{2}-\d{2})$")


class Analytics:
    def __init__(self, settings):
        self.data = settings.data
        self.database = settings.data / "comments.sqlite3"
        self.states = {}

    def connect(self):
        db = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def campaigns(self, username=None):
        rows = []
        for path in (self.data / "campaigns").glob("*/inventory.json"):
            try:
                inventory = json.loads(path.read_text(encoding="utf-8"))
                if username and inventory.get("username") != username:
                    continue
                state_path = path.with_name("collection.json")
                state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
                outcomes = (state.get("posts") or {}).values()
                rows.append(dict(name=path.parent.name, username=inventory.get("username"),
                    since=(inventory.get("start_utc") or "")[:10], until=(inventory.get("end_exclusive_utc") or "")[:10],
                    inventory_status=inventory.get("status"), observed_posts=inventory.get("observed_posts"),
                    posts_in_range=len(inventory.get("posts") or []), visited=len(state.get("posts") or {}),
                    complete=sum(o.get("stop_reason") in SOURCE_EXHAUSTED for o in outcomes),
                    collection_status=state.get("status"), stop_reason=state.get("stop_reason")))
            except (ValueError, OSError, TypeError, AttributeError):
                continue
        return sorted(rows, key=lambda c: c["since"], reverse=True)

    def campaign_states(self):
        """Lo stato cambia solo a fine post: si rilegge quando il file cambia, non a ogni sondaggio."""
        for path in sorted((self.data / "campaigns").glob("*/collection.json")):
            try:
                stat = path.stat()
            except OSError:
                continue
            stamp = (stat.st_mtime_ns, stat.st_size)
            cached = self.states.get(path)
            if not cached or cached[0] != stamp:
                name = CAMPAIGN_NAME.fullmatch(path.parent.name)
                try:
                    state = json.loads(path.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    continue
                if not name or not isinstance(state, dict):
                    continue
                outcomes = (state.get("posts") or {}).values()
                cached = (stamp, dict(name=path.parent.name, **name.groupdict(),
                    status=state.get("status"), stop_reason=state.get("stop_reason"),
                    job_id=state.get("job_id"), visited=len(state.get("posts") or {}),
                    complete=sum(o.get("stop_reason") in SOURCE_EXHAUSTED for o in outcomes),
                    comments=sum(o.get("total_unique_comments") or 0 for o in outcomes),
                    updated=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()))
                self.states[path] = cached
            yield cached[1]

    def unattended(self, jobs):
        """Campagne che si dichiarano in corso e che la console non sta seguendo.

        Il file dice soltanto a che punto era l'ultimo post chiuso. Se il processo e' morto
        resta su 'running', percio' la riga porta l'ora dell'ultimo aggiornamento e chi legge
        la confronta con lo stato del browser.
        """
        known = {job.get("id") for job in jobs}
        followed = {job.get("username") for job in jobs if job.get("status") in ("running", "stopping")}
        return [state for state in self.campaign_states()
                if state["status"] == "running" and state["job_id"] not in known
                and state["username"] not in followed]

    def profiles(self):
        found = {}
        if self.database.exists():
            with closing(self.connect()) as db:
                for row in db.execute("SELECT username, follower_count, media_count, observed_at FROM profiles"):
                    found[row["username"]] = dict(row, posts=0)
                for row in db.execute("SELECT owner_username, COUNT(*) n FROM media WHERE owner_username IS NOT NULL GROUP BY 1"):
                    found.setdefault(row["owner_username"], dict(username=row["owner_username"]))["posts"] = row["n"]
        for c in self.campaigns():
            if c["username"]:
                found.setdefault(c["username"], dict(username=c["username"], posts=0))
        return sorted(found.values(), key=lambda p: (-(p.get("posts") or 0), p["username"]))

    def posts(self, db, username=None):
        # Una query al posto di una query per ogni post.
        where = "WHERE m.owner_username=?" if username else ""
        rows = db.execute(f"""SELECT m.*, COALESCE(c.n,0) collected, COALESCE(c.parents,0) parents
            FROM media m LEFT JOIN (
                SELECT media_id, COUNT(*) n, SUM(parent_comment_id IS NULL) parents FROM comments GROUP BY media_id
            ) c ON c.media_id=m.media_id {where} ORDER BY m.taken_at DESC""", [username] if username else [])
        result = []
        for row in rows:
            reachable = reachable_count(row["comment_count"], row["fb_comment_count"])
            result.append(dict(shortcode=row["shortcode"], media_id=row["media_id"], owner=row["owner_username"],
                taken_at=row["taken_at"], declared=row["comment_count"], facebook=row["fb_comment_count"],
                reachable=reachable, collected=row["collected"], parents=row["parents"],
                replies=row["collected"]-row["parents"], likes=row["like_count"],
                coverage=row["collected"]/reachable if reachable else None))
        return result

    def runs(self, db, username=None):
        where = "WHERE m.owner_username=?" if username else ""
        result = []
        for row in db.execute(f"SELECT r.*, m.shortcode, m.owner_username FROM runs r LEFT JOIN media m ON m.media_id=r.media_id {where}", [username] if username else []):
            try:
                m = json.loads(row["metrics_json"])
                coverage = m.get("coverage_details") or {}
            except (ValueError, AttributeError):
                continue
            result.append(dict(run_id=row["run_id"], media_id=row["media_id"], job_id=m.get("job_id"),
                shortcode=row["shortcode"] or m.get("post_id"), owner=row["owner_username"],
                started_at=m.get("started_at"), finished_at=m.get("finished_at"),
                elapsed_seconds=m.get("elapsed_seconds"), stage=m.get("stage"),
                stop_reason=m.get("stop_reason"), complete=m.get("stop_reason") in SOURCE_EXHAUSTED,
                new_comments=m.get("new_unique_comments"), total_comments=m.get("total_unique_comments"),
                comments_per_minute=m.get("comments_per_minute"), requests_per_minute=m.get("requests_per_minute"),
                challenges=m.get("challenges"), blocked=sum(m.get(f"status_{s}", 0) or 0 for s in (401,403,429)),
                known_missing_replies=coverage.get("known_missing_replies")))
        return sorted(result, key=lambda r: r["started_at"] or "", reverse=True)

    @staticmethod
    def aggregate(posts):
        known = [p for p in posts if p["reachable"] is not None and p["reachable"] > 0]
        denominator = sum(p["reachable"] for p in known)
        return dict(posts=len(posts), collected=sum(p["collected"] for p in posts),
            declared=sum(p["declared"] or 0 for p in posts), replies=sum(p["replies"] for p in posts),
            reachable=denominator if known else None, coverage_posts=len(known),
            unknown_coverage_posts=sum(p["reachable"] is None for p in posts),
            coverage=sum(p["collected"] for p in known)/denominator if denominator else None)

    def read(self, username=None):
        campaigns = self.campaigns(username)
        if not self.database.exists():
            return dict(exists=False, posts=[], runs=[], campaigns=campaigns, totals={}, per_profile=[])
        with closing(self.connect()) as db:
            db.execute("BEGIN")  # Tutte le cifre provengono dalla stessa istantanea.
            posts, runs = self.posts(db, username), self.runs(db, username)
            where = "WHERE m.owner_username=?" if username else ""
            authors = db.execute(f"SELECT COUNT(DISTINCT c.author_id) FROM comments c JOIN media m ON m.media_id=c.media_id {where}", [username] if username else []).fetchone()[0]
        totals = self.aggregate(posts)
        speeds = [r["comments_per_minute"] for r in runs if r["comments_per_minute"] is not None]
        totals.update(authors=authors, runs=len(runs), median_comments_per_minute=median(speeds) if speeds else None)
        grouped = {}
        for post in posts:
            grouped.setdefault(post["owner"] or "sconosciuto", []).append(post)
        profiles = [dict(username=owner, **self.aggregate(rows)) for owner, rows in grouped.items()]
        return dict(exists=True, posts=posts, runs=runs[:400], runs_shown=min(400, len(runs)),
                    campaigns=campaigns, totals=totals, per_profile=sorted(profiles, key=lambda p: -p["collected"]))

    def job_stats(self, jobs):
        if not self.database.exists():
            return {}
        with closing(self.connect()) as db:
            runs = self.runs(db)
        grouped = {}
        for run in runs:
            if run['job_id']:
                grouped.setdefault(run['job_id'], []).append(run)
        result = {}
        for job in jobs:
            # Le sessioni precedenti senza ID restano non attribuite: niente stime per orario.
            inside = grouped.get(job["id"], [])
            if not inside:
                continue
            seconds = sum(r["elapsed_seconds"] or 0 for r in inside)
            gained = sum(r["new_comments"] or 0 for r in inside)
            result[job["id"]] = dict(posts=len(inside), complete=sum(r["complete"] for r in inside),
                new_comments=gained, seconds=round(seconds,1), comments_per_minute=round(gained*60/seconds,2) if seconds else None,
                blocked=sum(r["blocked"] for r in inside), challenges=sum(r["challenges"] or 0 for r in inside))
        return result
