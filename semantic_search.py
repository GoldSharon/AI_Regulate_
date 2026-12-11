"""Exact pgvector search: isolated snapshot cache or authoritative published index."""

import hashlib
import json
import math
import os
from contextlib import contextmanager
from itertools import islice
from urllib.parse import urlsplit

import httpx


_DIMENSIONS = 1536
_WINDOW, _OVERLAP, _BATCH = 1024, 128, 32
_TABLE = 'public.cw_semantic_rule_chunks_azure_1536_v1'
_SCHEMA_LOCK = 728264513
_KEYS = 'unnest(%s::text[], %s::text[], %s::text[]) AS snapshot(rule_id, version, content_hash)'


class SnapshotChanged(RuntimeError):
    """The supplied handbook snapshot is no longer current; restart the read."""


def embedding_deployment():
    return os.getenv('AZURE_OPENAI_EMBEDDING_DEPLOYMENT', 'text-embedding-ada-002').strip()


def _azure_config():
    base = os.getenv('AZURE_OPENAI_BASE_URL', '').strip().rstrip('/')
    parsed = urlsplit(base)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path != '/openai/v1'):
        raise RuntimeError('Set AZURE_OPENAI_BASE_URL to the Azure HTTPS /openai/v1 endpoint.')
    model, key = embedding_deployment(), os.getenv('AZURE_OPENAI_API_KEY', '').strip()
    if not model or not key:
        raise RuntimeError('Azure embeddings require AZURE_OPENAI_API_KEY and a nonempty AZURE_OPENAI_EMBEDDING_DEPLOYMENT.')
    return base + '/embeddings', model, key


def _fingerprint(endpoint, model):
    identity = ['azure-openai-v1', endpoint, model, _DIMENSIONS, 'regulator-title-text-v1', 'char-windows-v1', _WINDOW, _OVERLAP]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _windows(text):
    for start in range(0, len(text), _WINDOW - _OVERLAP):
        window = text[start:start + _WINDOW]
        if window.strip():
            yield window
        if start + _WINDOW >= len(text):
            break


def _embed(client, endpoint, model, inputs):
    from observability import embedding_span

    with embedding_span(model, len(inputs)) as record:
        try:
            response = client.post(endpoint, json={'model': model, 'input': inputs, 'encoding_format': 'float'})
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f'Azure embeddings returned HTTP {exc.response.status_code}; check the embedding deployment and access.') from None
        except httpx.HTTPError:
            raise RuntimeError('Azure embedding request failed; check connectivity and retry.') from None
        try:
            payload = response.json()
            rows = payload['data']
            if not isinstance(rows, list) or len(rows) != len(inputs):
                raise ValueError
            vectors = [None] * len(inputs)
            for row in rows:
                index, vector = row['index'], row['embedding']
                if (type(index) is not int or not 0 <= index < len(inputs) or vectors[index] is not None
                        or not isinstance(vector, list) or len(vector) != _DIMENSIONS or not any(vector)
                        or not all(type(value) in (int, float) and math.isfinite(value) for value in vector)):
                    raise ValueError
                vectors[index] = json.dumps(vector, separators=(',', ':'), allow_nan=False)
            tokens = payload.get('usage', {}).get('prompt_tokens')
            if tokens is not None and (type(tokens) is not int or tokens < 0):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            raise RuntimeError('Azure returned invalid embeddings; expected one finite nonzero 1536D vector per input.') from None
        record(_DIMENSIONS, tokens)
        return vectors


def _ensure_tables(db, table, state=None):
    with db.transaction():
        if db.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0]:
            return
        db.execute('SELECT pg_advisory_xact_lock(%s)', (_SCHEMA_LOCK,))
        db.execute('CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public')
        db.execute(f'''CREATE TABLE IF NOT EXISTS {table} (
            model_fingerprint text NOT NULL, rule_id text NOT NULL, version text NOT NULL, content_hash text NOT NULL,
            chunk integer NOT NULL, embedding public.vector({_DIMENSIONS}) NOT NULL,
            PRIMARY KEY(model_fingerprint, rule_id, version, content_hash, chunk))''')
        if state:
            db.execute(f'''CREATE TABLE IF NOT EXISTS {state} (
                singleton boolean PRIMARY KEY CHECK (singleton), edition integer NOT NULL, model_fingerprint text NOT NULL)''')


@contextmanager
def _connection(url, *, autocommit=False):
    if not url or not url.strip():
        raise RuntimeError('Semantic search requires an explicit PostgreSQL connection URL.')
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError('Semantic search requires psycopg; install requirements.txt.') from exc
    try:
        with psycopg.connect(url, connect_timeout=5, autocommit=autocommit,
                             options='-c search_path=pg_catalog,public -c statement_timeout=15000') as db:
            db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
            yield db
    except psycopg.Error:
        raise RuntimeError('Semantic search database unavailable; check PostgreSQL connectivity, pgvector and cache permissions.') from None


def _client(api_key):
    return httpx.Client(headers={'api-key': api_key}, timeout=httpx.Timeout(45, connect=7), follow_redirects=False)


def _documents(rules):
    passages, documents = {}, {}
    for rule in rules:
        title, text, regulator = rule.get('title') or '', rule['text'], rule.get('regulator')
        content = [regulator, title, text]
        digest = hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()
        key = (rule['rule_id'], json.dumps(rule['version']), digest)
        documents[key] = '\n'.join(part for part in content if part)
        passages[key] = {'rule_id': rule['rule_id'], 'version': rule['version'], 'text': text, 'title': title}
        if regulator is not None:
            passages[key]['regulator'] = regulator
    return passages, documents


def _key_arrays(keys):
    return tuple([key[column] for key in keys] for column in range(3))


def _joined(table):
    return f' FROM {table} AS cache JOIN {_KEYS} USING (rule_id, version, content_hash) WHERE cache.model_fingerprint = %s'


def _batches(documents, cached, fingerprint, client, endpoint, model):
    missing = ((key, chunk, window) for key in sorted(documents.keys() - cached)
               for chunk, window in enumerate(_windows(documents[key])))
    while batch := list(islice(missing, _BATCH)):
        vectors = _embed(client, endpoint, model, [window for _, _, window in batch])
        yield [(fingerprint, *key, chunk, vector) for (key, chunk, _), vector in zip(batch, vectors, strict=True)]


def _insert(db, table, batch):
    with db.cursor() as cursor:
        cursor.executemany(f'''INSERT INTO {table} (model_fingerprint, rule_id, version, content_hash, chunk, embedding)
            VALUES (%s,%s,%s,%s,%s,%s::public.vector) ON CONFLICT DO NOTHING''', batch)


def _rank(db, table, passages, fingerprint, query_vector, limit):
    rows = db.execute('SELECT rule_id, version, content_hash, min(cache.embedding <=> %s::public.vector) AS distance'
                      + _joined(table) + ''' GROUP BY rule_id, version, content_hash
                      ORDER BY distance, cache.rule_id COLLATE "C", version, content_hash LIMIT %s''',
                      (query_vector, *_key_arrays(passages), fingerprint, min(limit, len(passages)))).fetchall()
    return [dict(passages[(rule_id, version, digest)], similarity=1.0 - distance) for rule_id, version, digest, distance in rows]


def search(url, rules, query, limit=5) -> list[dict]:
    """Rank an arbitrary normalized snapshot. This cache never writes to the published index."""
    if type(limit) is not int:
        raise ValueError('limit must be an integer')
    if limit <= 0 or not query.strip() or not rules:
        return []
    passages, documents = _documents(rules)
    if not passages:
        return []
    with _connection(url) as db:
        endpoint, model, api_key = _azure_config()
        fingerprint = _fingerprint(endpoint, model)
        _ensure_tables(db, _TABLE)
        cached = set(db.execute('SELECT DISTINCT rule_id, version, content_hash' + _joined(_TABLE),
                                (*_key_arrays(passages), fingerprint)).fetchall())
        with _client(api_key) as client:
            for batch in _batches(documents, cached, fingerprint, client, endpoint, model):
                _insert(db, _TABLE, batch)
            query_vector, = _embed(client, endpoint, model, [query.strip()[:2000]])
        return _rank(db, _TABLE, passages, fingerprint, query_vector, limit)


def search_current(url, rules, query, limit=5) -> list[dict]:
    """Rank the full normalized current handbook, or raise SnapshotChanged on publication races."""
    from semantic_index import search_published

    return search_published(url, rules, query, limit)
