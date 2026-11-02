import json
import sqlite3
from .models import utcnow

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO schema_version VALUES(1);
CREATE TABLE IF NOT EXISTS comments(
 comment_id TEXT PRIMARY KEY, post_id TEXT NOT NULL, media_id TEXT NOT NULL,
 username TEXT, author_id TEXT, text TEXT NOT NULL, timestamp TEXT,
 like_count INTEGER, parent_comment_id TEXT, reply_count INTEGER, scraped_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS comments_media ON comments(media_id);
CREATE INDEX IF NOT EXISTS comments_parent ON comments(media_id,parent_comment_id);
CREATE TABLE IF NOT EXISTS verified_comment_sources(
 comment_id TEXT NOT NULL, media_id TEXT NOT NULL, verified_at TEXT NOT NULL,
 PRIMARY KEY(comment_id,media_id)
);
CREATE TABLE IF NOT EXISTS checkpoints(
 media_id TEXT NOT NULL, stream TEXT NOT NULL, state_json TEXT NOT NULL,
 updated_at TEXT NOT NULL, PRIMARY KEY(media_id,stream)
);
CREATE TABLE IF NOT EXISTS runs(
 run_id TEXT PRIMARY KEY, media_id TEXT NOT NULL, metrics_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles(
 username TEXT PRIMARY KEY, user_id TEXT, full_name TEXT, biography TEXT,
 follower_count INTEGER, following_count INTEGER, media_count INTEGER,
 is_private INTEGER, is_verified INTEGER, external_url TEXT,
 source TEXT, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS media(
 media_id TEXT PRIMARY KEY, shortcode TEXT NOT NULL, full_id TEXT, caption TEXT,
 caption_created_at TEXT, comment_count INTEGER, fb_comment_count INTEGER,
 like_count INTEGER, fb_like_count INTEGER, taken_at TEXT,
 owner_username TEXT, owner_full_name TEXT, owner_is_verified INTEGER,
 source TEXT, observed_at TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        self.add_missing_columns()

    def add_missing_columns(self):
        """A database written before a field existed keeps working: add the column, keep the rows."""
        wanted = {"media": {"fb_comment_count": "INTEGER", "fb_like_count": "INTEGER"}}
        for table, columns in wanted.items():
            present = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in present:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self.db.commit()

    def count(self, media):
        return self.db.execute("SELECT COUNT(*) FROM comments WHERE media_id=?", (media,)).fetchone()[0]

    def save(self, rows, media, stream, state):
        # Rows and checkpoint are atomic: never advance a cursor before its rows.
        with self.db:
            for row in rows:
                d = row.record()
                cols = list(d)
                updates = ','.join(f'{k}=excluded.{k}' for k in cols if k != 'comment_id')
                self.db.execute(f"INSERT INTO comments({','.join(cols)}) VALUES({','.join('?' for _ in cols)}) ON CONFLICT(comment_id) DO UPDATE SET {updates}", list(d.values()))
                self.db.execute("INSERT OR REPLACE INTO verified_comment_sources VALUES(?,?,?)", (d['comment_id'],d['media_id'],utcnow()))
            if state is not None:
                self.db.execute("INSERT INTO checkpoints VALUES(?,?,?,?) ON CONFLICT(media_id,stream) DO UPDATE SET state_json=excluded.state_json,updated_at=excluded.updated_at", (media, stream, json.dumps(state), utcnow()))

    def checkpoint(self, media, stream):
        row = self.db.execute("SELECT state_json FROM checkpoints WHERE media_id=? AND stream=?", (media, stream)).fetchone()
        return json.loads(row[0]) if row else None

    def coverage(self, media):
        """Known reply gaps are evidence; the cause of the overall gap is unknown."""
        total, parents, replies = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(parent_comment_id IS NULL),0), "
            "COALESCE(SUM(parent_comment_id IS NOT NULL),0) FROM comments WHERE media_id=?",
            (media,)).fetchone()
        missing = self.db.execute(
            "SELECT p.reply_count, COUNT(r.comment_id) FROM comments p LEFT JOIN comments r "
            "ON r.parent_comment_id=p.comment_id AND r.media_id=p.media_id "
            "WHERE p.media_id=? AND p.reply_count>0 "
            "GROUP BY p.comment_id HAVING p.reply_count>COUNT(r.comment_id)", (media,)).fetchall()
        return dict(total=total, top_level=parents, replies=replies,
                    threads_with_known_missing_replies=len(missing),
                    known_missing_replies=sum(expected - found for expected, found in missing))

    def reply_parents(self, media):
        return [str(row[0]) for row in self.db.execute(
            "SELECT comment_id FROM comments WHERE media_id=? AND reply_count>0 ORDER BY comment_id", (media,))]

    def has_comment(self, media, comment_id):
        return self.db.execute("SELECT 1 FROM comments WHERE media_id=? AND comment_id=?", (media, comment_id)).fetchone() is not None

    def field_coverage(self, media):
        row = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(username IS NOT NULL AND username!=''),0), "
            "COALESCE(SUM(author_id IS NOT NULL),0), COALESCE(SUM(like_count IS NOT NULL),0) "
            "FROM comments WHERE media_id=?", (media,)).fetchone()
        return dict(zip(("comments", "with_username", "with_author_id", "with_like_count"), row))

    def upsert(self, table, key, facts):
        """Counters move, so a second observation replaces the first and dates it."""
        row = {k: v for k, v in facts.items() if v is not None}
        row["observed_at"] = utcnow()
        columns = list(row)
        updates = ",".join(f"{c}=excluded.{c}" for c in columns if c != key)
        self.db.execute(
            f"INSERT INTO {table}({','.join(columns)}) VALUES({','.join('?' for _ in columns)}) "
            f"ON CONFLICT({key}) DO UPDATE SET {updates}", list(row.values()))

    def save_profile(self, facts):
        with self.db:
            self.upsert("profiles", "username", facts)

    def save_media(self, facts):
        with self.db:
            self.upsert("media", "media_id", facts)

    def run(self, run_id, media, metrics):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?)", (run_id, media, json.dumps(metrics)))

    def close(self):
        self.db.close()
