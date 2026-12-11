import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from main import app
from store import transaction


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {'DATABASE_URL': '', 'CLAUSEWORK_DB': str(Path(directory.name) / 'mock.db'), 'CLAUSEWORK_LIVE_LLM': '0'})
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(app).__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def state(self):
        return self.client.get('/api/workspace').json()

    def refund(self):
        return next(item for item in self.state()['findings'] if item['rule_id'] == 'HB-RBI-01')

    def decision(self, finding, decision, role='Compliance officer', **kwargs):
        return self.client.post(f"/api/findings/{finding['id']}/decision", json={
            'role': role, 'decision': decision, 'revision': finding['revision'], 'comment': 'Checked source and control.', **kwargs})

    def test_three_searchable_sources_and_idempotent_ingestion(self):
        state = self.state()
        self.assertEqual({source['regulator'] for source in state['sources']}, {'RBI', 'SEBI', 'IRDAI'})
        for source in state['sources']:
            raw = self.client.get(f"/api/sources/{source['id']}/pdf").content
            self.assertTrue(raw.startswith(b'%PDF-'))
            first = self.client.post(f"/api/sources/{source['id']}/ingest")
            self.assertEqual(first.status_code, 200, first.text)
            posted = self.client.post('/api/intake/pdf', files={'file': ('sample.pdf', raw, 'application/pdf')},
                                      data={'title': 'Duplicate', 'regulator': source['regulator']})
            self.assertTrue(posted.json()['already_ingested'])
        state = self.state()
        self.assertEqual(len(state['sources']), 3)
        self.assertEqual({item['regulator'] for item in state['findings']}, {'RBI', 'SEBI', 'IRDAI'})
        for item in state['findings']:
            self.assertTrue(item['citations'])

    def test_two_approvals_only_then_publish_and_open_task(self):
        finding = self.refund()
        old_csv = self.client.get('/api/handbook/1.csv').content
        self.assertEqual(self.decision(finding, 'approve', finding['reviewer']).status_code, 403)
        self.assertEqual(self.decision(finding, 'edit', citations=[]).status_code, 422)
        forged = [{**finding['citations'][0], 'quote': 'Fabricated text.'}]
        self.assertEqual(self.decision(finding, 'edit', citations=forged).status_code, 422)
        edited = self.decision(finding, 'edit', proposal=finding['proposal'] + ' Record the refund.').json()
        self.assertEqual(self.decision(finding, 'approve').status_code, 409)
        first = self.decision(edited, 'approve').json()
        self.assertEqual(first['status'], 'Owner review')
        self.assertEqual(self.state()['handbook_version'], 1)
        self.assertFalse(self.state()['tasks'])
        self.assertEqual(self.decision(first, 'approve').status_code, 403)
        returned = self.decision(first, 'edit', first['reviewer'], proposal=edited['proposal'] + ' Keep the reference.').json()
        self.assertEqual(returned['status'], 'Compliance review')
        first = self.decision(returned, 'approve').json()
        final = self.decision(first, 'approve', first['reviewer']).json()
        self.assertEqual(final['status'], 'Published')
        state = self.state()
        self.assertEqual(state['handbook_version'], 2)
        self.assertEqual(self.client.get('/api/handbook/1.csv').content, old_csv)
        new_csv = list(csv.DictReader(io.StringIO(self.client.get('/api/handbook/2.csv').text)))
        self.assertEqual(next(rule for rule in new_csv if rule['id'] == finding['rule_id'])['text'], final['proposal'])
        with patch('handbook_chat.answer', return_value={'answer': 'test', 'citations': []}) as answer:
            self.client.post('/api/ask', json={'question': 'How soon must payment operations refund failed transfers?'}).raise_for_status()
            version, rules = answer.call_args.args[1]()
            self.assertEqual((version, rules[finding['rule_id']]['version']), (2, 2))
            self.assertEqual(rules[finding['rule_id']]['text'], final['proposal'])
        task = state['tasks'][0]
        self.assertEqual(task['status'], 'Open')
        endpoint = f"/api/tasks/{task['id']}/complete"
        self.assertEqual(self.client.post(endpoint, json={'role': 'Other'}).status_code, 403)
        self.assertEqual(self.client.post(endpoint, json={'role': task['owner']}).json()['status'], 'Completed')
        self.assertGreaterEqual(len([entry for entry in state['audit'] if entry['finding_id'] == finding['id']]), 6)

    def test_reject_is_terminal_and_does_not_publish(self):
        finding = self.refund()
        rejected = self.decision(finding, 'reject').json()
        self.assertEqual(rejected['status'], 'Rejected')
        self.assertEqual(self.decision(rejected, 'approve').status_code, 409)
        self.assertEqual(self.state()['handbook_version'], 1)

    def test_chat_history_and_unconfigured_status(self):
        self.assertEqual(self.client.post('/api/ask', json={'question': 'hello'}).status_code, 503)
        for payload in ({'question': '   '}, {'question': 'hi', 'history': [{'question': 'hi', 'answer': 'old'}] * 5},
                        {'question': 'hi', 'history': [{'question': 'hi', 'answer': 'x' * 4001}]}):
            self.assertEqual(self.client.post('/api/ask', json=payload).status_code, 422)

    def test_same_chat_reopens_the_published_rule_after_both_signoffs(self):
        finding = self.refund()
        rule_id = finding['rule_id']
        payload = {'conversation_id': '9ed73100-8845-4f93-9848-13405c1fca1f', 'question': 'Is that still the wording?',
                   'history': [{'question': 'Explain failed transfers', 'answer': 'From our earlier conversation.', 'rule_ids': [rule_id]}]}

        def reply(provider, name, schema, instruction, data):
            if name == 'grounding_review':
                return {'rating': 4, 'clarification': ''}
            rule, = data['published_rules']
            return {'outcome': 'answered', 'message': '', 'claims': [{'text': rule['text'], 'evidence': [
                {'rule_id': rule_id, 'quote': rule['text']}]}]}

        with patch('handbook_chat._provider', return_value=('fake', 'test')), patch('handbook_chat._plan', return_value=(
                'open_cited_policies', 'What is the current refund requirement?', [rule_id])), patch('handbook_chat._complete', side_effect=reply):
            initial = self.client.post('/api/ask', json=payload).json()
            compliance = self.decision(finding, 'approve').json()
            pending = self.client.post('/api/ask', json=payload).json()
            self.assertEqual(initial['citations'], pending['citations'])
            self.decision(compliance, 'approve', compliance['reviewer']).raise_for_status()
            published = self.client.post('/api/ask', json=payload).json()
            self.assertEqual((published['handbook_version'], published['method']), (2, 'current_policy_lookup'))
            citation, = published['citations']
            self.assertEqual((citation['version'], citation['text']), (2, finding['proposal']))
            self.assertNotEqual(initial['citations'][0]['text'], citation['text'])
            with patch('main.current_handbook_version', return_value=3):
                withheld = self.client.post('/api/ask', json=payload)
                self.assertEqual(withheld.status_code, 409)
                self.assertNotIn('citations', withheld.json())

    def test_task_and_audit_scope_follows_the_originating_record(self):
        source = next(row for row in self.state()['sources'] if row['regulator'] == 'SEBI')
        self.client.post(f"/api/sources/{source['id']}/ingest").raise_for_status()
        sebi = next(row for row in self.state()['findings'] if row['regulator'] == 'SEBI')
        self.decision(sebi, 'reject').raise_for_status()
        first = self.decision(self.refund(), 'approve').json()
        self.decision(first, 'approve', first['reviewer']).raise_for_status()
        with transaction(write=True) as db:
            db.put('monitor', 'sample', {'id': 'sample', 'regulator': 'IRDAI', 'enabled': False})
            db.event(None, 'Website schedule updated', 'Intake', 'Changed time', monitor_id='sample')
        state = self.state()
        self.assertEqual({task['regulator'] for task in state['tasks']}, {'RBI'})
        scopes = lambda event: {row['regulator'] for row in state['audit'] if row['event'] == event}
        self.assertEqual(scopes('Source registered'), {'RBI', 'SEBI', 'IRDAI'})
        self.assertEqual(scopes('Analysis finished'), {'RBI', 'SEBI'})
        self.assertEqual(scopes('Proposal rejected'), {'SEBI'})
        self.assertEqual(scopes('Owner task opened'), {'RBI'})
        self.assertEqual(scopes('Website schedule updated'), {'IRDAI'})
        self.assertEqual(scopes('Handbook v1 loaded'), {None})

    def test_current_handbook_requires_supported_regulator(self):
        for params in ({}, {'regulator': 'unknown'}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get('/api/handbook/current', params=params).status_code, 422)

    def test_current_handbook_shows_new_rule_only_after_publication(self):
        def current(regulator):
            response = self.client.get('/api/handbook/current', params={'regulator': regulator})
            response.raise_for_status()
            return response.json()

        finding = next(row for row in self.state()['findings'] if row['rule_id'] == 'HB-RBI-03')
        baseline = {regulator: current(regulator) for regulator in ('RBI', 'SEBI', 'IRDAI')}
        for regulator, feed in baseline.items():
            self.assertEqual(set(feed), {'handbook_version', 'rules'})
            self.assertEqual(feed['handbook_version'], 1)
            self.assertEqual({rule['regulator'] for rule in feed['rules']}, {regulator})
        self.assertNotIn(finding['rule_id'], {rule['id'] for rule in baseline['RBI']['rules']})
        first = self.decision(finding, 'approve').json()
        self.assertEqual(current('RBI'), baseline['RBI'])
        self.decision(first, 'approve', first['reviewer']).raise_for_status()

        feed = current('RBI')
        self.assertEqual(feed['handbook_version'], 2)
        rule = next(rule for rule in feed['rules'] if rule['id'] == finding['rule_id'])
        self.assertEqual(rule['version'], 2)
        self.assertEqual(rule['text'], finding['proposal'])
        self.assertEqual(rule['citations'], finding['citations'])
        self.assertEqual([row for row in feed['rules'] if row['id'] != rule['id']], baseline['RBI']['rules'])
        for regulator in ('SEBI', 'IRDAI'):
            self.assertEqual(current(regulator), {'handbook_version': 2, 'rules': baseline[regulator]['rules']})

    def test_current_handbook_returns_only_public_rule_and_citation_fields(self):
        citation = self.refund()['citations'][0]
        with transaction(write=True) as db:
            rule = next(rule for rule in db.handbook()['rules'] if rule['regulator'] == 'RBI')
            stored = {**rule, 'control_ids': ['internal'], 'citations': [{**citation, 'trace_id': 'internal'}]}
            db.put('handbook', 2, {'version': 2, 'rules': [stored]}, new=True)
        response = self.client.get('/api/handbook/current?regulator=RBI')
        response.raise_for_status()
        self.assertEqual(response.json(), {'handbook_version': 2, 'rules': [{**rule, 'citations': [citation]}]})

    def test_regulator_csv_filters_the_requested_snapshot(self):
        source = next(item for item in self.state()['sources'] if item['regulator'] == 'SEBI')
        self.client.post(f"/api/sources/{source['id']}/ingest").raise_for_status()
        retired = next(row for row in self.state()['findings'] if row['operation'] == 'retire')
        first = self.decision(retired, 'approve').json()
        self.decision(first, 'approve', first['reviewer']).raise_for_status()

        for version in (1, 2):
            path = f'/api/handbook/{version}.csv'
            global_csv = self.client.get(path)
            global_csv.raise_for_status()
            self.assertEqual(global_csv.headers['content-disposition'], f'attachment; filename="handbook-v{version}.csv"')
            global_rows = list(csv.DictReader(io.StringIO(global_csv.text)))
            self.assertEqual({row['regulator'] for row in global_rows}, {'RBI', 'SEBI', 'IRDAI'})
            for regulator in ('RBI', 'SEBI', 'IRDAI'):
                with self.subTest(version=version, regulator=regulator):
                    scoped = self.client.get(path, params={'regulator': regulator})
                    scoped.raise_for_status()
                    self.assertEqual(scoped.headers['content-disposition'], f'attachment; filename="handbook-{regulator}-v{version}.csv"')
                    rows = list(csv.DictReader(io.StringIO(scoped.text)))
                    self.assertEqual(rows, [row for row in global_rows if row['regulator'] == regulator])
                    if regulator == 'SEBI':
                        self.assertEqual(retired['rule_id'] in {row['id'] for row in rows}, version == 1)
        self.assertEqual(self.client.get('/api/handbook/1.csv?regulator=unknown').status_code, 422)
        self.assertEqual(self.client.get('/api/handbook/999.csv?regulator=RBI').status_code, 404)

    def test_creation_retirement_and_control_only_reviews(self):
        for source in self.state()['sources']:
            self.client.post(f"/api/sources/{source['id']}/ingest").raise_for_status()
        findings = self.state()['findings']
        for rule_id in ['HB-RBI-03', 'HB-SEBI-03', 'HB-IRDAI-02', 'HB-RBI-02']:
            row = next(item for item in findings if item['rule_id'] == rule_id)
            first = self.decision(row, 'approve', due_date='2027-01-15').json()
            self.decision(first, 'approve', first['reviewer']).raise_for_status()
        state = self.state()
        ids = {rule['id'] for rule in state['rules']}
        self.assertIn('HB-RBI-03', ids)
        self.assertNotIn('HB-SEBI-03', ids)
        self.assertEqual(state['handbook_version'], 3)
        self.assertEqual(len(state['tasks']), 3)
        self.assertTrue(all(task['due_date'] == '2027-01-15' for task in state['tasks']))

    def test_unfamiliar_source_needs_a_human_draft(self):
        raw = self.client.get('/api/sources/rbi-refunds/pdf').content + b'\n%another mock edition\n'
        response = self.client.post('/api/intake/pdf', files={'file': ('new.pdf', raw)},
                                    data={'title': 'Different edition', 'regulator': 'RBI'})
        response.raise_for_status()
        source_id = response.json()['source_id']
        row = next(item for item in self.state()['findings'] if item['source_id'] == source_id and not item['proposal'])
        self.assertEqual(row['gap'], 'Needs clarification')
        self.assertEqual(self.decision(row, 'approve').status_code, 422)
        self.assertEqual(self.state()['handbook_version'], 1)

    def test_malformed_and_out_of_scope_sources(self):
        response = self.client.post('/api/intake/pdf', files={'file': ('bad.pdf', b'text')}, data={'title': 'Bad', 'regulator': 'RBI'})
        self.assertEqual(response.status_code, 422)
        for url in ['https://localhost/private.pdf', 'http://rbi.org.in/file.pdf', 'https://sebi.gov.in/file.pdf']:
            self.assertEqual(self.client.post('/api/intake/url', json={'url': url, 'title': 'Bad', 'regulator': 'RBI'}).status_code, 422)

    def test_baseline_conflict_rolls_back_final_approval(self):
        first = self.decision(self.refund(), 'approve').json()
        with transaction(write=True) as db:
            handbook = db.handbook()
            next(rule for rule in handbook['rules'] if rule['id'] == first['rule_id'])['version'] = 2
            db.put('handbook', 2, {**handbook, 'version': 2}, new=True)
        self.assertEqual(self.decision(first, 'approve', first['reviewer']).status_code, 409)
        self.assertEqual(self.refund()['status'], 'Owner review')
        self.assertFalse(self.state()['tasks'])
