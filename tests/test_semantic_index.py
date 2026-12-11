"""SEMANTIC_SEARCH_TEST_DOCKER=1: real disposable pgvector, deterministic offline embeddings."""

import asyncio
import json
import os
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import assistants
import semantic_index as index
import semantic_search as semantic
import workflow
from store import transaction
from tests.test_semantic_search import DisposablePostgres


def embeddings(client, endpoint, model, inputs):
    return [json.dumps([1, text.count('refund')] + [0] * 1534) for text in inputs]


class WorkerModeTests(unittest.TestCase):
    def test_sqlite_does_not_start_an_index(self):
        with patch.dict(os.environ, {'DATABASE_URL': ''}), patch.object(index, 'sync_current') as sync:
            asyncio.run(index.worker(asyncio.Event()))
            sync.assert_not_called()


@unittest.skipUnless(os.getenv('SEMANTIC_SEARCH_TEST_DOCKER') == '1', 'requires disposable PostgreSQL/pgvector')
class PublishedIndexTests(DisposablePostgres, unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'DATABASE_URL': self.url, 'CLAUSEWORK_LIVE_LLM': '0',
                         'AZURE_OPENAI_BASE_URL': 'https://unused.invalid/openai/v1', 'AZURE_OPENAI_API_KEY': 'not-real',
                         'AZURE_OPENAI_EMBEDDING_DEPLOYMENT': 'offline'}))
        self.embed = self.enterContext(patch.object(semantic, '_embed', side_effect=embeddings))
        with transaction(write=True) as db:
            db.init()
            db.execute('TRUNCATE cw_records')
            db.execute(f'DROP TABLE IF EXISTS {index._ACTIVE}, {index._STATE}, {semantic._TABLE}')
            rows = [{'id': 'refund', 'version': 1, 'text': 'Process a refund. ' * 140, 'title': 'Refund', 'regulator': 'RBI'},
                    {'id': 'keep', 'version': 1, 'text': 'Keep receipts.', 'title': 'Evidence', 'regulator': 'SEBI'},
                    {'id': 'draft', 'version': 9, 'text': 'Never embed this draft.', 'status': 'draft'}]
            db.put('handbook', 1, {'version': 1, 'rules': rows}, new=True)

    def snapshot(self):
        with transaction() as db:
            return list(assistants._snapshot(db.handbook()['rules']).values())

    def connect(self):
        import psycopg

        return psycopg.connect(self.url)

    def active(self):
        with self.connect() as db:
            return db.execute(f'SELECT rule_id, version, count(*) FROM {index._ACTIVE} GROUP BY 1,2 ORDER BY 1,2').fetchall()

    def checkpoint(self):
        with self.connect() as db:
            return index._checkpoint(db)

    def finding(self, operation, rule_id, version, proposal='New refund wording.'):
        finding = {'id': f'{operation}:{rule_id}:{version}', 'rule_id': rule_id, 'base_version': version, 'operation': operation,
                   'owner': 'Officer', 'reviewer': 'Owner reviewer', 'regulator': 'RBI', 'title': 'New policy', 'action': '',
                   'proposal': proposal, 'citations': [], 'category': 'Payments', 'subcategory': 'Receipts',
                   'revision': 1, 'status': workflow.FIRST}
        with transaction(write=True) as db:
            db.put('finding', finding['id'], finding, new=True)
        return finding

    def decide(self, finding, decision='approve'):
        request = SimpleNamespace(role=workflow.COMPLIANCE if finding['status'] == workflow.FIRST else finding['reviewer'],
                                  decision=decision, revision=finding['revision'], comment='Checked.', due_date=None,
                                  citations=None, proposal=None)
        return workflow.decide(finding['id'], request)

    def publish(self, operation, rule_id, version, proposal='New refund wording.'):
        self.decide(self.decide(self.finding(operation, rule_id, version, proposal)))

    def test_only_committed_publications_invalidate_then_incrementally_replace(self):
        self.assertEqual(index.sync_current(self.url), 1)
        baseline = self.active()
        self.assertEqual([row[:2] for row in baseline], [('keep', '1'), ('refund', '1')])
        self.assertGreater(baseline[1][2], 1)
        baseline_snapshot = self.snapshot()
        self.embed.reset_mock()
        self.publish('retain', 'keep', 1)
        self.decide(self.finding('modify', 'keep', 1), 'reject')
        pending = self.decide(self.finding('modify', 'refund', 1))
        self.assertEqual(index.sync_current(self.url), 1)
        self.assertEqual(self.active(), baseline)
        with patch.object(workflow, 'invalidate_publication', wraps=workflow.invalidate_publication) as invalidate:
            with patch('store.Store.event', side_effect=ValueError('abort publication')), self.assertRaises(ValueError):
                self.decide(pending)
            invalidate.assert_called_once()
        self.assertEqual(self.snapshot(), baseline_snapshot)
        self.assertEqual(self.active(), baseline)
        self.decide(pending)
        self.assertEqual(self.active(), [('keep', '1', 1)])
        self.assertEqual(self.checkpoint()[0], 1)
        self.embed.assert_not_called()

        hits = semantic.search_current(self.url, self.snapshot(), 'refund')
        self.assertEqual(self.embed.call_args_list[0].args[-1], ['RBI\nRefund\nNew refund wording.'])
        self.assertEqual({row['rule_id']: row['version'] for row in hits}, {'keep': 1, 'refund': 2})
        self.assertEqual(self.active(), [('keep', '1', 1), ('refund', '2', 1)])
        self.embed.reset_mock()
        self.publish('retire', 'refund', 2)
        self.assertEqual(self.active(), [('keep', '1', 1)])
        self.assertEqual(index.sync_current(self.url), 3)
        self.embed.assert_not_called()
        generic = semantic.search(self.url, baseline_snapshot, 'refund')
        self.assertEqual({row['rule_id'] for row in generic}, {'refund', 'keep'})
        self.assertEqual(self.active(), [('keep', '1', 1)])
        self.publish('retire', 'keep', 1)
        self.assertEqual(semantic.search_current(self.url, [], 'refund'), [])
        self.assertEqual(self.active(), [])
        self.assertEqual(self.checkpoint()[0], 4)

    def test_requires_exact_full_snapshot_even_for_an_empty_list(self):
        current = self.snapshot()
        for expected in ([], current[:1], current + current[:1], [dict(current[0], text='draft'), current[1]],
                         [dict(current[0], version='1'), current[1]], [dict(current[0], regulator='IRDAI'), current[1]]):
            with self.subTest(expected=expected), self.assertRaises(semantic.SnapshotChanged):
                semantic.search_current(self.url, expected, 'refund')
        self.embed.assert_not_called()
        self.assertIsNone(self.checkpoint())
        hits = semantic.search_current(self.url, list(reversed(current)), 'refund', limit=1)
        self.assertEqual(len(hits), 1)

    def test_partial_embedding_failure_never_checkpoints_or_serves_old_results(self):
        index.sync_current(self.url)
        self.publish('modify', 'refund', 1, 'New long policy. ' * 200)
        calls = []

        def fail_second(*args):
            calls.append(args[-1])
            if len(calls) == 2:
                raise RuntimeError('outage')
            return embeddings(*args)

        with patch.object(semantic, '_BATCH', 1), patch.object(semantic, '_embed', side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, 'outage'):
                semantic.search_current(self.url, self.snapshot(), 'query')
        self.assertEqual(self.checkpoint()[0], 1)
        self.assertEqual(self.active(), [('keep', '1', 1)])
        self.assertEqual(index.sync_current(self.url), 2)
        self.assertGreater(self.active()[1][2], 1)
        self.embed.reset_mock()
        semantic.search_current(self.url, self.snapshot(), 'query')
        self.assertEqual([call.args[-1] for call in self.embed.call_args_list], [['query']])

    def test_model_rollover_physically_replaces_all_old_fingerprints(self):
        index.sync_current(self.url)
        old = self.checkpoint()
        with patch.dict(os.environ, {'AZURE_OPENAI_EMBEDDING_DEPLOYMENT': 'second'}):
            index.sync_current(self.url)
            current = self.checkpoint()
        self.assertNotEqual(old, current)
        with self.connect() as db:
            self.assertEqual(db.execute(f'SELECT DISTINCT model_fingerprint FROM {index._ACTIVE}').fetchall(), [(current[1],)])

    def test_startup_reconciles_missed_editions_including_retirements_and_changed_hashes(self):
        index.sync_current(self.url)
        with transaction(write=True) as db:
            for version in (2, 3):
                row = {'id': 'refund', 'version': 1, 'text': f'Imported wording {version}.', 'title': 'Import', 'regulator': 'RBI'}
                db.put('handbook', version, {'version': version, 'rules': [row]}, new=True)
        self.embed.reset_mock()
        self.assertEqual(index.sync_current(self.url), 3)
        self.assertEqual([call.args[-1] for call in self.embed.call_args_list], [['RBI\nImport\nImported wording 3.']])
        self.assertEqual(self.active(), [('refund', '1', 1)])

    def test_same_edition_concurrent_worker_and_read_install_once(self):
        both_building = threading.Barrier(2, timeout=5)

        def meet_at_embedding(*args):
            if args[-1] != ['query']:
                both_building.wait()
            return embeddings(*args)

        with patch.object(semantic, '_embed', side_effect=meet_at_embedding), patch.object(index, '_install', wraps=index._install) as install:
            with ThreadPoolExecutor(1) as executor:
                worker = executor.submit(index.sync_current, self.url)
                hits = semantic.search_current(self.url, self.snapshot(), 'query')
                self.assertEqual(worker.result(timeout=5), 1)
            install.assert_called_once()
        self.assertEqual({hit['rule_id'] for hit in hits}, {'refund', 'keep'})
        self.assertEqual(self.checkpoint()[0], 1)

    def test_inflight_old_read_cannot_overwrite_or_return_after_new_read(self):
        for warm in (False, True):
            with self.subTest(warm=warm):
                old_snapshot = self.snapshot()
                old_version = next(row['version'] for row in old_snapshot if row['rule_id'] == 'refund')
                started, release = threading.Event(), threading.Event()

                def pause_old(*args):
                    if threading.current_thread().name.startswith('old-search') and not started.is_set():
                        self.assertEqual(args[-1] == ['old query'], warm)
                        started.set()
                        if not release.wait(10):
                            raise AssertionError('publication or new read blocked behind embedding request')
                    return embeddings(*args)

                with patch.object(semantic, '_embed', side_effect=pause_old), ThreadPoolExecutor(1, 'old-search') as executor:
                    old = executor.submit(semantic.search_current, self.url, old_snapshot, 'old query')
                    try:
                        self.assertTrue(started.wait(5))
                        self.publish('modify', 'refund', old_version, f'Wording {old_version + 1}.')
                        hits = semantic.search_current(self.url, self.snapshot(), 'new query')
                        self.assertEqual({row['rule_id']: row['version'] for row in hits}['refund'], old_version + 1)
                    finally:
                        release.set()
                    with self.assertRaises(semantic.SnapshotChanged):
                        old.result(timeout=5)
                self.assertEqual(self.active(), [('keep', '1', 1), ('refund', str(old_version + 1), 1)])

    def test_worker_bootstraps_and_retries_committed_create_without_search(self):
        rejected = threading.Event()

        def fail_once(*args):
            if any('created wording' in passage for passage in args[-1]) and not rejected.is_set():
                rejected.set()
                raise RuntimeError('temporary embedding outage')
            return embeddings(*args)

        async def await_edition(edition):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with self.connect() as db:
                    if db.execute('SELECT to_regclass(%s)', (index._STATE,)).fetchone()[0]:
                        state = index._checkpoint(db)
                        if state and state[0] == edition:
                            return
                await asyncio.sleep(.02)
            self.fail(f'Worker did not reconcile edition {edition}')

        async def run():
            stop = asyncio.Event()
            task = asyncio.create_task(index.worker(stop))
            try:
                await await_edition(1)
                self.publish('create', 'created', 0, 'created wording')
                await await_edition(2)
            finally:
                stop.set()
                await task

        with patch.object(index, '_POLL_SECONDS', .02), patch.object(semantic, '_embed', side_effect=fail_once), self.assertLogs('semantic_index'):
            asyncio.run(run())
        self.assertTrue(rejected.is_set())
        self.assertIn(('created', '2', 1), self.active())
