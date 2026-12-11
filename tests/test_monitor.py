import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import website_watch as watch
from main import app
from publication_feed import FeedError, official_url, parse_listing
from store import transaction


BASE = 'https://www.rbi.org.in/notifications_rss.xml'
INITIAL = {'https://www.rbi.org.in/old.pdf': 'Old circular'}
ADDITION = {'https://www.rbi.org.in/new.pdf': 'New circular'}
FORM = {'title': 'RBI notifications', 'regulator': 'RBI', 'url': BASE, 'cadence': 'daily', 'daily_time': '09:30'}
START = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)


class Feeds(unittest.TestCase):
    def test_official_links_and_redirect_boundaries(self):
        for url in ['http://www.rbi.org.in/list', 'https://user@www.rbi.org.in/list', 'https://www.rbi.org.in.evil.example/list',
                    'https://sebi.gov.in/x', 'https://www.rbi.org.in:8080/y', 'https://www.rbi.org.in/\\evil']:
            with self.subTest(url=url), self.assertRaises(FeedError):
                official_url(url, 'RBI')
        html = b'<a href="/foo.pdf#page=3">New <em>rule</em></a><a href="/home">Home</a><a href="https://outside.example/bad.pdf">Bad</a>'
        self.assertEqual(parse_listing(html, BASE, 'RBI'), {'https://www.rbi.org.in/foo.pdf': 'New rule'})
        for html, regulator, host in [(b'<a href="/web/guest/document-detail?documentId=2">New</a>', 'IRDAI', 'irdai.gov.in'),
                                       (b'<a href="/legal/circulars/dec-2026/new_12.html">New</a>', 'SEBI', 'sebi.gov.in')]:
            self.assertEqual(len(parse_listing(html, f'https://{host}/listing', regulator)), 1)

    def test_rss_atom_and_unreadable_page(self):
        self.assertEqual(parse_listing(b'<rss><channel><item><title>Old circular</title><link>/old.pdf</link></item></channel></rss>', BASE, 'RBI'), INITIAL)
        self.assertEqual(parse_listing(b'<feed xmlns="urn:atom"><entry><title>Old circular</title><link href="/old.pdf"/></entry></feed>', BASE, 'RBI'), INITIAL)
        self.assertEqual(parse_listing(b'<feed xmlns="urn:atom"></feed>', BASE, 'RBI'), {})
        for raw in [b'<html>Javascript required</html>', b'<!DOCTYPE rss><rss/>', b'<rss><channel>', b'<rss><item><link>https://fake.example/doc</link></item></rss>']:
            with self.assertRaises(FeedError):
                parse_listing(raw, BASE, 'RBI')


class Monitors(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {'DATABASE_URL': '', 'CLAUSEWORK_DB': str(Path(directory.name) / 'watch.db'), 'CLAUSEWORK_LIVE_LLM': '0'})
        env.start()
        self.addCleanup(env.stop)
        with transaction(write=True) as db:
            db.init()

    def test_baseline_dedup_failure_and_retry(self):
        with patch.object(watch, 'now', return_value=START) as clock, patch.object(watch, 'fetch_listing', side_effect=[INITIAL, FeedError('unavailable'), INITIAL | ADDITION, INITIAL | ADDITION]) as fetch:
            site = watch.register(watch.Register(**FORM))
            with self.assertRaises(HTTPException) as duplicate:
                watch.register(watch.Register(**{**FORM, 'url': BASE + '#top'}))
            self.assertEqual(duplicate.exception.status_code, 409)
            watch.scan_due()
            self.assertFalse(watch.scan_due())
            row = watch.monitors()['monitors'][0]
            self.assertEqual(row['recent'], [])
            self.assertEqual(row['next_scan'], START.replace(hour=9, minute=30).isoformat())
            clock.return_value = START.replace(hour=9, minute=30)
            watch.scan_due()
            row = watch.monitors()['monitors'][0]
            self.assertIn('Scan failed', row['message'])
            self.assertEqual(row['baseline_at'], START.isoformat())
            watch.enqueue(site['id'])
            watch.scan_due()
            watch.enqueue(site['id'])
            watch.scan_due()
            row = watch.monitors()['monitors'][0]
            self.assertEqual(row['new_count'], 1)
            self.assertEqual([entry['url'] for entry in row['recent']], list(ADDITION))
            self.assertEqual(fetch.call_count, 4)

    def test_pause_resume_and_expired_claim(self):
        with patch.object(watch, 'now', return_value=START) as clock:
            site = watch.register(watch.Register(**FORM))
            lease = watch.claim()
            self.assertIsNone(watch.claim())
            clock.return_value = START + timedelta(minutes=3)
            self.assertNotEqual(watch.claim()['lease'], lease['lease'])
            change = watch.Settings(cadence='hourly', enabled=False)
            site = watch.settings(site['id'], change)
            self.assertFalse(site['running'])
            self.assertIsNone(site['next_scan'])
            self.assertFalse(watch.scan_due())
            change.enabled = True
            watch.settings(site['id'], change)
            with patch.object(watch, 'fetch_listing', return_value=INITIAL):
                watch.scan_due()
            self.assertEqual(watch.monitors()['monitors'][0]['next_scan'], (clock.return_value + timedelta(hours=1)).isoformat())

    def test_running_service_checks_due_site_without_browser_or_manual_scan(self):
        scanned = Event()

        edition = [INITIAL]

        def fetch(url, regulator):
            scanned.set()
            return edition[0]

        with patch.object(watch, 'fetch_listing', side_effect=fetch), TestClient(app) as client:
            self.assertEqual(client.post('/api/monitors', json={**FORM, 'daily_time': '25:30'}).status_code, 422)
            self.assertEqual(client.post('/api/monitors', json={**FORM, 'url': 'https://www.rbi.org.in/file.pdf'}).status_code, 422)
            self.assertEqual(client.post('/api/monitors', json=FORM).status_code, 201)
            self.assertTrue(scanned.wait(timeout=8))
            limit = monotonic() + 3
            while monotonic() < limit:
                row = client.get('/api/monitors').json()['monitors'][0]
                if row['baseline_at']:
                    break
                sleep(0.05)
            self.assertEqual(row['message'], 'Baseline recorded: 1 existing publications.')
        with transaction() as db:
            self.assertTrue(db.get('monitor', row['id'])['next_scan'])
        edition[0] = INITIAL | ADDITION
        scanned.clear()
        overdue = datetime.fromisoformat(row['next_scan']) + timedelta(minutes=2)
        with patch.object(watch, 'now', return_value=overdue), patch.object(watch, 'fetch_listing', side_effect=fetch), TestClient(app) as client:
            self.assertTrue(scanned.wait(timeout=8))
        with transaction() as db:
            recovered = db.get('monitor', row['id'])
            self.assertEqual(recovered['new_count'], 1)
            self.assertEqual(recovered['recent'][0]['title'], 'New circular')
            self.assertGreater(datetime.fromisoformat(recovered['next_scan']), overdue)
