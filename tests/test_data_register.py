import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import data_register
import handbook_chat
from main import app
from store import transaction


class DataRegisterTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'DATABASE_URL': '', 'CLAUSEWORK_DB': str(root / 'workspace.db'),
                          'CLAUSEWORK_DISCOVERY_DB': str(root / 'schema.db'), 'CLAUSEWORK_LIVE_LLM': '0'}))
        self.client = self.enterContext(TestClient(app))
        self.url = '/api/data-register/RBI'
        self.proposals = self.url + '/proposals'
        self.body = {'role': 'Compliance officer', 'base_version': 1, 'operation': 'add',
                     'description': 'Store an additional customer reference for onboarding.'}
        self.reference = {'table': 'customer_profiles', 'field': 'customer_reference', 'purpose': 'Customer onboarding',
                          'owner': 'Onboarding team', 'rule_id': 'HB-RBI-02', 'rule_version': 1}

    def post(self, body, expected=201):
        response = self.client.post(self.proposals, json=body)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def decide(self, draft, *, expected=200, **fields):
        response = self.client.post(f"{self.proposals}/{draft['id']}/decision", json={
            'role': 'Compliance officer', 'decision': 'approve', 'comment': 'Reviewed the supporting handbook rule.', **fields})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def scan(self):
        response = self.client.post('/api/scan', json={'regulator': 'RBI'})
        response.raise_for_status()
        data = response.json()
        return data['register_versions'], {row['field']: row['coverage'] for row in data['rows']}

    def test_seed_migration_is_idempotent_and_separated_by_regulator(self):
        initial = self.client.get(self.url).json()
        self.assertEqual(initial['versions'], [1]); self.assertEqual(len(initial['entries']), 2)
        self.assertEqual({item['field'] for item in initial['entries']}, {'email', 'customer_id'})
        for entry in initial['entries']:
            self.assertEqual(entry['regulator'], 'RBI'); self.assertTrue(entry['policy_current'])
            self.assertTrue(entry['owner'] and entry['policy_text'])
        data_register.initialize()
        self.assertEqual(self.client.get(self.url).json(), initial)
        self.assertEqual(self.client.get(self.url+'?version=99').status_code, 404)
        self.assertEqual(self.client.get('/api/data-register/OTHER').status_code, 422)
        single = self.client.post('/api/scan', json={'table': 'sebi__broker_alerts'}).json()
        self.assertEqual(single['register_versions'], {'SEBI': 1})

    def test_add_review_edits_remove_and_historical_replay(self):
        baseline = self.client.get(self.url).json()['entries']
        interpreter = self.enterContext(patch('register_interpreter.interpret', return_value=(self.reference, 'test-deployment')))
        added = self.post(self.body)
        self.assertEqual(added['status'], 'Pending'); self.assertEqual(added['model'], 'test-deployment')
        self.assertEqual(self.client.get(self.url).json()['entries'], baseline)
        self.assertEqual(self.scan()[0], {'RBI': 1})
        approved = self.decide(added, entry={**self.reference, 'owner': 'Reviewed owner'})
        self.assertEqual(approved['entry']['owner'], 'Onboarding team'); self.assertEqual(approved['approved_entry']['owner'], 'Reviewed owner')
        current = self.client.get(self.url).json(); self.assertEqual(current['versions'], [2,1]); self.assertEqual(len(current['entries']), 3)
        self.assertNotIn('customer_reference', self.scan()[1])
        target = next(row for row in baseline if row['field']=='email')
        removed = self.post({**self.body, 'operation':'remove', 'target_id': target['id'], 'base_version':2})
        self.assertEqual(self.scan()[1]['email'], 'Allowed')
        self.decide(removed); versions, rows = self.scan()
        self.assertEqual(versions, {'RBI':3}); self.assertEqual(rows['email'], 'Extra field')
        self.assertEqual(self.client.get(self.url+'?version=1').json()['entries'], baseline)
        self.assertEqual(self.client.get('/api/data-register/SEBI').json()['version'], 1)
        audit = self.client.get('/api/workspace').json()['audit']
        self.assertTrue(any(row.get('proposal_id') == removed['id'] and row['regulator']=='RBI' for row in audit))
        self.assertEqual(interpreter.call_count, 1)

    def test_modify_conflicts_policy_pinning_and_rejection(self):
        target = self.client.get(self.url).json()['entries'][0]
        request = {**self.body, 'operation': 'modify', 'target_id': target['id']}
        with patch('register_interpreter.interpret', return_value=(self.reference, 'model')):
            first, second = self.post(request), self.post(request)
        self.decide(first); self.decide(first, expected=409)
        updated = self.client.get(self.url).json()['entries']
        self.assertEqual(next(row for row in updated if row['id']==target['id'])['field'], 'customer_reference')
        self.decide(second, expected=409); self.decide(second, decision='reject'); self.assertEqual(self.scan()[0], {'RBI':2})
        with patch('register_interpreter.interpret', return_value=({**self.reference, 'field':'contact_email'}, 'model')):
            stale = self.post({**self.body, 'base_version': 2})
        with transaction(write=True) as db:
            handbook = db.handbook(); rule = next(row for row in handbook['rules'] if row['id']=='HB-RBI-02'); rule['version'] += 1
            db.put('handbook', 2, {**handbook, 'version':2}, new=True)
        self.decide(stale, expected=409); self.assertEqual(self.scan()[0], {'RBI':2})
        self.assertFalse(any(row['policy_current'] for row in self.client.get(self.url).json()['entries']))

    def test_authority_invalid_roles_confused_output_and_unavailable_model(self):
        with patch('register_interpreter.interpret', side_effect=handbook_chat.ChatUnavailable('private text')) as model:
            self.post({**self.body, 'role':'Employee'}, 403); self.post({**self.body, 'operation':'modify'}, 422)
            model.assert_not_called(); error=self.post(self.body, 503); self.assertNotIn('private', error['detail'])
        for change, status in [({'field':'field;alter table'},502), ({'table':'broker_alerts'},422),
                               ({'rule_id':'HB-SEBI-02'},409), ({'field':'email'},409)]:
            with self.subTest(change=change), patch('register_interpreter.interpret', return_value=({**self.reference, **change}, 'model')):
                self.post(self.body, status)
        self.assertFalse(self.client.get(self.url).json()['proposals'])
        with patch('register_interpreter.interpret', return_value=(self.reference, 'model')):
            draft=self.post(self.body)
        self.decide(draft, role='Employee', expected=403); self.decide(draft, entry={**self.reference, 'rule_id':'HB-SEBI-02'}, expected=409)
        self.assertEqual(self.client.post(f"/api/data-register/SEBI/proposals/{draft['id']}/decision",json={
            'role':'Compliance officer','decision':'reject','comment':'Invalid workspace.'}).status_code,404)
        self.decide(draft, decision='reject'); self.assertEqual(self.scan()[0], {'RBI':1})
