"""Opt into live Azure inference with SEMANTIC_SEARCH_TEST_DOCKER=1 and SEMANTIC_SEARCH_TEST_AZURE=1."""

import json
import math
import os
import secrets
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

import httpx


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import semantic_search as semantic


def rule(rule_id, text, **fields):
    return {'rule_id': rule_id, 'version': 1, 'text': text, 'title': '', **fields}


class SemanticSearchTests(unittest.TestCase):
    def test_azure_contract_wraps_request_and_reorders_results(self):
        events = []

        @contextmanager
        def span(model, count):
            events.append(('start', model, count))
            yield lambda *metrics: events.append(metrics)
            events.append('finish')

        def respond(request):
            events.append('post')
            self.assertEqual(request.method, 'POST')
            self.assertEqual(json.loads(request.content), {'model': 'custom', 'input': ['one', 'two'], 'encoding_format': 'float'})
            return httpx.Response(200, json={'data': [{'index': index, 'embedding': [index + 1] * 1536} for index in (1, 0)],
                                             'usage': {'prompt_tokens': 7}})

        with patch('observability.embedding_span', span), httpx.Client(transport=httpx.MockTransport(respond)) as client:
            vectors = semantic._embed(client, 'https://example.invalid/openai/v1/embeddings', 'custom', ['one', 'two'])
        self.assertEqual([json.loads(vector)[0] for vector in vectors], [1, 2])
        self.assertEqual(events, [('start', 'custom', 2), 'post', (1536, 7), 'finish'])

    def test_bad_batches_fail_closed_without_recording_success(self):
        good = {'index': 0, 'embedding': [1] * 1536}
        for rows in ([], [good, good], [dict(good, index=True)], [dict(good, index=1)], [dict(good, embedding=[1] * 384)],
                     [dict(good, embedding=[0] * 1536)], [dict(good, embedding=[False] * 1536)],
                     [dict(good, embedding=[float('nan')] * 1536)], [dict(good, embedding=['not a number'] * 1536)]):
            inputs = ['private input'] * max(1, len(rows))
            response = httpx.Response(200, content=json.dumps({'data': rows}), request=httpx.Request('POST', 'https://example.invalid'))
            with patch('observability.embedding_span') as span, self.assertRaisesRegex(RuntimeError, 'invalid embeddings'):
                semantic._embed(Mock(post=Mock(return_value=response)), 'unused', 'custom', inputs)
            span.return_value.__enter__.return_value.assert_not_called()

    def test_provider_failure_is_sanitized_and_not_retried(self):
        for status in (302, 401, 404, 429, 503):
            response = httpx.Response(status, text='private Azure response', request=httpx.Request('POST', 'https://private.invalid'))
            client = Mock(post=Mock(return_value=response))
            with patch('observability.embedding_span'), self.assertRaisesRegex(RuntimeError, str(status)) as caught:
                semantic._embed(client, 'unused', 'custom', ['private input'])
            self.assertNotIn('private', str(caught.exception))
            client.post.assert_called_once()

    def test_explicit_config_and_cache_identity(self):
        base = 'https://resource.example/openai/v1'
        with patch.dict(os.environ, {'AZURE_OPENAI_BASE_URL': base + '/', 'AZURE_OPENAI_API_KEY': 'dummy'}, clear=True):
            self.assertEqual(semantic._azure_config(), (base + '/embeddings', 'text-embedding-ada-002', 'dummy'))
            os.environ['AZURE_OPENAI_EMBEDDING_DEPLOYMENT'] = 'custom'
            endpoint, model, _ = semantic._azure_config()
            original = semantic._fingerprint(endpoint, model)
            for other in ((endpoint + '-other', model), (endpoint, 'other')):
                self.assertNotEqual(original, semantic._fingerprint(*other))
            with patch.object(semantic, '_WINDOW', 512):
                self.assertNotEqual(original, semantic._fingerprint(endpoint, model))
            for setting, value in (('AZURE_OPENAI_BASE_URL', 'http://resource.example/openai/v1'),
                                   ('AZURE_OPENAI_BASE_URL', base + '?key=dummy'), ('AZURE_OPENAI_API_KEY', ''),
                                   ('AZURE_OPENAI_EMBEDDING_DEPLOYMENT', ' ')):
                with patch.dict(os.environ, {setting: value}), self.assertRaisesRegex(RuntimeError, 'AZURE_OPENAI'):
                    semantic._azure_config()

    def test_empty_work_does_not_require_model_or_db(self):
        rules = [rule('one', 'Some text.')]
        for snapshot, query, limit in (([], 'query', 5), (rules, '  ', 5), (rules, 'query', 0)):
            with self.subTest(snapshot=snapshot, query=query, limit=limit):
                self.assertEqual(semantic.search(None, snapshot, query, limit), [])

    def test_missing_database_never_uses_environment_or_fallback(self):
        with patch.dict(os.environ, {'DATABASE_URL': 'not-for-tests'}), self.assertRaisesRegex(RuntimeError, 'connection URL'):
            semantic.search('', [rule('one', 'Some text.')], 'some')

    def test_missing_dependencies_give_actionable_errors(self):
        with patch.dict(sys.modules, {'psycopg': None}), self.assertRaisesRegex(RuntimeError, 'psycopg'):
            semantic.search('not-a-dsn', [rule('one', 'Some text.')], 'some')


class DisposablePostgres:
    @classmethod
    def setUpClass(cls):
        import psycopg

        super().setUpClass()
        password = secrets.token_hex(24)
        container = subprocess.check_output([
            'docker', 'run', '-d', '--rm', '--tmpfs', '/var/lib/postgresql/data', '-p', '127.0.0.1::5432',
            '-e', 'POSTGRES_PASSWORD', 'pgvector/pgvector:0.8.2-pg17-bookworm',
        ], text=True, env={**os.environ, 'POSTGRES_PASSWORD': password}).strip()
        cls.addClassCleanup(subprocess.run, ['docker', 'rm', '-f', container], check=True, stdout=subprocess.DEVNULL)
        port = subprocess.check_output(['docker', 'port', container, '5432/tcp'], text=True).strip().split(':')[-1]
        cls.url = f'postgresql://postgres:{password}@127.0.0.1:{port}/postgres'
        deadline = time.monotonic() + 45
        while True:
            try:
                psycopg.connect(cls.url, connect_timeout=2).close()
                break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Disposable PostgreSQL did not become ready.') from None
                time.sleep(0.25)


@unittest.skipUnless(os.getenv('SEMANTIC_SEARCH_TEST_DOCKER') == os.getenv('SEMANTIC_SEARCH_TEST_AZURE') == '1',
                     'requires disposable Docker and explicit live Azure opt-in')
class PgvectorTests(DisposablePostgres, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg

        semantic._azure_config()
        super().setUpClass()
        with psycopg.connect(cls.url) as db:
            db.execute('CREATE EXTENSION vector WITH SCHEMA public')
            db.execute('CREATE TABLE public.cw_semantic_rule_chunks_v1 (embedding public.vector(384))')
            db.execute('INSERT INTO public.cw_semantic_rule_chunks_v1 VALUES (%s::public.vector)', (json.dumps([1] * 384),))

    def test_paraphrase_top_k_ties_and_verbatim_metadata(self):
        import psycopg

        first = rule('a', '  Keep login credentials secret.  ', title='Account security', regulator='RBI', version='01')
        second = dict(first, rule_id='b')
        others = [rule(f'warehouse-{idx}', 'Inspect forklift brakes before moving pallets.') for idx in range(5)]
        query = 'How should I safeguard my password?'
        rules = [*others, second, first]
        results = semantic.search(self.url, rules, query)
        self.assertEqual(len(results), 5)
        self.assertEqual([row['rule_id'] for row in results[:2]], ['a', 'b'])
        self.assertEqual({key: results[0][key] for key in first}, first)
        self.assertGreater(results[0]['similarity'], results[2]['similarity'])
        self.assertEqual(results[0]['similarity'], results[1]['similarity'])
        with patch.object(semantic, '_embed', wraps=semantic._embed) as embed:
            self.assertEqual(semantic.search(self.url, rules, query, 1), results[:1])
            self.assertEqual([call.args[-1] for call in embed.call_args_list], [[query]])
        with psycopg.connect(self.url) as db:
            dims, norm = db.execute(f'''SELECT vector_dims(embedding), vector_norm(embedding)
                FROM {semantic._TABLE} WHERE rule_id = 'a' ''').fetchone()
            self.assertEqual(dims, 1536)
            self.assertTrue(math.isfinite(norm) and norm > 0)
            self.assertEqual(db.execute('SELECT vector_dims(embedding) FROM public.cw_semantic_rule_chunks_v1').fetchall(), [(384,)])

    def test_long_rule_matches_on_tail_and_is_returned_once(self):
        query = 'Keep login credentials secret.'
        prefix = 'Inspect forklift brakes before moving pallets. ' * 160
        long_rule = rule('long', prefix + (query + ' ') * 64)
        unrelated = rule('short', prefix[:100])
        results = semantic.search(self.url, [unrelated, long_rule], query)
        self.assertEqual([hit['rule_id'] for hit in results], ['long', 'short'])
        self.assertEqual(results[0]['text'], long_rule['text'])
        self.assertGreater(results[0]['similarity'], results[1]['similarity'])

    def test_failed_batch_rolls_back_without_polluting_cache(self):
        import psycopg

        real_embed = semantic._embed
        calls = []

        def fail_second(client, endpoint, model, inputs):
            calls.append(inputs)
            if len(calls) > 1:
                raise RuntimeError('second batch failed')
            return real_embed(client, endpoint, model, inputs)

        with patch.object(semantic, '_BATCH', 1), patch.object(semantic, '_embed', fail_second), self.assertRaisesRegex(RuntimeError, 'second batch'):
            semantic.search(self.url, [rule('rollback', 'Long rule. ' * 200)], 'query')
        self.assertEqual(len(calls), 2)
        with psycopg.connect(self.url) as db:
            self.assertEqual(db.execute(f"SELECT count(*) FROM {semantic._TABLE} WHERE rule_id='rollback'").fetchone()[0], 0)

    def test_cached_ids_versions_and_content_are_snapshot_scoped(self):
        query = 'Pay the customer a refund.'
        old = rule('revision', query, version='1')
        current = rule('revision', 'Inspect the fire extinguisher.', version=1)
        retired = rule('removed', query)
        for stale in (old, dict(old, version=1), dict(current, title=query), dict(current, regulator=query)):
            semantic.search(self.url, [stale, retired], query)
        preferred = rule('preferred', 'Reimburse the buyer for the returned purchase.')
        hits = semantic.search(self.url, [current, preferred], query, 20)
        self.assertEqual([hit['rule_id'] for hit in hits], ['preferred', 'revision'])
        self.assertEqual({key: hits[1][key] for key in current}, current)
        for snapshot in ([old], [dict(old, version=1)], [current], [retired]):
            with self.subTest(snapshot=snapshot), patch.object(semantic, '_embed', wraps=semantic._embed) as embed:
                hit, = semantic.search(self.url, snapshot, query)
                self.assertEqual({key: hit[key] for key in snapshot[0]}, snapshot[0])
                self.assertEqual([call.args[-1] for call in embed.call_args_list], [[query]])

    def test_wrong_model_is_neither_a_cache_hit_nor_a_candidate(self):
        import psycopg

        query = 'Count boxes in the warehouse.'
        rules = [rule('fingerprint-a', 'Keep credentials secret.'), rule('fingerprint-b', query)]
        with patch.object(semantic, '_fingerprint', return_value='obsolete-encoder'):
            semantic.search(self.url, rules, query)
        with psycopg.connect(self.url) as db:
            db.execute(f'''UPDATE {semantic._TABLE} SET embedding = (
                SELECT embedding FROM {semantic._TABLE} WHERE rule_id = 'fingerprint-b'
                AND model_fingerprint = 'obsolete-encoder') WHERE model_fingerprint = 'obsolete-encoder' ''')
        with patch.object(semantic, '_embed', wraps=semantic._embed) as embed:
            hits = semantic.search(self.url, rules, query, 2)
            self.assertEqual(embed.call_args_list[0].args[-1], [item['text'] for item in rules])
        self.assertEqual([hit['rule_id'] for hit in hits], ['fingerprint-b', 'fingerprint-a'])
        self.assertAlmostEqual(hits[0]['similarity'], 1.0, places=5)

    def test_database_failure_does_not_fall_back(self):
        with self.assertRaisesRegex(RuntimeError, 'PostgreSQL'):
            semantic.search('invalid_connection_option=not-a-database', [rule('one', 'Some text.')], 'some')
