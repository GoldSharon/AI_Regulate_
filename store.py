import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parent
BUCKETS = {'source', 'finding', 'control', 'data_use', 'task', 'audit', 'handbook', 'monitor',
           'register_head', 'register_snapshot', 'register_proposal'}


def backend():
    return 'PostgreSQL' if os.getenv('DATABASE_URL') else 'SQLite'


class Store:
    def __init__(self, connection, postgres):
        self.connection = connection
        self.postgres = postgres

    def sql(self, query):
        return query.replace('?', '%s') if self.postgres else query

    def execute(self, query, args=()):
        return self.connection.execute(self.sql(query), args)

    def init(self):
        self.execute('CREATE TABLE IF NOT EXISTS cw_records (bucket TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(bucket,id))')
        blob = 'BYTEA' if self.postgres else 'BLOB'
        self.execute(f'CREATE TABLE IF NOT EXISTS cw_documents (id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, content {blob} NOT NULL)')
        self.execute('CREATE TABLE IF NOT EXISTS cw_publications (monitor_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, first_seen TEXT NOT NULL, is_new INTEGER NOT NULL, PRIMARY KEY(monitor_id,url))')

    def get(self, bucket, key):
        row = self.execute('SELECT payload FROM cw_records WHERE bucket=? AND id=?', (bucket, str(key))).fetchone()
        return json.loads(row[0]) if row else None

    def items(self, bucket):
        return [json.loads(row[0]) for row in self.execute('SELECT payload FROM cw_records WHERE bucket=? ORDER BY id', (bucket,))]

    def put(self, bucket, key, value, *, new=False):
        if bucket not in BUCKETS:
            raise ValueError('Unknown record collection')
        sql = 'INSERT INTO cw_records(bucket,id,payload) VALUES(?,?,?)'
        if not new and bucket not in {'audit', 'handbook', 'register_snapshot'}:
            sql += ' ON CONFLICT(bucket,id) DO UPDATE SET payload=excluded.payload'
        self.execute(sql, (bucket, str(key), json.dumps(value, ensure_ascii=False)))

    def handbook(self):
        row = self.execute("SELECT payload FROM cw_records WHERE bucket='handbook' ORDER BY CAST(id AS INTEGER) DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None

    def event(self, finding_id, event, actor, detail, **changes):
        at = datetime.now(timezone.utc).isoformat(timespec='microseconds')
        self.put('audit', at + '-' + uuid4().hex, dict(finding_id=finding_id, event=event, actor=actor, at=at, detail=detail, **changes), new=True)


@contextmanager
def transaction(write=False):
    url = os.getenv('DATABASE_URL')
    if url:
        import psycopg
        connection = psycopg.connect(url, connect_timeout=5)
    else:
        path = Path(os.getenv('CLAUSEWORK_DB', ROOT / '.state' / 'workspace.sqlite3'))
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=25)
    try:
        db = Store(connection, bool(url))
        if url and write:
            db.execute('SELECT pg_advisory_xact_lock(482903181)')
        elif url:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        else:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield db
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()
