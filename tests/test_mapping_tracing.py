import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

import engine
import observability
import workflow
from store import transaction


RAW = b'%PDF-PRIVATE-document'
QUOTE = 'Applicants must retain PRIVATE-evidence.'


def summary(span, field):
    return json.loads(span.attributes['langwatch.' + field])['value']


class MappingTracingTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            'DATABASE_URL': '', 'CLAUSEWORK_DB': str(Path(folder) / 'test.sqlite'), 'CLAUSEWORK_LIVE_LLM': '1',
            'CLAUSEWORK_LLM_MODEL': 'deployment', 'CLAUSEWORK_LLM_URL': 'https://unit.openai.azure.com/PRIVATE-path',
            'CLAUSEWORK_LLM_API_KEY': 'PRIVATE-token', 'CLAUSEWORK_TRACE_PREVIEWS': '1',
        }))
        provider = TracerProvider()
        self.addCleanup(provider.shutdown)
        self.exporter = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.enterContext(patch.object(observability, '_tracer', provider.get_tracer('mapping-test')))
        self.open = self.enterContext(patch.object(engine.request, 'build_opener')).return_value.open
        self.parse = self.enterContext(patch.object(engine, 'parse_pdf', side_effect=lambda raw, source_id: [
            {'source_id': source_id, 'page': 1, 'clause': '1', 'quote': QUOTE}]))
        with transaction(write=True) as db:
            db.init()
            rules = [{'id': 'HB-' + regulator, 'regulator': regulator, 'text': 'PRIVATE-policy',
                      'category': 'Payments', 'subcategory': 'Transfers'} for regulator in ('RBI', 'SEBI')]
            db.put('handbook', 1, {'version': 1, 'rules': rules}, new=True)
            for rule in rules:
                db.put('control', rule['id'], {'id': 'C-' + rule['id'], 'rule_id': rule['id'], 'evidence': 'PRIVATE-control'})

    def tearDown(self):
        for span in self.exporter.get_finished_spans():
            self.assertNotIn('PRIVATE', span.to_json())

    def upload(self):
        return workflow.upload(RAW, 'PRIVATE-title', 'RBI')

    def spans(self):
        return {span.name: span for span in self.exporter.get_finished_spans()}

    def respond(self, content):
        envelope = {'model': 'response-model', 'usage': {'prompt_tokens': 43, 'completion_tokens': 7},
                    'choices': [{'message': {'content': content}}]}
        self.open.return_value = io.BytesIO(json.dumps(envelope).encode())

    def test_live_mapping_is_a_child_with_scoped_counts_and_usage(self):
        self.respond(json.dumps({'candidates': [{'index': 0, 'quote': QUOTE, 'assessment': 'insufficient evidence'}]}))
        result = self.upload()
        self.open.assert_called_once()
        spans = self.spans()
        analysis, mapping = spans['circular.analyze'], spans['circular.map']
        self.assertEqual(mapping.parent.span_id, analysis.context.span_id)
        self.assertEqual(summary(analysis, 'input'), {'source_id': result['source_id'], 'mode': 'live', 'clause_count': 1,
                                                     'rule_count': 2, 'control_count': 2})
        self.assertEqual(summary(mapping, 'input'), {'source_id': result['source_id'], 'clause_count': 1,
                                                    'rule_count': 1, 'control_count': 1})
        self.assertEqual(summary(mapping, 'output'), {'outcome': 'success', 'candidate_count': 1})
        self.assertEqual(summary(analysis, 'output'), {'outcome': 'drafted', 'finding_count': result['count']})
        attributes = mapping.attributes
        self.assertEqual(attributes['gen_ai.provider.name'], 'azure.ai.openai')
        self.assertEqual(attributes['gen_ai.request.model'], 'deployment')
        self.assertEqual(attributes['gen_ai.response.model'], 'response-model')
        self.assertEqual((attributes['gen_ai.usage.input_tokens'], attributes['gen_ai.usage.output_tokens']), (43, 7))
        with transaction() as db:
            finding, = db.items('finding')
            self.assertEqual(finding['trace_id'], f'{analysis.context.trace_id:032x}')
            self.assertEqual(finding['citations'][0]['quote'], QUOTE)

    def test_offline_and_duplicate_do_not_attempt_mapping(self):
        with patch.dict(os.environ, {'CLAUSEWORK_LIVE_LLM': '0'}):
            result = self.upload()
            self.assertTrue(self.upload()['already_ingested'])
        self.open.assert_not_called()
        spans = self.exporter.get_finished_spans()
        self.assertEqual([span.name for span in spans], ['circular.parse_pdf', 'circular.analyze'])
        self.assertEqual(summary(spans[0], 'input'), {'source_id': result['source_id'], 'byte_count': len(RAW), 'regulator': 'RBI'})
        self.assertEqual(summary(spans[0], 'output'), {'outcome': 'success', 'clause_count': 1})
        self.assertEqual(summary(spans[1], 'input')['mode'], 'offline')

    def failed_upload(self, status):
        with self.assertRaises(HTTPException) as caught:
            self.upload()
        self.assertEqual(caught.exception.status_code, status)
        with transaction() as db:
            for bucket in ('source', 'finding', 'audit'):
                self.assertFalse(db.items(bucket))
        return self.spans()

    def test_malformed_content_preserves_usage_and_rolls_back(self):
        self.respond('PRIVATE-invalid-json')
        with patch.dict(os.environ, {'CLAUSEWORK_LLM_URL': 'https://unit.example/PRIVATE-path'}):
            spans = self.failed_upload(502)
        mapping = spans['circular.map']
        self.assertEqual(mapping.attributes['gen_ai.provider.name'], 'openai-compatible')
        self.assertEqual(mapping.attributes['gen_ai.usage.input_tokens'], 43)
        for span in (mapping, spans['circular.analyze']):
            self.assertEqual(span.status.status_code, StatusCode.ERROR)
            self.assertTrue(summary(span, 'output'))

    def test_transport_failure_has_no_response_metadata(self):
        self.open.side_effect = OSError('PRIVATE-transport-error')
        mapping = self.failed_upload(502)['circular.map']
        self.assertEqual(mapping.status.status_code, StatusCode.ERROR)
        self.assertNotIn('gen_ai.response.model', mapping.attributes)
        self.assertNotIn('gen_ai.usage.input_tokens', mapping.attributes)

    def test_preflight_failure_has_no_provider_span(self):
        with patch.dict(os.environ, {'CLAUSEWORK_LLM_MODEL': ''}):
            spans = self.failed_upload(502)
        self.assertEqual(spans['circular.analyze'].status.status_code, StatusCode.ERROR)
        self.assertNotIn('circular.map', spans)
        self.open.assert_not_called()

    def test_parse_failure_has_no_analysis_span(self):
        self.parse.side_effect = ValueError('PRIVATE-parser-error')
        spans = self.failed_upload(422)
        self.assertEqual(set(spans), {'circular.parse_pdf'})
        self.assertEqual(spans['circular.parse_pdf'].status.status_code, StatusCode.ERROR)
        self.open.assert_not_called()
