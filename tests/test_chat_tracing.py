import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import assistants
import handbook_chat
import observability as otel


class ChatTracingTest(unittest.TestCase):
    def setUp(self):
        self.sink = InMemorySpanExporter()
        provider = TracerProvider()
        self.addCleanup(provider.shutdown)
        provider.add_span_processor(SimpleSpanProcessor(self.sink))
        self.enterContext(patch.object(otel, '_tracer', provider.get_tracer('test')))

    def test_telemetry_nests_model_and_embedding_spans_and_uses_real_usage(self):
        rule = {'id': 'HB-RBI-01', 'version': 2, 'text': 'Refund within two days.', 'regulator': 'RBI', 'title': 'Refunds'}
        thread = uuid4()
        def search(url, records, query, limit):
            with otel.embedding_span('embedding-deploy', 1) as record:
                record(1536, 7)
            return [{**records[0], 'similarity': .82}]
        def reply(provider, name, schema, instruction, payload):
            otel.model_request(provider[1]); otel.model_response({'model': 'response-model', 'usage': {'prompt_tokens': 12, 'completion_tokens': 4}})
            if name == 'grounding_review':
                return {'rating': 4, 'clarification': ''}
            return {'outcome': 'answered', 'message': '', 'claims': [{'text': rule['text'], 'evidence': [{'rule_id': rule['id'], 'quote': rule['text']}]}]}
        with patch.dict(os.environ, {'DATABASE_URL': 'localtest', 'CLAUSEWORK_TRACE_PREVIEWS': '0', 'CLAUSEWORK_LIVE_EVAL': ''}), patch.object(handbook_chat, '_provider', return_value=('https://example.invalid','chat-deploy')), patch.object(handbook_chat, '_plan', return_value=('search_handbook', 'refund', [])), patch('semantic_search.search_current', side_effect=search), patch.object(handbook_chat, '_complete',side_effect=reply):
            result = assistants.ask('A private employee question?', lambda: {'version': 2, 'rules': [rule]}, conversation_id=thread)
        spans = {entry.name: entry for entry in self.sink.get_finished_spans()}
        self.assertEqual(int(result['trace_id'], 16), spans['assistant.ask'].context.trace_id)
        self.assertEqual(spans['assistant.ask'].attributes['gen_ai.conversation.id'], str(thread))
        self.assertEqual(spans['assistant.embed'].parent.span_id, spans['assistant.pgvector'].context.span_id)
        self.assertEqual(spans['assistant.plan'].parent.span_id, spans['assistant.ask'].context.span_id)
        self.assertEqual(spans['assistant.generate'].parent.span_id, spans['assistant.ask'].context.span_id)
        self.assertEqual(spans['assistant.grounding'].parent.span_id, spans['assistant.verify'].context.span_id)
        verification = json.loads(spans['assistant.verify'].attributes['langwatch.output'])['value']
        self.assertNotIn('trust_score', verification)
        self.assertEqual(verification['grounding_gate']['rating'], 4)
        self.assertEqual(len(spans['assistant.verify'].events), 0)
        self.assertEqual(spans['assistant.generate'].attributes['gen_ai.usage.output_tokens'], 4)
        self.assertEqual(spans['assistant.embed'].attributes['gen_ai.usage.input_tokens'], 7)
        for entry in spans.values():
            self.assertTrue(json.loads(entry.attributes['langwatch.input'])['value'])
            self.assertTrue(json.loads(entry.attributes['langwatch.output'])['value'])
            self.assertNotIn('private employee', str(entry.attributes))
            self.assertNotIn(rule['text'], str(entry.attributes))

    def test_verified_trust_metrics_are_numeric_span_outputs_and_native_events(self):
        for evaluation in [{'status': 'evaluated', 'ragas': .7, 'deepeval': 0., 'score': 0},
                           {'status': 'partial', 'ragas': .7, 'deepeval': None, 'score': None}]:
            evaluation['verdicts'] = {'ragas': {'supported': 7, 'total': 10}}
            with otel.span('assistant.verify'):
                otel.verification_output(evaluation, {'status': 'passed', 'rating': 4, 'scale': 4})
            verification = self.sink.get_finished_spans()[-1]
            output = json.loads(verification.attributes['langwatch.output'])['value']
            self.assertNotIn('trust_score', output)
            self.assertEqual(output['ragas_faithfulness'], .7)
            self.assertEqual(output['deepeval_answer_quality'], evaluation['deepeval'])
            self.assertEqual(output['verdicts'], evaluation['verdicts'])
            events = [json.loads(event.attributes['json_encoded_event']) for event in verification.events
                      if event.name == 'langwatch.evaluation.custom']
            expected = {'Generator · Ragas Faithfulness': .7}
            if evaluation['status'] == 'evaluated':
                expected['Generator · DeepEval answer quality'] = 0.
            self.assertEqual({event['name']: event['score'] for event in events}, expected)
            self.assertEqual(json.loads(next(event['details'] for event in events if event['name'] == 'Generator · Ragas Faithfulness')), evaluation['verdicts']['ragas'])
            self.assertTrue(all(event['span_id'] == format(verification.context.span_id, '016x') for event in events))

    def test_demo_previews_mask_common_secrets_and_errors_never_log_exceptions(self):
        with patch.dict(os.environ, {'CLAUSEWORK_TRACE_PREVIEWS': '1'}), self.assertRaises(ValueError), otel.span('assistant.generate'):
            otel.trace_input({}, 'refund alice@example.com api_key=sample-value Bearer test-secret ' + 'x ' * 1024)
            raise ValueError('do not export this exception')
        span, = self.sink.get_finished_spans(); attrs = span.attributes
        self.assertIn('refund [redacted]', attrs['langwatch.input'])
        self.assertLess(len(json.loads(attrs['langwatch.input'])['value']), 752)
        for private in ['alice@example.com', 'sample-value', 'test-secret', 'do not export']:
            self.assertNotIn(private, str(attrs))
        self.assertEqual(json.loads(attrs['langwatch.output'])['value']['error_type'], 'ValueError')
        self.assertEqual(len(span.events), 0)
