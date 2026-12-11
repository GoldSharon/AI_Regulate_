"""Maintain the published index. Immutable handbook editions are the durable work queue:
only the newest committed edition matters. The checkpoint advances with its chunks.
"""

import asyncio
import logging
import os

import semantic_search as semantic
from store import Store


_ACTIVE = 'public.cw_semantic_active_chunks_azure_1536_v1'
_STATE = 'public.cw_semantic_active_checkpoint_v1'
_PUBLICATION_LOCK = 728264514
_POLL_SECONDS = 3


def invalidate_publication(store, rule_id):
    """Inside the handbook write transaction: no Azure, schema creation or worker dependency."""
    if store.postgres:
        store.execute('SELECT pg_advisory_xact_lock(?)', (_PUBLICATION_LOCK,))
        if store.execute('SELECT to_regclass(?)', (_ACTIVE,)).fetchone()[0]:
            store.execute(f'DELETE FROM {_ACTIVE} WHERE rule_id=?', (rule_id,))


def _lock(db, *, shared):
    function = 'pg_advisory_xact_lock_shared' if shared else 'pg_advisory_xact_lock'
    db.execute(f'SELECT {function}(%s)', (_PUBLICATION_LOCK,))


def _edition(db):
    latest = db.execute("SELECT CAST(id AS integer) FROM cw_records WHERE bucket='handbook' ORDER BY 1 DESC LIMIT 1").fetchone()
    if not latest:
        raise RuntimeError('No published handbook; initialize the workflow before indexing.')
    return latest[0]


def _checkpoint(db):
    return db.execute(f'SELECT edition, model_fingerprint FROM {_STATE} WHERE singleton').fetchone()


def _check_snapshot(expected, current):
    if (len(expected) != len(current) or any(not isinstance(row, dict) or type(row.get('version')) not in (int, str)
                                             or not isinstance(row.get('rule_id'), str) for row in expected)
            or {row['rule_id']: row for row in expected} != current):
        raise semantic.SnapshotChanged('The handbook snapshot is not current. Reload the published handbook and retry.')


def _install(db, target, passages, batches):
    edition, fingerprint = target
    db.execute(f'''DELETE FROM {_ACTIVE} AS active WHERE model_fingerprint <> %s OR NOT EXISTS
        (SELECT 1 FROM {semantic._KEYS} WHERE (snapshot.rule_id, snapshot.version, snapshot.content_hash) =
        (active.rule_id, active.version, active.content_hash))''', (fingerprint, *semantic._key_arrays(passages)))
    for batch in batches:
        semantic._insert(db, _ACTIVE, batch)
    db.execute(f'''INSERT INTO {_STATE} (singleton, edition, model_fingerprint) VALUES (true,%s,%s)
        ON CONFLICT (singleton) DO UPDATE SET edition=excluded.edition, model_fingerprint=excluded.model_fingerprint''', target)


def _run(url, expected=None, query='', limit=0):
    from assistants import _snapshot

    with semantic._connection(url, autocommit=True) as db:
        endpoint, model, api_key = semantic._azure_config()
        fingerprint = semantic._fingerprint(endpoint, model)
        semantic._ensure_tables(db, _ACTIVE, _STATE)
        with db.transaction():
            _lock(db, shared=True)
            edition = _edition(db)
            target = (edition, fingerprint)
            previous = _checkpoint(db)
            if expected is None and previous == target:
                return edition
            handbook = Store(db, True).handbook()
            current = _snapshot(handbook['rules'])
            if expected is not None:
                _check_snapshot(expected, current)
            if previous != target:
                cached = set(db.execute(f'''SELECT DISTINCT rule_id, version, content_hash FROM {_ACTIVE}
                    WHERE model_fingerprint=%s''', (fingerprint,)).fetchall())

        passages, documents = semantic._documents(current.values())
        batches, query_vector = [], None
        if previous != target or (query and limit > 0 and passages):
            with semantic._client(api_key) as client:
                if previous != target:
                    batches = list(semantic._batches(documents, cached, fingerprint, client, endpoint, model))
                if query and limit > 0 and passages:
                    query_vector, = semantic._embed(client, endpoint, model, [query[:2000]])

        with db.transaction():
            _lock(db, shared=previous == target)
            if _edition(db) != edition:
                raise semantic.SnapshotChanged('Handbook changed during indexing or search. Reload the published handbook and retry.')
            applied = _checkpoint(db)
            if applied != target:
                if applied != previous:
                    raise RuntimeError('The active embedding deployment changed. Retry the search.')
                _install(db, target, passages, batches)
            if expected is None:
                return edition
            if query_vector is None:
                return []
            hits = semantic._rank(db, _ACTIVE, passages, fingerprint, query_vector, limit)
            if len(hits) != min(limit, len(passages)):
                raise RuntimeError('The published semantic index is incomplete.')
            return hits


def sync_current(url):
    """Reconcile once, without a query, and return the committed edition indexed."""
    return _run(url)


def search_published(url, rules, query, limit):
    if type(limit) is not int:
        raise ValueError('limit must be an integer')
    return _run(url, list(rules), query.strip(), limit)


async def worker(stop):
    """Start after workflow.initialize(); set the asyncio.Event and await the task to stop."""
    url = os.getenv('DATABASE_URL')
    if not url:
        return
    delay = _POLL_SECONDS
    while not stop.is_set():
        try:
            await asyncio.to_thread(sync_current, url)
            delay = _POLL_SECONDS
        except semantic.SnapshotChanged:
            delay = _POLL_SECONDS
        except Exception:
            logging.getLogger(__name__).exception('Published semantic index synchronization failed; will retry')
            delay = min(60, delay * 2)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
