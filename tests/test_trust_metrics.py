"""Offline tests by default; opt into a synthetic Azure call with TRUST_METRICS_TEST_AZURE=1."""

import asyncio
import json
import os
import sys
import unittest
from contextlib import nullcontext
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import trust_metrics as trust


QUESTION = 'When are fictional moon-garden toolboxes inspected?'
ANSWER = 'Moon-garden toolboxes are inspected every Tuesday. [1]'
CITATIONS = [{'text': 'Moon-garden toolboxes are inspected every Tuesday.', 'unused': 'do not transmit'}]
CONFIG = {'AZURE_OPENAI_BASE_URL': 'https://fixture.openai.azure.com/openai/v1',
          'AZURE_OPENAI_CHAT_DEPLOYMENT': 'gpt-5.6-sol', 'AZURE_OPENAI_API_KEY': 'unit-test-only'}
UNAVAILABLE = {'status': 'unavailable', 'ragas': None, 'deepeval': None, 'score': None}


class TrustMetricTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CONFIG))
        self.client = self.enterContext(patch.object(trust, '_client', return_value=nullcontext(None)))

    async def run_metrics(self, ragas, deepeval):
        with patch.object(trust, '_ragas', ragas), patch.object(trust, '_deepeval', deepeval):
            return await trust.judge(QUESTION, ANSWER, CITATIONS)

    async def test_independent_metrics_preserve_zero_without_composite(self):
        for first, second in [(0.946, 1), (1, 0.644), (0, 0.9)]:
            result = await self.run_metrics(AsyncMock(return_value=first), AsyncMock(return_value=second))
            self.assertEqual(result, dict(status='evaluated', ragas=first, deepeval=second, score=None))

    async def test_bad_or_missing_measurements_never_become_scores(self):
        for invalid in (None, float('nan'), float('inf'), -0.1, 1.1, True, '0.9'):
            with self.subTest(invalid=invalid):
                result = await self.run_metrics(AsyncMock(return_value=invalid), AsyncMock(return_value=0))
                self.assertEqual(result, dict(status='partial', ragas=None, deepeval=0, score=None))
        result = await self.run_metrics(AsyncMock(side_effect=ImportError('private context')),
                                        AsyncMock(side_effect=RuntimeError('private provider response')))
        self.assertEqual(result, UNAVAILABLE)

    async def test_timeout_cancels_only_its_own_judge(self):
        for slow_name in ('ragas', 'deepeval'):
            cancelled = asyncio.Event()

            async def slow(*args):
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()

            methods = dict.fromkeys(('ragas', 'deepeval'), AsyncMock(return_value=0.4))
            methods[slow_name] = slow
            with patch.object(trust, '_METRIC_TIMEOUT', 0.05):
                result = await self.run_metrics(**methods)
            expected = dict(status='partial', ragas=0.4, deepeval=0.4, score=None)
            expected[slow_name] = None
            self.assertEqual(result, expected)
            self.assertTrue(cancelled.is_set())

    async def test_cancelled_sdk_leaves_peer_intact_but_caller_can_cancel_both(self):
        result = await self.run_metrics(AsyncMock(side_effect=asyncio.CancelledError), AsyncMock(return_value=0.3))
        self.assertEqual(result, dict(status='partial', ragas=None, deepeval=0.3, score=None))
        started, stopped = [], []

        async def block(*args):
            started.append(True)
            try:
                await asyncio.Future()
            finally:
                stopped.append(True)

        task = asyncio.create_task(self.run_metrics(block, block))
        async with asyncio.timeout(1):
            while len(started) != 2:
                await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(stopped), 2)

    async def test_no_credentials_or_incomplete_evidence_never_calls_provider(self):
        for question, answer, citations in [(None, ANSWER, CITATIONS), (QUESTION, ' ', CITATIONS),
                                             (QUESTION, ANSWER, []), (QUESTION, ANSWER, CITATIONS + [{}])]:
            self.assertEqual(await trust.judge(question, answer, citations), UNAVAILABLE)
        for setting, value in [('AZURE_OPENAI_CHAT_DEPLOYMENT', ''), ('AZURE_OPENAI_API_KEY', ' '),
                               ('AZURE_OPENAI_BASE_URL', ''), ('AZURE_OPENAI_BASE_URL', 'https://other.invalid/openai/v1'),
                               ('AZURE_OPENAI_BASE_URL', CONFIG['AZURE_OPENAI_BASE_URL'] + '?secret=private')]:
            with patch.dict(os.environ, {setting: value, 'OPENAI_API_KEY': 'no-public-fallback'}):
                self.assertEqual(await trust.judge(QUESTION, ANSWER, CITATIONS), UNAVAILABLE)
        self.client.assert_not_called()


@unittest.skipUnless(all(find_spec(name) for name in ('ragas', 'deepeval', 'openai')), 'optional judge SDKs not installed')
class PinnedSDKTests(unittest.TestCase):
    def setUp(self):
        trust._disable_tracking()
        self.enterContext(patch.dict(os.environ, CONFIG))

    def exercise(self, replies, verdicts=None, retrieved=None):
        requests = []

        async def transport(_, request):
            payload = json.loads(request.content)
            schema = payload['response_format']['json_schema']['name']
            requests.append((request.url, payload, schema))
            reply = replies[schema]
            if callable(reply):
                reply = reply(payload['messages'][-1]['content'])
            if isinstance(reply, int):
                return httpx.Response(reply, json={'error': {'message': 'private provider error'}})
            return httpx.Response(200, json={
                'id': 'fixture', 'created': 0, 'object': 'chat.completion', 'model': CONFIG['AZURE_OPENAI_CHAT_DEPLOYMENT'],
                'usage': {'prompt_tokens': 9, 'completion_tokens': 4, 'total_tokens': 13, 'cost': 'not for tracing'},
                'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': json.dumps(reply)}}]})

        with patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', transport):
            result = asyncio.run(trust.judge(QUESTION, ANSWER, CITATIONS, verdicts=verdicts) if retrieved is None
                                 else trust.judge_retrieval(QUESTION, retrieved))
        for url, payload, _ in requests:
            self.assertEqual(str(url), CONFIG['AZURE_OPENAI_BASE_URL'] + '/chat/completions')
            self.assertEqual(payload['model'], CONFIG['AZURE_OPENAI_CHAT_DEPLOYMENT'])
            self.assertFalse({'logprobs', 'top_logprobs', 'temperature', 'top_p', 'max_tokens'} & payload.keys())
            self.assertNotIn('do not transmit', str(payload))
        return result, {schema: payload['messages'][-1]['content'] for _, payload, schema in requests}

    def test_sdk_scores_real_metrics_from_structured_responses(self):
        claims = ['Toolboxes are inspected.', 'Inspections are weekly.']
        verdicts = [{'statement': claim, 'reason': 'fixture', 'verdict': verdict} for claim, verdict in zip(claims, (1, 0))]
        result, prompts = self.exercise({'StatementGeneratorOutput': {'statements': claims},
                                         'NLIStatementOutput': {'statements': verdicts},
                                         'ReasonScore': {'reason': 'fixture', 'score': 8}})
        self.assertEqual(result, dict(status='evaluated', ragas=0.5, deepeval=0.8, score=None))
        for text in (QUESTION, ANSWER):
            self.assertIn(text, prompts['StatementGeneratorOutput'])
            self.assertIn(text, prompts['ReasonScore'])
        self.assertIn(CITATIONS[0]['text'], prompts['NLIStatementOutput'])
        self.assertIn(CITATIONS[0]['text'], prompts['ReasonScore'])

    def test_retrieval_scores_all_hits_in_rank_order_without_generated_answer(self):
        rows = [{'rule_id': 'HB-A', 'version': 2, 'text': 'Inspect moon tools.'},
                {'rule_id': 'HB-B', 'version': 1, 'text': 'Order spare pencils.'}]
        def response(prompt):
            self.assertIn(QUESTION, prompt)
            self.assertNotIn(ANSWER, prompt)
            good = 'HB-A' in prompt
            return {'verdicts': [{'statement': 'test', 'verdict': 'yes' if good else 'no', 'reason': 'test'}] * (2 if good else 1)}
        result, _ = self.exercise({'ContextualRelevancyVerdicts': response}, retrieved=rows)
        self.assertEqual([(row['rank'], row['score']) for row in result['passages']], [(1, 1), (2, 0)])
        self.assertEqual((result['status'], result['score']), ('evaluated', 2/3))
        partial, _ = self.exercise({'ContextualRelevancyVerdicts': lambda prompt: 429 if 'HB-A' in prompt else response(prompt)}, retrieved=rows)
        self.assertEqual((partial['status'], partial['score'], partial['passages'][1]['score']), ('partial', None, 0))
        empty, prompts = self.exercise({}, retrieved=[])
        self.assertEqual((empty['status'], empty['score'], prompts), ('no_results', None, {}))

    def test_sdk_rejects_incomplete_verdicts_and_failed_provider_call(self):
        replies = {'StatementGeneratorOutput': {'statements': ['first', 'second']},
                   'NLIStatementOutput': {'statements': [{'statement': 'first', 'reason': 'fixture', 'verdict': 1}]},
                   'ReasonScore': {'score': 6, 'reason': 'fixture'}}
        result, _ = self.exercise(replies)
        self.assertEqual(result, dict(status='partial', ragas=None, deepeval=0.6, score=None))
        for reason_score in (429, {'reason': 'malformed score', 'score': True}):
            result, _ = self.exercise(dict(replies, StatementGeneratorOutput={'statements': ['first']}, ReasonScore=reason_score))
            self.assertEqual(result, dict(status='partial', ragas=1.0, deepeval=None, score=None))

    def test_demo_verdict_details_show_unsupported_claims_first_and_redact(self):
        self.enterContext(patch.dict(os.environ, {'CLAUSEWORK_TRACE_PREVIEWS': '1'}))
        claims = [f'Claim {index}' for index in range(13)]
        claims[-1] = 'Mail sample@example.com'
        replies = {'StatementGeneratorOutput': {'statements': claims}, 'NLIStatementOutput': {'statements': [
            {'statement': claim, 'reason': 'No basis for token=private-value', 'verdict': int(index < 12)}
            for index, claim in enumerate(claims)]}, 'ReasonScore': {'score': 8, 'reason': 'Clear answer. api_key=private-value'}}
        details = {}
        result, _ = self.exercise(replies, details)
        self.assertIsNone(result['score'])
        ragas = details['ragas']
        self.assertEqual((ragas['total'], ragas['supported'], ragas['omitted'], len(ragas['claims'])), (13, 12, 1, 12))
        self.assertEqual(ragas['claims'][0], {'claim_index': 13, 'claim': 'Mail [redacted]',
                                              'reason': 'No basis for [redacted]', 'verdict': 'unsupported'})
        self.assertEqual(details['deepeval'], {'rubric_points': 8, 'rubric_scale': 10, 'scale': 1, 'score': .8,
                                               'reason': 'Clear answer. [redacted]'})
        details = {}
        replies['NLIStatementOutput']['statements'].pop()
        partial, _ = self.exercise(replies, details)
        self.assertIsNone(partial['score'])
        self.assertEqual(set(details), {'deepeval'})

    def test_actual_request_spans_have_parent_and_allowlisted_metadata_only(self):
        import observability
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        sink, provider = InMemorySpanExporter(), TracerProvider()
        self.addCleanup(provider.shutdown)
        provider.add_span_processor(SimpleSpanProcessor(sink))
        self.enterContext(patch.object(observability, '_tracer', provider.get_tracer('test')))
        self.enterContext(patch.dict(os.environ, {'CLAUSEWORK_TRACE_PREVIEWS': '0'}))
        responses = self.enterContext(patch.object(observability, 'model_response', wraps=observability.model_response))
        with observability.span('assistant.evaluate'):
            result, prompts = self.exercise({'StatementGeneratorOutput': {'statements': ['private claim']},
                                             'NLIStatementOutput': {'statements': [{'statement': 'private claim', 'reason': 'private reasoning', 'verdict': 1}]},
                                             'ReasonScore': 429})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(responses.call_count, 2)
        for call in responses.call_args_list:
            self.assertEqual(call.args, ({'model': 'gpt-5.6-sol', 'usage': {'prompt_tokens': 9, 'completion_tokens': 4}},))
        *calls, parent = sink.get_finished_spans()
        self.assertEqual(len(calls), 3)
        self.assertEqual(parent.name, 'assistant.evaluate')
        self.assertEqual({json.loads(span.attributes['langwatch.input'])['value']['stage'] for span in calls}, set(prompts))
        for span in calls:
            self.assertEqual(span.parent.span_id, parent.context.span_id)
            attrs = span.attributes
            stage = json.loads(attrs['langwatch.input'])['value']['stage']
            self.assertEqual(span.name, {'NLIStatementOutput': 'ragas.verdicts', 'StatementGeneratorOutput': 'ragas.claims',
                                         'ReasonScore': 'deepeval.quality'}[stage])
            self.assertEqual(attrs['gen_ai.request.model'], 'gpt-5.6-sol')
            output = json.loads(attrs['langwatch.output'])['value']
            if stage == 'ReasonScore':
                self.assertEqual(output['status'], 'failed')
                self.assertNotIn('gen_ai.usage.input_tokens', attrs)
            else:
                self.assertEqual(output['status'], 'parsed')
                if stage == 'NLIStatementOutput':
                    self.assertEqual(output['claims'], [{'claim_index': 1, 'verdict': 'supported'}])
                    self.assertEqual((output['supported'], output['total'], output['score']), (1, 1, 1))
                self.assertEqual((attrs['gen_ai.usage.input_tokens'], attrs['gen_ai.usage.output_tokens']), (9, 4))
            self.assertFalse(span.events)
            for private in (QUESTION, ANSWER, CITATIONS[0]['text'], CONFIG['AZURE_OPENAI_API_KEY'], 'private', 'cost', 'not for tracing'):
                self.assertNotIn(private, str(attrs))


@unittest.skipUnless(os.getenv('TRUST_METRICS_TEST_AZURE') == '1', 'live Azure smoke test is opt-in')
class LiveAzureTests(unittest.TestCase):
    def test_synthetic_answer(self):
        result = asyncio.run(trust.judge(QUESTION, ANSWER, CITATIONS))
        self.assertEqual(result['status'], 'evaluated', result)
        self.assertIsNone(result['score'])
        self.assertTrue(all(0 <= result[key] <= 1 for key in ('ragas', 'deepeval')))
