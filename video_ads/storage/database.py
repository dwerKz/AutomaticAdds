"""SQLite persistence (users, projects, analytics, jobs, approvals, pipeline runs).

`db()` is a context manager that commits on success, rolls back on error and ALWAYS closes the
connection. (`with sqlite3.connect(...)` alone only manages the transaction and leaked one open
connection per call.) The schema is created lazily the first time a database file is used, so
every entry point (Streamlit, tests, scripts) works without having to remember to call init_db()."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from video_ads.config import SETTINGS


log = logging.getLogger(__name__)

DB_PATH = Path(SETTINGS.db_path)
PBKDF2_ROUNDS = 210_000
DEFAULT_PLACEHOLDER_PASSWORD = "change-this-password"

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY,password_hash TEXT NOT NULL,role TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY AUTOINCREMENT,username TEXT,name TEXT,version INTEGER,payload TEXT,created_at REAL)",
    "CREATE TABLE IF NOT EXISTS analytics(id INTEGER PRIMARY KEY AUTOINCREMENT,username TEXT,payload TEXT,created_at REAL)",
    "CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY AUTOINCREMENT,username TEXT,kind TEXT,status TEXT,payload TEXT,result TEXT,error TEXT,attempts INTEGER DEFAULT 0,created_at REAL,updated_at REAL)",
    "CREATE TABLE IF NOT EXISTS approvals(item_id TEXT PRIMARY KEY,status TEXT,user TEXT,note TEXT,updated_at REAL)",
    "CREATE TABLE IF NOT EXISTS pipeline_runs(run_id TEXT PRIMARY KEY,campaign_id TEXT,state TEXT,attempts INTEGER,error TEXT,updated_at REAL)",
    "CREATE TABLE IF NOT EXISTS login_attempts(username TEXT PRIMARY KEY,failures INTEGER,locked_until REAL)",
    "CREATE TABLE IF NOT EXISTS spend(scope TEXT,kind TEXT,amount REAL,at REAL)",
    "CREATE TABLE IF NOT EXISTS drafts(username TEXT PRIMARY KEY,payload TEXT,updated_at REAL)",
    "CREATE TABLE IF NOT EXISTS voices(sample TEXT PRIMARY KEY,voice_id TEXT)",
    "CREATE INDEX IF NOT EXISTS idx_projects_user ON projects(username,name,version)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(username,created_at)",
)

_schema_lock = threading.Lock()
_schema_ready: set[str] = set()


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:  # e.g. network file systems without WAL support
        pass
    return conn


def _ensure_schema() -> None:
    key = str(DB_PATH.resolve())
    if key in _schema_ready:
        return
    with _schema_lock:
        if key in _schema_ready:
            return
        conn = _connect()
        try:
            for stmt in _SCHEMA:
                conn.execute(stmt)
            conn.commit()
        finally:
            conn.close()
        _schema_ready.add(key)


@contextmanager
def db():
    """Yield a connection; commit on success, roll back on error, always close."""
    _ensure_schema()
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return salt.hex() + ":" + digest.hex()


def password_ok(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split(":", 1)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS)
        return hmac.compare_digest(actual.hex(), digest)
    except Exception:
        return False


_init_done: set[str] = set()


def init_db() -> None:
    """Create the schema and keep the admin account in sync with ADMIN_USERNAME / ADMIN_PASSWORD.

    Runs the (slow, PBKDF2-based) admin sync once per process and database file, so calling it on
    every Streamlit rerun is cheap.
    """
    key = str(DB_PATH.resolve())
    if key in _init_done:
        return
    _ensure_schema()
    user, pwd = SETTINGS.admin_username, SETTINGS.admin_password
    if pwd:
        if pwd == DEFAULT_PLACEHOLDER_PASSWORD:
            log.warning("ADMIN_PASSWORD still has the placeholder value from .env.example - change it.")
        with db() as c:
            row = c.execute("SELECT password_hash FROM users WHERE username=?", (user,)).fetchone()
            if row is None:
                c.execute("INSERT INTO users VALUES(?,?,?)", (user, password_hash(pwd), "admin"))
            elif not password_ok(pwd, row[0]):
                # .env is the source of truth: a changed ADMIN_PASSWORD must take effect.
                c.execute("UPDATE users SET password_hash=? WHERE username=?", (password_hash(pwd), user))
    _init_done.add(key)


def _password_matches(username: str, password: str) -> bool:
    with db() as c:
        row = c.execute("SELECT password_hash FROM users WHERE username=?", (username,)).fetchone()
    return bool(row and password_ok(password, row[0]))


MAX_LOGIN_FAILURES = 5
LOCK_SECONDS = 300


def _attempt_key(username: str, client: str) -> str:
    return f"{username}|{client}" if client else username


def seconds_locked(username: str, client: str = "") -> int:
    with db() as c:
        row = c.execute("SELECT locked_until FROM login_attempts WHERE username=?",
                        (_attempt_key(username, client),)).fetchone()
    return max(0, int((row[0] or 0) - time.time() + 0.999)) if row else 0


def authenticate(username: str, password: str, client: str = "") -> bool:
    """Check the password. Repeated failures lock that user for that client address, not for everyone."""
    if seconds_locked(username, client):
        return False
    ok, key = _password_matches(username, password), _attempt_key(username, client)
    with db() as c:
        if ok:
            c.execute("DELETE FROM login_attempts WHERE username=?", (key,))
        else:
            row = c.execute("SELECT failures FROM login_attempts WHERE username=?", (key,)).fetchone()
            failures = (row[0] if row else 0) + 1
            locked = time.time() + LOCK_SECONDS if failures >= MAX_LOGIN_FAILURES else 0
            c.execute("INSERT OR REPLACE INTO login_attempts VALUES(?,?,?)", (key, 0 if locked else failures, locked))
    return ok


def save_draft(username: str, payload) -> None:
    with db() as c:
        c.execute("INSERT OR REPLACE INTO drafts VALUES(?,?,?)",
                  (username, json.dumps(payload, ensure_ascii=False, default=str), time.time()))


def load_draft(username: str) -> str | None:
    with db() as c:
        row = c.execute("SELECT payload FROM drafts WHERE username=?", (username,)).fetchone()
    return row[0] if row else None


def get_voice(sample: str) -> str | None:
    with db() as c:
        row = c.execute("SELECT voice_id FROM voices WHERE sample=?", (sample,)).fetchone()
    return row[0] if row else None


def save_voice(sample: str, voice_id: str) -> None:
    with db() as c:
        c.execute("INSERT OR REPLACE INTO voices VALUES(?,?)", (sample, voice_id))


def forget_voice(sample: str) -> None:
    with db() as c:
        c.execute("DELETE FROM voices WHERE sample=?", (sample,))


def save_project(username: str, name: str, payload) -> int:
    with db() as c:
        version = (c.execute(
            "SELECT COALESCE(MAX(version),0) FROM projects WHERE username=? AND name=?", (username, name)
        ).fetchone()[0] or 0) + 1
        c.execute(
            "INSERT INTO projects(username,name,version,payload,created_at) VALUES(?,?,?,?,?)",
            (username, name, version, json.dumps(payload, ensure_ascii=False, default=str), time.time()),
        )
    return version


def load_projects(username: str):
    with db() as c:
        return c.execute(
            "SELECT id,name,payload,created_at,version FROM projects WHERE username=? ORDER BY created_at DESC",
            (username,),
        ).fetchall()


def save_analytics(username: str, rows) -> None:
    with db() as c:
        c.execute(
            "INSERT INTO analytics(username,payload,created_at) VALUES(?,?,?)",
            (username, json.dumps(rows, ensure_ascii=False, default=str), time.time()),
        )


def create_job(username: str, kind: str, payload) -> int:
    now = time.time()
    with db() as c:
        cur = c.execute(
            "INSERT INTO jobs(username,kind,status,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (username, kind, "queued", json.dumps(payload, ensure_ascii=False, default=str), now, now),
        )
        return cur.lastrowid


def get_job(job_id: int):
    with db() as c:
        return c.execute(
            "SELECT id,username,kind,status,payload,result,error,attempts FROM jobs WHERE id=?", (job_id,)
        ).fetchone()


def update_job(job_id: int, status: str, result=None, error=None, attempts=None) -> None:
    """Update a job. Fields left as None are not touched."""
    sets, params = ["status=?", "updated_at=?"], [status, time.time()]
    if result is not None:
        sets.append("result=?")
        params.append(json.dumps(result, ensure_ascii=False, default=str))
    if error is not None:
        sets.append("error=?")
        params.append(str(error))
    if attempts is not None:
        sets.append("attempts=?")
        params.append(int(attempts))
    params.append(job_id)
    with db() as c:
        c.execute(f"UPDATE jobs SET {','.join(sets)} WHERE id=?", params)


def load_jobs(username: str, limit: int = 100):
    with db() as c:
        return c.execute(
            "SELECT id,kind,status,result,error,attempts,created_at,updated_at FROM jobs "
            "WHERE username=? ORDER BY created_at DESC LIMIT ?",
            (username, limit),
        ).fetchall()
