import copy
import json
import os
import unittest
from unittest.mock import patch

import httpx
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import handbook_chat
import observability
from register_interpreter import interpret


def example():
    rule = {'id': 'DEMO-L', 'title': 'Notice language', 'owner': 'Notice team', 'version': 3,
            'text': 'Staff may use the preferred language only for service notices.', 'citations': ['private-extra']}
    return {'description': 'Register preferred language for sending service notices.', 'operation': 'add', 'target': None,
            'rules': [dict(rule, id='DEMO-T', text='Staff must send service notices promptly.'), rule],
            'entries': [{'table': 'notices', 'field': 'email', 'purpose': 'Service notices', 'rule_id': 'DEMO-L',
                         'policy_text': 'private-extra'}, {'table': 'other_scope', 'field': 'private-extra', 'purpose': 'Unrelated'}],
            'tables': [{'name': 'notices', 'fields': ['email', 'diagnosis'], 'rows': ['private-extra']}]}


def proposal(inputs):
    return {'outcome': 'draft', 'table': 'notices', 'field': 'preferred_language', 'field_mention': 'preferred language',
            'alias_for': '', 'purpose': 'service notices', 'purpose_mention': 'sending service notices', 'owner_mention': '',
            'rule_id': 'DEMO-L', 'support_quote': inputs['rules'][1]['text']}


def alias_example():
    rule = {'id': 'HB-RBI-02', 'title': 'Onboarding identifiers', 'version': 1, 'owner': 'Customer onboarding',
            'text': 'Onboarding staff may use customer ID and email only for customer onboarding.'}
    target = {'table': 'customer_profiles', 'field': 'customer_id', 'purpose': 'Customer onboarding',
              'owner': rule['owner'], 'rule_id': rule['id'], 'rule_version': 1}
    return {'description': 'For customer onboarding only, record the customer ID under the name “customer reference” '
                           'in customer profiles instead of customer_id. Keep the same team responsible.',
            'operation': 'modify', 'target': target, 'entries': [target, dict(target, field='email')],
            'rules': [dict(rule, id='HB-RBI-01', title='Failed transfer refunds', owner='Payments operations',
                           text='Payment operations must refund failed transfers within 5 business days after a complaint.'), rule],
            'tables': [{'name': 'customer_profiles', 'fields': ['customer_id', 'email', 'contact_list', 'biometric_template']}]}


class RegisterInterpreterTests(unittest.TestCase):
    def setUp(self):
        self.inputs = example()
        self.draft = proposal(self.inputs)
        self.review = {'verdict': 'supported'}
        self.enterContext(patch.dict(os.environ, {'CLAUSEWORK_LIVE_LLM': '1', 'CLAUSEWORK_LLM_MODEL': 'test-deploy',
            'CLAUSEWORK_LLM_URL': 'https://example.invalid/chat/completions', 'CLAUSEWORK_LLM_API_KEY': ''}))
        self.enterContext(patch.object(observability, '_tracer', None))
        self.post = self.enterContext(patch.object(handbook_chat.httpx, 'post'))

    def responses(self, *answers):
        self.post.reset_mock()
        self.post.side_effect = [httpx.Response(200, request=httpx.Request('POST', 'https://example.invalid'), json={
            'usage': {'prompt_tokens': 20 + index, 'completion_tokens': 10 + index},
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(answer)}}]}) for index, answer in enumerate(answers)]

    def test_structured_calls_return_one_grounded_proposal_and_do_not_change_inputs(self):
        before = copy.deepcopy(self.inputs)
        self.responses(self.draft, self.review)
        entry, model = interpret(**self.inputs)
        self.assertEqual(model, 'test-deploy')
        self.assertEqual(entry, {'table': 'notices', 'field': 'preferred_language', 'purpose': 'Service notices',
                                 'owner': 'Notice team', 'rule_id': 'DEMO-L', 'rule_version': 3})
        self.assertEqual(self.inputs, before)
        self.assertEqual(self.post.call_count, 2)
        for call, name in zip(self.post.call_args_list, ('register_proposal', 'register_review')):
            body = call.kwargs['json']
            self.assertEqual(body['response_format']['type'], 'json_schema')
            structured = body['response_format']['json_schema']
            self.assertEqual((structured['name'], structured['strict']), (name, True))
            self.assertIs(structured['schema']['additionalProperties'], False)
            self.assertNotIn('tools', body)
            user = body['messages'][1]
            self.assertEqual(user['role'], 'user')
            self.assertNotIn('private-extra', user['content'])
            context = json.loads(user['content'])
            self.assertEqual([rule['text'] for rule in context['rules']], [rule['text'] for rule in self.inputs['rules']])
            self.assertEqual(context['description'], self.inputs['description'])
            if name == 'register_review':
                self.assertEqual(context['candidate'], entry)
                self.assertEqual(context['support_quote'], self.draft['support_quote'])

    def test_modify_uses_selected_target_not_a_new_invented_use(self):
        target = {'id': 'private-extra', 'table': 'notices', 'field': 'preferred_language', 'purpose': 'Service notices',
                  'owner': 'Service desk', 'rule_id': 'DEMO-L', 'rule_version': 2}
        self.inputs.update(description='Change the owner to Notice reviewers.', operation='modify', target=target)
        self.responses(dict(self.draft, purpose=target['purpose'], purpose_mention='', field_mention='',
                            owner_mention='Notice reviewers'), self.review)
        entry, _ = interpret(**self.inputs)
        self.assertEqual(entry, {**{key: value for key, value in target.items() if key != 'id'},
                                 'owner': 'Notice reviewers', 'rule_version': 3})
        self.assertEqual(target['owner'], 'Service desk')
        self.responses(dict(self.draft, purpose=target['purpose'], purpose_mention='', field_mention='', field='diagnosis'))
        with self.assertRaises(handbook_chat.InvalidAnswer):
            interpret(**self.inputs)

    def test_no_uncited_new_fields_or_model_control_of_scope_authority_or_version(self):
        for change in [dict(field='diagnosis_notes'), dict(field='new__field'), dict(field='email; DROP TABLE notices'),
                       dict(field=['email', 'diagnosis']), dict(field_mention=''), dict(purpose_mention=''),
                       dict(table='other_scope'), dict(rule_id='old'), dict(support_quote=''), dict(support_quote='a'),
                       dict(support_quote=self.inputs['rules'][0]['text']), dict(support_quote='Staff MAY use the preferred language.'),
                       dict(owner_mention='Undeclared owner'), dict(rule_version=77), dict(approved=True), dict(sql='private-extra')]:
            with self.subTest(change=change):
                self.responses({**self.draft, **change})
                with self.assertRaises(handbook_chat.InvalidAnswer) as error:
                    interpret(**self.inputs)
                self.assertNotIn('private-extra', str(error.exception))
                self.post.assert_called_once()

    def test_explicit_catalog_field_cannot_turn_into_an_unrelated_sensitive_field(self):
        self.inputs['description'] = 'Register email for sending service notices.'
        self.responses(dict(self.draft, field='diagnosis', field_mention='email'))
        with self.assertRaises(handbook_chat.InvalidAnswer):
            interpret(**self.inputs)
        self.post.assert_called_once()

    def test_explicit_alias_is_reviewed_as_the_same_concept_not_a_second_permission(self):
        inputs = alias_example()
        draft = dict(self.draft, table='customer_profiles', field='customer_reference', field_mention='customer reference',
                     alias_for='customer ID', purpose='Customer onboarding', purpose_mention='customer onboarding',
                     rule_id='HB-RBI-02', support_quote=inputs['rules'][1]['text'])
        self.responses(draft, self.review)
        entry, _ = interpret(**inputs)
        self.assertEqual(entry, dict(inputs['target'], field='customer_reference'))
        verification = json.loads(self.post.call_args.kwargs['json']['messages'][1]['content'])
        self.assertEqual((verification['field_mention'], verification['alias_for']), ('customer reference', 'customer ID'))
        self.responses(dict(draft, alias_for='fingerprint'))
        with self.assertRaises(handbook_chat.InvalidAnswer):
            interpret(**inputs)
        inputs['description'] = inputs['description'].replace('the customer ID', 'a fingerprint')
        self.responses(dict(draft, alias_for='fingerprint'), {'verdict': 'unsupported'})
        with self.assertRaisesRegex(ValueError, 'published rules'):
            interpret(**inputs)

    def test_abstention_is_actionable_and_does_not_echo_model_or_user_text(self):
        self.inputs['description'] = 'private-extra'
        for decision, message in [('clarify_table', 'table'), ('clarify_field', 'field'), ('clarify_purpose', 'use'),
                                  ('clarify_rule', 'rule'), ('unsupported', 'published rules'), ('not_proposal', 'proposal')]:
            with self.subTest(decision=decision):
                self.responses({**dict.fromkeys(self.draft, ''), 'outcome': decision})
                with self.assertRaisesRegex(ValueError, message) as error:
                    interpret(**self.inputs)
                self.assertNotIn('private-extra', str(error.exception))
                self.post.assert_called_once()

    def test_genuine_excerpt_alone_is_not_authorization(self):
        cases = [('Staff may not use the preferred language for service notices.', 'unsupported'),
                 ('Staff may use the preferred language for service notices only with written consent.', 'unsupported'),
                 ('Staff must deliver service notices promptly.', 'unsupported'),
                 (self.draft['support_quote'], 'clarify_rule')]
        for text, verdict in cases:
            with self.subTest(text=text):
                self.inputs['rules'][1]['text'] = text
                if verdict == 'clarify_rule':
                    self.inputs['rules'][0]['text'] = text
                self.responses(dict(self.draft, support_quote=text), {'verdict': verdict})
                with self.assertRaises(ValueError):
                    interpret(**self.inputs)
                self.assertEqual(self.post.call_count, 2)

    def test_invalid_inputs_do_not_call_the_provider(self):
        for change in [dict(description='  '), dict(tables=[]), dict(rules=[]), dict(operation='remove'),
                       dict(target=self.draft), dict(operation='modify'), dict(operation='modify', target={'table': 'outside'}),
                       dict(rules=self.inputs['rules'] * 2)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                interpret(**{**self.inputs, **change})
        self.post.assert_not_called()

    def test_upstream_errors_in_either_stage_are_not_user_errors_or_fallbacks(self):
        with patch.dict(os.environ, {'CLAUSEWORK_LIVE_LLM': '0'}), self.assertRaises(handbook_chat.ChatUnavailable):
            interpret(**self.inputs)
        self.post.assert_not_called()
        self.post.side_effect = httpx.ConnectError('private-extra')
        with self.assertRaises(handbook_chat.ChatUnavailable) as error:
            interpret(**self.inputs)
        self.assertNotIn('private-extra', str(error.exception))
        for answers in [({},), (['not a proposal'],), (dict(self.draft, outcome='private-extra'),),
                        (self.draft, {}), (self.draft, {'verdict': ['supported']}), (self.draft, {'verdict': 'private-extra'})]:
            with self.subTest(answers=answers):
                self.responses(*answers)
                with self.assertRaises(handbook_chat.InvalidAnswer) as error:
                    interpret(**self.inputs)
                self.assertNotIn('private-extra', str(error.exception))

    def test_traces_export_only_safe_summaries_even_with_previews_enabled(self):
        sink = InMemorySpanExporter()
        provider = TracerProvider()
        self.addCleanup(provider.shutdown)
        provider.add_span_processor(SimpleSpanProcessor(sink))
        with patch.object(observability, '_tracer', provider.get_tracer('test')), patch.dict(os.environ, {'CLAUSEWORK_TRACE_PREVIEWS': '1'}):
            self.responses(self.draft, self.review)
            interpret(**self.inputs)
            self.responses(dict(self.draft, support_quote='private-extra'))
            with self.assertRaises(handbook_chat.InvalidAnswer):
                interpret(**self.inputs)
        draft, verify, success, failed_draft, failure = sink.get_finished_spans()
        self.assertEqual([recorded.name for recorded in (draft, verify, success, failed_draft, failure)],
                         ['register.draft', 'register.verify', 'register.interpret', 'register.draft', 'register.interpret'])
        self.assertEqual((draft.parent.span_id, verify.parent.span_id), (success.context.span_id,) * 2)
        self.assertEqual(failed_draft.parent.span_id, failure.context.span_id)
        self.assertEqual(json.loads(success.attributes['langwatch.output'])['value'], {'outcome': 'drafted'})
        self.assertEqual([recorded.attributes['gen_ai.usage.input_tokens'] for recorded in (draft, verify)], [20, 21])
        self.assertNotIn('gen_ai.usage.input_tokens', success.attributes)
        counts = {'rule_count': 2, 'register_count': 2, 'table_count': 1}
        for recorded in (draft, verify, success, failed_draft, failure):
            self.assertEqual(json.loads(recorded.attributes['langwatch.input'])['value'],
                             {'rule_count': 2} if recorded is verify else counts)
            self.assertFalse(recorded.events)
            for private in ('private-extra', 'notices', 'preferred_language', 'DEMO-L', 'Notice team'):
                self.assertNotIn(private, str(recorded.attributes))


@unittest.skipUnless(os.getenv('CLAUSEWORK_REGISTER_LIVE_TEST') == '1', 'explicit live synthetic smoke test only')
class LiveRegisterInterpreterTest(unittest.TestCase):
    def test_existing_customer_id_under_a_new_label(self):
        inputs = alias_example()
        with patch.object(observability, '_tracer', None):
            entry, model = interpret(**inputs)
        self.assertTrue(model)
        self.assertEqual(entry, dict(inputs['target'], field='customer_reference'))

    def test_proposed_new_field_on_synthetic_metadata(self):
        with patch.object(observability, '_tracer', None):
            entry, model = interpret(**example())
        self.assertTrue(model)
        self.assertEqual(entry, {'table': 'notices', 'field': 'preferred_language', 'purpose': 'Service notices',
                                 'owner': 'Notice team', 'rule_id': 'DEMO-L', 'rule_version': 3})
