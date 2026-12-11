import csv
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import discovery_agent as agent
import handbook_chat
import observability
from main import app


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'CLAUSEWORK_DISCOVERY_DB': str(directory / 'inventory.db'),
            'CLAUSEWORK_DB': str(directory / 'workspace.db'), 'DATABASE_URL': '', 'CLAUSEWORK_LIVE_LLM': '0'}))
        agent.initialize()
        with (agent.ROOT / 'data/data_uses.csv').open() as source:
            self.entries = list(csv.DictReader(source))
        with (agent.ROOT / 'data/handbook.csv').open() as source:
            self.rules = [{**row, 'version': 1} for row in csv.DictReader(source)]

    def inspect(self, **opts):
        return agent.scan(self.entries, self.rules, **opts)

    def test_scopes_flags_and_evidence(self):
        result = self.inspect()
        self.assertEqual(result['summary']['fields'], 11)
        self.assertEqual(result['summary']['outside_register'], 7)
        self.assertEqual((result['evaluation']['score'], result['evaluation']['graded_flags'], result['evaluation']['missed_flags']), (1, 11, 0))
        rows = {(row['regulator'], row['field']): row for row in result['rows']}
        for key, coverage, sensitivity in [(('RBI','email'), 'Allowed', 'Contact'), (('SEBI','email'), 'Wrong purpose', 'Contact'),
                (('IRDAI','diagnosis_notes'), 'Extra field', 'Health'), (('SEBI','campaign_code'), 'Extra field', None)]:
            self.assertEqual((rows[key]['coverage'], rows[key]['sensitivity']), (coverage, sensitivity))
        self.assertEqual(rows['SEBI','email']['allowed_uses'][0]['rule_id'], 'HB-SEBI-02')
        self.assertEqual(len(self.inspect(regulator='RBI')['rows']), 4)
        with self.assertRaises(LookupError): self.inspect(regulator='RBI', table='sebi__broker_alerts')

    def test_persistent_schema_drift_and_no_value_access(self):
        with closing(sqlite3.connect(agent.database_path())) as writer:
            writer.execute('ALTER TABLE rbi__customer_profiles ADD COLUMN passport_number TEXT')
            writer.execute('CREATE TABLE unowned(anniversary TEXT)')
            writer.execute("UPDATE rbi__customer_profiles SET passport_number='DO-NOT-EXPOSE-VALUES'")
            writer.commit()
        agent.initialize()
        with agent.read_schema() as reader:
            for query in ['SELECT passport_number FROM rbi__customer_profiles', 'SELECT count(*) FROM rbi__customer_profiles',
                          'DELETE FROM sebi__broker_alerts', 'ATTACH DATABASE ":memory:" AS other']:
                with self.assertRaises(sqlite3.DatabaseError): reader.execute(query)
        report = self.inspect()
        self.assertNotIn('DO-NOT-EXPOSE-VALUES', json.dumps(report))
        self.assertEqual((report['evaluation']['reference_fields'], report['evaluation']['inspected_fields'], report['evaluation']['ungraded_flags']), (11, 13, 2))
        row = next(row for row in report['rows'] if row['field'] == 'passport_number')
        self.assertEqual((row['coverage'], row['purpose'], row['sensitivity']), ('Extra field', None, 'Government ID'))
        self.assertEqual(next(row['regulator'] for row in report['rows'] if row['table'] == 'unowned'), 'Unassigned')

    def test_drafts_stale_versions_and_other_regulators_never_authorize(self):
        for entry in ({'rule_version': 2}, {'status': 'draft'}, {'approved': False}, {'rule_id': 'HB-SEBI-02'}, {'purpose': 'Customer onboarding '}):
            with self.subTest(entry=entry):
                changed = [{**record, **entry} for record in self.entries]
                rows = agent.scan(changed, self.rules, regulator='RBI')['rows']
                self.assertFalse(any(row['coverage'] == 'Allowed' for row in rows))

    def test_matching_outdated_and_retired_pins_are_flagged_without_granting_permission(self):
        entry = {'regulator': 'SEBI', 'table': 'broker_alerts', 'field': 'campaign_code', 'purpose': 'Promotional outreach',
                 'rule_id': 'HB-SEBI-02', 'rule_version': 2, 'policy_text': 'Pinned snapshot text.'}
        other_rules = [rule for rule in self.rules if rule['id'] != entry['rule_id']]
        for current in (3, None):
            with self.subTest(current=current):
                rules = other_rules.copy()
                if current is not None:
                    rules.append({'id': entry['rule_id'], 'regulator': 'SEBI', 'version': current, 'text': 'New wording.'})
                report = agent.scan([entry], rules, regulator='SEBI')
                row = next(row for row in report['rows'] if row['field'] == 'campaign_code')
                self.assertEqual((row['coverage'], row['status'], row['sensitivity']), ('Stale policy', 'flagged', None))
                self.assertIn('HB-SEBI-02 v2', row['reason'])
                self.assertIn('published version is v3' if current else 'no longer published', row['reason'])
                self.assertEqual((row['rule_id'], row['allowed_uses']), (None, []))
                self.assertEqual(row['stale_uses'], [{'purpose': entry['purpose'], 'rule_id': entry['rule_id'], 'version': 2,
                                                     'current_version': current, 'text': entry['policy_text']}])
                self.assertEqual((report['evaluation']['score'], report['evaluation']['missed_flags']), (1, 0))
                column = ('SEBI', 'broker_alerts', 'campaign_code', 'TEXT')
                for change in ({'coverage': 'Extra field'}, {'stale_uses': []}, {'rule_id': entry['rule_id']}):
                    score = agent.evaluate_flags([column], [{**row, **change}], {column[:3]: entry['purpose']}, [entry], rules)
                    self.assertEqual(score['unsupported_flags'], 1)

    def test_current_match_wins_and_matching_stale_pin_precedes_mismatch(self):
        entry = {'regulator': 'SEBI', 'table': 'broker_alerts', 'field': 'campaign_code', 'purpose': 'Promotional outreach',
                 'rule_id': 'HB-SEBI-01', 'rule_version': 1}
        retired = {**entry, 'rule_id': 'removed-policy'}
        other_use = {**entry, 'purpose': 'Other purpose'}
        for entries, coverage, status in (([other_use, retired], 'Stale policy', 'flagged'),
                                          ([other_use, retired, entry], 'Allowed', 'approved')):
            with self.subTest(coverage=coverage):
                report = agent.scan(entries, self.rules, regulator='SEBI')
                row = next(row for row in report['rows'] if row['field'] == entry['field'])
                self.assertEqual((row['coverage'], row['status']), (coverage, status))
                self.assertEqual((report['evaluation']['score'], report['evaluation']['missed_flags']), (1, 0))
                self.assertEqual(report['rows'], agent.scan(entries[::-1], self.rules[::-1], regulator='SEBI')['rows'])

    def test_registered_field_with_undeclared_purpose_is_not_a_mismatch(self):
        entry = {**self.entries[1], 'regulator': 'RBI'}
        column = ('RBI', entry['table'], entry['field'], 'TEXT')
        for rules in (self.rules, []):
            for declared, coverage in ((None, 'Unknown purpose'), ('  ', 'Unknown purpose'), ('Other use', 'Wrong purpose')):
                with self.subTest(retired=not rules, declared=declared):
                    purposes = {column[:3]: declared} if declared is not None else {}
                    row = dict(zip((*agent.INPUT_KEYS, 'type'), column), status='flagged', sensitivity='Contact')
                    agent.compare_register([row], [entry], rules, purposes)
                    self.assertEqual(row['coverage'], coverage)
                    self.assertEqual(agent.evaluate_flags([column], [row], purposes, [entry], rules)['score'], 1)

    def test_foreign_scopes_and_unpublished_entries_are_not_evidence(self):
        entry = {**self.entries[1], 'regulator': 'RBI'}
        entries = [{**entry, 'regulator': 'SEBI'}, {**entry, 'rule_id': 'HB-SEBI-02'},
                   {**entry, 'regulator': 'SEBI', 'rule_id': 'retired'}, {**entry, 'rule_id': 'retired', 'status': 'draft'}]
        report = agent.scan(entries, self.rules, regulator='RBI')
        row = next(row for row in report['rows'] if row['field'] == entry['field'])
        self.assertEqual((row['coverage'], row['allowed_uses'], row['stale_uses']), ('Extra field', [], []))
        self.assertEqual(report['evaluation']['score'], 1)

    def test_absent_allowed_fields_do_not_generate_findings(self):
        baseline = self.inspect(regulator='RBI')
        absent = {**self.entries[0], 'regulator': 'RBI', 'field': 'absent_passport_number'}
        report = agent.scan([*self.entries, absent], self.rules, regulator='RBI')
        for key in ('rows', 'summary', 'evaluation'):
            self.assertEqual(report[key], baseline[key])

    def test_llm_metadata_only_and_cannot_grant_permission(self):
        def classify(provider, name, schema, prompt, payload):
            self.assertTrue(all(set(item) == {'id','table','column','type'} for item in payload))
            return {'fields': [{'id': item['id'], 'kind': 'Personal identifier' if item['column'] == 'campaign_code' else 'None'} for item in payload]}
        with patch.object(handbook_chat, '_provider', return_value=('local','test')), patch.object(handbook_chat, '_complete', side_effect=classify):
            result = self.inspect(ai=True, regulator='SEBI')
        rows = result['rows']
        self.assertEqual((result['evaluation']['score'], result['evaluation']['unsupported_flags']), (.75, 1))
        row = next(item for item in rows if item['field'] == 'campaign_code')
        self.assertEqual((row['coverage'],row['sensitivity_source']), ('Extra field','AI suggestion'))
        self.assertEqual(next(item['sensitivity'] for item in rows if item['field'] == 'email'), 'Contact')
        with patch.object(agent, 'model_kinds', side_effect=handbook_chat.InvalidAnswer('invalid')):
            report = self.inspect(ai=True)
            self.assertIn('local checks only', report['ai_status'])
            self.assertEqual(report['summary']['outside_register'], 7)

    def test_custom_scan_never_borrows_demo_purposes_or_reference_labels(self):
        secret = 'temporary-password-for-test'
        payload = {'host': 'localhost', 'port': 5432, 'database': 'customer_demo', 'username': 'reader', 'password': secret,
                   'schema_name': 'public', 'regulator': 'RBI', 'sslmode': 'disable', 'ai': False}
        tables = [{'id': 'customer_profiles', 'name': 'customer_profiles', 'regulator': 'RBI'}]
        fields = [{'table': 'customer_profiles', 'regulator': 'RBI', 'field': name, 'type': 'text'} for name in ['email', 'extra']]
        with TestClient(app) as client, patch('discovery_postgres.read_custom', return_value=(tables, fields)) as read, patch.object(agent, 'model_kinds') as model:
            result = client.post('/api/scan/postgres', json=payload)
            result.raise_for_status()
            report = result.json()
            self.assertEqual(report['register_versions'], {'RBI': 1})
            self.assertIsNone(report['evaluation'])
            self.assertEqual([row['coverage'] for row in report['rows']], ['Unknown purpose', 'Extra field'])
            self.assertEqual(report['rows'][0]['allowed_uses'][0]['rule_id'], 'HB-RBI-02')
            self.assertIsNone(report['rows'][0]['purpose'])
            self.assertNotIn(secret, result.text)
            self.assertNotIn('customer_demo', result.text)
            read.assert_called_once()
            model.assert_not_called()

    def test_custom_scan_invalid_credentials_are_not_reflected_by_validation(self):
        with TestClient(app) as client, patch('discovery_postgres.read_custom') as read:
            for payload in [{'username': 'private-reader', 'password': 'private-pw'}, {'password': ['private-pw']}, 'private-pw']:
                with self.subTest(payload_type=type(payload).__name__):
                    response = client.post('/api/scan/postgres', json=payload)
                    self.assertEqual(response.status_code, 422)
                    self.assertNotIn('private-', response.text)
            read.assert_not_called()

    def test_pg_demo_and_register_proposals_share_one_inventory(self):
        import data_register

        tables = [{'id': 'rbi__customer_profiles', 'name': 'customer_profiles', 'regulator': 'RBI'}]
        def inventory(regulator, table):
            return tables, [{'table': 'customer_profiles', 'field': 'email', 'regulator': 'RBI', 'type': 'text'}]
        with patch.object(agent, 'backend', return_value='PostgreSQL'), patch('discovery_postgres.read_demo', side_effect=inventory), patch.object(agent, 'read_schema', side_effect=AssertionError('Unexpected SQLite read')):
            self.assertEqual(data_register.scoped_tables('RBI'), [{'name': 'customer_profiles', 'fields': ['email']}])
            report = self.inspect(regulator='RBI')
            self.assertEqual(report['rows'][0]['coverage'], 'Allowed')
            self.assertEqual(report['evaluation']['reference_fields'], 1)
            self.assertEqual(report['rows'][0]['type'], 'text')

    def test_http_scopes_and_nested_traces(self):
        provider = TracerProvider(); self.addCleanup(provider.shutdown)
        exporter = InMemorySpanExporter(); provider.add_span_processor(SimpleSpanProcessor(exporter))
        with patch.object(observability, '_tracer', provider.get_tracer('discovery-test')), TestClient(app) as client:
            self.assertEqual(len(client.get('/api/scan/catalog').json()['tables']), 3)
            response = client.post('/api/scan', json={'regulator':'IRDAI', 'table':'irdai__claim_intake', 'ai':True})
            response.raise_for_status(); result=response.json()
            self.assertEqual(result['database_name'], 'Fictional discovery database (SQLite)')
            self.assertEqual(result['register_versions'], {'IRDAI': 1})
            self.assertEqual(result['summary']['fields'], 3)
            self.assertEqual(client.post('/api/scan',json={'regulator':'SEBI','table':'irdai__claim_intake'}).status_code,404)
            self.assertEqual(client.post('/api/scan',json={'regulator':'OTHER'}).status_code,422)
        spans = {item.name:item for item in exporter.get_finished_spans() if item.context.trace_id == int(result['trace_id'],16)}
        for stage in ['list_tables','fetch_schema','compare_register','ai_sensitivity','flag_fields','evaluate_flags']:
            self.assertEqual(spans['discovery.'+stage].parent.span_id, spans['assistant.scan'].context.span_id)
        payload = str([dict(item.attributes) for item in spans.values()]); self.assertNotIn('diagnosis_notes',payload)
        events = spans['discovery.evaluate_flags'].events
        self.assertEqual([event.name for event in events], ['langwatch.evaluation.custom'])
        metric = json.loads(events[0].attributes['json_encoded_event'])
        self.assertEqual((metric['name'], metric['score']), (result['evaluation']['name'], result['evaluation']['score']))
        self.assertNotIn('diagnosis_notes', metric['details'])

    def test_incorrect_policy_evidence_and_missed_flag(self):
        results = self.inspect(regulator='RBI')['rows']
        catalog = [tuple(row[key] for key in (*agent.INPUT_KEYS, 'type')) for row in results]
        purposes = {key[:3]: row['purpose'] for key, row in zip(catalog, results)}
        results[0]['allowed_uses'][0]['version'] = 9
        results[1]['status'] = 'approved'
        score = agent.evaluate_flags(catalog, results, purposes, self.entries, self.rules)
        self.assertEqual((score['score'], score['graded_flags'], score['missed_flags']), (2/3, 3, 1))

    def test_no_flags_and_unlabelled_fields_are_not_scored(self):
        column = ('SEBI', 'broker_alerts', 'campaign_code', 'TEXT')
        purposes = {column[:3]: 'Service notices'}
        entries = [{'table': column[1], 'field': column[2], 'purpose': 'Service notices', 'rule_id': 'HB-SEBI-02'}]
        fake = {'regulator': column[0], 'table': column[1], 'field': column[2], 'status': 'flagged',
                'purpose': 'Service notices', 'coverage': 'Extra field', 'sensitivity': None, 'rule_id': None, 'allowed_uses': []}
        score = agent.evaluate_flags([column], [fake], purposes, entries, self.rules)
        self.assertEqual((score['score'], score['expected_flags']), (0, 0))
        self.assertIsNone(agent.evaluate_flags([column], [], purposes, entries, self.rules)['score'])
        unknown = agent.evaluate_flags([(*column[:3], 'BLOB')], [fake], purposes, entries, self.rules)
        self.assertEqual((unknown['score'], unknown['ungraded_flags']), (None, 1))
