import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import assistants
import handbook_chat as chat


class HandbookChatTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'CLAUSEWORK_LIVE_LLM': '1', 'CLAUSEWORK_LLM_MODEL': 'test-chat',
            'CLAUSEWORK_LLM_URL': 'https://provider.example/chat/completions', 'DATABASE_URL': 'test', 'CLAUSEWORK_LIVE_EVAL': ''}))
        self.raw = {'id': 'HB-A', 'title': 'Transfers', 'regulator': 'RBI', 'version': 2, 'text': 'Refund in two working days.'}
        self.source = {**assistants._snapshot([self.raw])['HB-A'], 'similarity': .82}
        self.draft = {'outcome': 'answered', 'message': '', 'claims': [{'text': 'Allow two working days for a refund.',
                      'evidence': [{'rule_id': 'HB-A', 'quote': self.raw['text']}]}]}
        self.checked = {'rating': 4, 'clarification': ''}
        self.search = self.enterContext(patch('semantic_search.search_current', return_value=[self.source]))
        self.plan = self.enterContext(patch.object(chat, '_request', side_effect=lambda provider, instruction, payload, **opts:
            self.tool('search_handbook', query=payload['question'])))
        self.model = self.enterContext(patch.object(chat, '_complete', side_effect=[self.draft, self.checked]))

    @staticmethod
    def tool(name, **args):
        return {'finish_reason': 'tool_calls', 'message': {'tool_calls': [{'type': 'function', 'function': {
            'name': name, 'arguments': json.dumps(args)}}]}}

    def choose(self, name, **args):
        self.plan.side_effect = None
        self.plan.return_value = self.tool(name, **args)

    def ask(self, question, rules, **options):
        return assistants.ask(question, lambda: {'version': 3, 'rules': rules}, **options)

    def test_generated_claim_uses_current_citation_and_separate_judge(self):
        result = self.ask('What is the turnaround?', [self.raw])
        self.assertEqual(result['answer'], 'Allow two working days for a refund. [1]')
        self.assertEqual(result['citations'], [{**self.source, 'quotes': [self.raw['text']]}])
        self.assertEqual(result['grounding_check'], {'status': 'passed', 'rating': 4, 'scale': 4})
        self.assertIsNone(result['score'])

    def test_multiple_rules_are_numbered_in_order_of_use(self):
        second = dict(self.source, rule_id='HB-B', text='Alerts are sent by email.')
        self.search.return_value.append(second)
        self.draft['claims'].append({'text': 'Alerts use email.', 'evidence': [{'rule_id': 'HB-B', 'quote': 'by email'}]})
        result = self.ask('When and how am I notified?', [self.raw, dict(self.raw, id='HB-B', text=second['text'])])
        self.assertEqual([row['rule_id'] for row in result['citations']], ['HB-A', 'HB-B'])
        self.assertTrue(result['answer'].endswith('Alerts use email. [2]'))

    def test_rewrites_followups_but_does_not_use_history_as_evidence(self):
        self.choose('search_handbook', query='automatic transfer refund deadline')
        result = self.ask('How long is that?', [self.raw, dict(self.raw, id='draft', status='pending')],
                                history=[{'question': 'Refunds?', 'answer': 'Old unverified history.'}])
        self.assertEqual(self.search.call_args.args[2], 'automatic transfer refund deadline')
        self.assertEqual([row['rule_id'] for row in self.search.call_args.args[1]], ['HB-A'])
        self.assertNotIn('Old unverified', str(result['citations']))
        self.assertNotIn('Old unverified', str(self.model.call_args_list))

    def test_no_lookup_does_not_open_handbook_or_use_evaluators(self):
        self.choose('reply_without_lookup', message='You’re welcome!')
        self.model.side_effect = [{'allowed': True, 'query': ''}]
        loader = Mock(side_effect=AssertionError('Must not fetch the handbook for thanks'))
        with patch.dict(os.environ, {'DATABASE_URL': ''}):
            result = assistants.ask('Thanks!', loader, evaluate=True)
        self.assertEqual((result['method'], result['citations'], result['score']), ('no_lookup', [], None))
        self.search.assert_not_called()
        loader.assert_not_called()

    def test_direct_reply_with_policy_claims_is_routed_to_search(self):
        self.choose('reply_without_lookup', message='You can refund in 90 days.')
        self.model.side_effect = [{'allowed': False, 'query': 'refund deadline'}, self.draft, self.checked]
        result = self.ask('How long for refunds?', [self.raw])
        self.assertEqual(result['method'], 'semantic_pgvector')
        self.assertNotIn('90 days', result['answer'])

    def test_reopen_uses_current_wording_and_rejects_retired_reference(self):
        history = [{'question': 'When are refunds due?', 'answer': 'Old answer: five days', 'rule_ids': ['HB-A']}]
        self.choose('open_cited_policies', query='current refund deadline', rule_ids=['HB-A'])
        result = self.ask('Is that still the deadline?', [self.raw], history=history)
        self.assertEqual((result['method'], result['handbook_version'], result['citations'][0]['version']), ('current_policy_lookup', 3, 2))
        self.assertNotIn('five days', str(self.model.call_args_list))
        self.model.reset_mock()
        retired = self.ask('Can you quote that rule?', [], history=history)
        self.assertEqual((retired['outcome'], retired['citations']), ('insufficient_evidence', []))
        self.model.assert_not_called()
        self.search.assert_not_called()

    def test_unreferenced_ids_force_search_and_stale_hits_are_not_used(self):
        self.choose('open_cited_policies', query='current refund deadline', rule_ids=['HB-A'])
        self.search.return_value = [dict(self.source, version=1)]
        with self.assertRaises(chat.EditionChanged):
            self.ask('And refunds?', [self.raw], history=[{'question': 'Hello', 'answer': 'Hi!', 'rule_ids': []}])
        self.search.assert_called_once()
        self.model.assert_not_called()

    def test_mid_turn_publication_withholds_answer(self):
        with self.assertRaises(chat.EditionChanged):
            self.ask('What is the deadline?', [self.raw], current_version=lambda: 4)

    def test_malformed_tool_choice_fails_closed(self):
        self.choose('unknown', query='refund')
        with self.assertRaises(chat.InvalidAnswer):
            self.ask('Hi!', [self.raw])
        self.search.assert_not_called()
        self.model.assert_not_called()

    def test_explicit_abstention_or_conversation_has_no_citation_or_judge(self):
        for status in ('conversation', 'insufficient_evidence'):
            self.model.reset_mock(side_effect=True)
            self.model.return_value = {'outcome': status, 'message': 'A model-generated reply.', 'claims': []}
            result = self.ask('Hello there.', [], evaluate=True)
            self.assertEqual(result['outcome'], status)
            self.assertEqual(result['citations'], [])
            self.assertEqual(result['evaluation'], {'status': 'not_applicable'})
            self.model.assert_called_once()

    def test_rejects_fabricated_or_missing_evidence(self):
        for evidence in [[], [{'rule_id': 'old', 'quote': self.raw['text']}], [{'rule_id': 'HB-A', 'quote': '90 days'}]]:
            self.draft['claims'][0]['evidence'] = evidence
            with self.subTest(evidence=evidence), self.assertRaises(chat.InvalidAnswer):
                chat._resolve(self.draft, [self.source])

    def test_failed_grounding_check_withholds_draft(self):
        self.model.side_effect = [self.draft, {'rating': 1, 'clarification': 'Which workflow do you mean?'}]
        with patch.object(assistants, '_evaluation') as evaluator:
            result = self.ask('Is this approved?', [self.raw], evaluate=True)
            evaluator.assert_not_called()
        self.assertEqual(result['evaluation'], {'status': 'not_applicable'})
        self.assertIsNone(result['score'])
        self.assertEqual((result['outcome'], result['answer'], result['citations']),
                         ('insufficient_evidence', 'Which workflow do you mean?', []))

    def test_judge_receives_generated_answer_and_exact_evidence(self):
        measured = {'status': 'evaluated', 'ragas': .9, 'deepeval': .8, 'score': None}
        distractor = {**self.source, 'rule_id': 'HB-B', 'text': 'Send reminders on Fridays.'}
        self.search.return_value.append(distractor)
        retrieval = self.enterContext(patch.object(assistants, 'judge_retrieval', new=AsyncMock(return_value={'status': 'evaluated', 'score': .5})))
        with patch.dict(os.environ, {key: 'test' for key in ('AZURE_OPENAI_API_KEY', 'AZURE_OPENAI_BASE_URL', 'AZURE_OPENAI_CHAT_DEPLOYMENT')}), patch.object(assistants, '_judge', new=AsyncMock(return_value=measured)) as judge:
            result = self.ask('How long?', [self.raw, dict(self.raw, id='HB-B', text=distractor['text'])], evaluate=True)
            judge.assert_awaited_once_with('How long?', result['answer'], result['citations'], verdicts={})
            retrieval.assert_awaited_once_with('How long?', [self.source, distractor])
            self.assertEqual(len(result['citations']), 1)
            self.assertEqual(result['retrieval_evaluation']['score'], .5)
            self.assertEqual(result['retrieval_evaluation']['top_k'], self.search.call_args.kwargs['limit'])
            self.assertEqual(result['retrieval_evaluation']['retrieved'], 2)
            self.assertAlmostEqual(result['evaluation']['score'], .85)
            self.assertAlmostEqual(result['score'], .675)
            judge.side_effect = RuntimeError('provider error')
            self.assertEqual(assistants._evaluation('How long?', result['answer'], result['citations']), {'status': 'unavailable'})

    def test_weighted_scores_use_full_precision_and_require_both_stages(self):
        for retrieval, faithfulness, quality, expected in [(4/9, 1., .9, (4/9 + .95)/2),
                (0., 0., 0., 0.), (1., 1., 1., 1.), (None, 1., .9, None), (.5, None, .9, None)]:
            self.model.side_effect = [self.draft, self.checked]
            generated = {'status': 'partial' if faithfulness is None else 'evaluated', 'ragas': faithfulness, 'deepeval': quality}
            retrieved = {'status': 'partial' if retrieval is None else 'evaluated', 'score': retrieval}
            with patch.object(assistants, '_evaluation', return_value=generated), patch.object(assistants, '_retrieval_evaluation', return_value=retrieved), patch.object(assistants, 'metric_event') as event:
                result = self.ask('What is the timing?', [self.raw], evaluate=True)
                self.assertEqual(result['score'], expected)
                if expected is None:
                    event.assert_not_called()
                else:
                    name, score, breakdown = event.call_args.args
                    self.assertEqual((name, score, breakdown['top_k']), ('RAG · Weighted score (50/50)', expected, 5))

    def test_no_silent_fallbacks_and_no_old_or_ambiguous_rules(self):
        self.assertEqual(assistants._snapshot([self.raw, dict(self.raw, version=3), dict(self.raw, id='x', published=False)]), {})
        for key in ('DATABASE_URL', 'CLAUSEWORK_LIVE_LLM'):
            with patch.dict(os.environ, {key: ''}), self.assertRaises(chat.ChatUnavailable):
                self.ask('hi', [self.raw])
        self.search.side_effect = RuntimeError('sensitive DSN')
        with self.assertRaises(chat.ChatUnavailable) as caught:
            self.ask('hello', [self.raw])
        self.assertNotIn('sensitive', str(caught.exception))
        self.model.assert_not_called()
