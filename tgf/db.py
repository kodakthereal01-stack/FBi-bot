"""SQLite storage. Everything adjustable lives in the kv table, so nothing needs a code change."""
import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at INT, actor INT, actor_name TEXT, action TEXT,
  target TEXT, detail TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS records(id INTEGER PRIMARY KEY, uid INT, kind TEXT, reason TEXT, by INT, at INT,
  expires INT, removed_by INT, removed_at INT, deployment_id INT);
CREATE TABLE IF NOT EXISTS ranklog(id INTEGER PRIMARY KEY, uid INT, old INT, new INT, by INT, reason TEXT, at INT);
CREATE TABLE IF NOT EXISTS deployments(id INTEGER PRIMARY KEY, title TEXT, details TEXT, starts INT, deadline INT,
  host INT, status TEXT DEFAULT 'open', created INT, ended INT);
CREATE TABLE IF NOT EXISTS recipients(dep INT, uid INT, status TEXT DEFAULT 'pending', acked_at INT, dm_msg INT,
  dm_failed INT DEFAULT 0, reminders INT DEFAULT 0, excuse TEXT, review TEXT, review_reason TEXT,
  reviewed_by INT, reviewed_at INT, PRIMARY KEY(dep, uid));
CREATE TABLE IF NOT EXISTS operations(id INTEGER PRIMARY KEY, name TEXT, details TEXT, starts INT, host INT,
  status TEXT DEFAULT 'planned', channel INT, msg INT, created INT, ended INT);
CREATE TABLE IF NOT EXISTS rallies(id INTEGER PRIMARY KEY, title TEXT, details TEXT, host INT, needed INT,
  status TEXT DEFAULT 'voting', channel INT, msg INT, created INT, ended INT);
CREATE TABLE IF NOT EXISTS votes(rally INT, uid INT, vote TEXT, PRIMARY KEY(rally, uid));
CREATE TABLE IF NOT EXISTS loa(id INTEGER PRIMARY KEY, uid INT, start INT, end INT, reason TEXT,
  status TEXT DEFAULT 'pending', by INT, at INT);
CREATE TABLE IF NOT EXISTS blacklist(id INTEGER PRIMARY KEY, uid INT, name TEXT, reason TEXT, evidence TEXT,
  by INT, at INT, removed_by INT, removed_at INT);
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, uid INT, text TEXT, by INT, at INT);
CREATE TABLE IF NOT EXISTS recruits(id INTEGER PRIMARY KEY, uid INT, name TEXT, recruiter INT,
  status TEXT DEFAULT 'applied', notes TEXT, at INT, updated INT);
CREATE TABLE IF NOT EXISTS awards(id INTEGER PRIMARY KEY, uid INT, name TEXT, reason TEXT, by INT, at INT);
CREATE TABLE IF NOT EXISTS activity(uid INT, day TEXT, messages INT DEFAULT 0, voice INT DEFAULT 0,
  PRIMARY KEY(uid, day));
CREATE TABLE IF NOT EXISTS names(uid INT PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, uid INT, csrf TEXT, expires INT);
"""


def now():
    return int(time.time())


class DB:
    def __init__(self, path=None):
        if path is None:
            folder = os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or os.path.dirname(os.path.abspath(__file__))
            path = os.path.join(folder, "tgf.db")
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)

    def run(self, sql, *args):
        with self.con:
            return self.con.execute(sql, args)

    def all(self, sql, *args):
        return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def insert(self, table, **values):
        # table and column names only ever come from code, never from user input
        cols, marks = ",".join(values), ",".join("?" * len(values))
        return self.run(f"INSERT INTO {table}({cols}) VALUES({marks})", *values.values()).lastrowid

    def get(self, key, default=None):
        r = self.one("SELECT value FROM kv WHERE key=?", key)
        return json.loads(r["value"]) if r else default

    def put(self, key, value):
        self.run("INSERT OR REPLACE INTO kv VALUES(?,?)", key, json.dumps(value))
