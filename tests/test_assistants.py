import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with patch.dict(os.environ, {'LANGWATCH_ENDPOINT': ''}):
    import assistants
    import observability


class AssistantTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'DATABASE_URL': '', 'CLAUSEWORK_LIVE_EVAL': '', 'AZURE_OPENAI_API_KEY': ''})
        env.start()
        self.addCleanup(env.stop)
        self.rule = {'id': 'HB-01', 'version': 3, 'text': '  Refund failed transfers within five business days. '}

    def test_disabled_span_preserves_exceptions(self):
        self.assertIsInstance(observability.export_enabled, bool)
        with patch.object(observability, '_tracer', None), self.assertRaisesRegex(LookupError, 'original'):
            with observability.span('assistant.ask', question='private') as trace_id:
                self.assertIsNone(trace_id)
                raise LookupError('original')

    def test_enabled_span_discards_payloads_names_and_exception_text(self):
        try:
            from opentelemetry.trace import StatusCode
        except ImportError:
            self.skipTest('optional OTel dependency not installed')
        active = Mock()
        active.is_recording.return_value = False
        tracer = Mock()

        @contextmanager
        def start(name, **options):
            self.assertEqual(name, 'backend.operation')
            self.assertEqual(options, {'attributes': {'rule_count': 2}, 'record_exception': False,
                                       'set_status_on_exception': False})
            yield active

        tracer.start_as_current_span.side_effect = start
        with patch.object(observability, '_tracer', tracer), self.assertRaisesRegex(ValueError, 'private'):
            with observability.span('private name', question='private', citation_count='private', rule_count=2):
                raise ValueError('private error')
        active.set_status.assert_called_once_with(StatusCode.ERROR)

    def test_trace_id_matches_exported_root_and_child(self):
        try:
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import SimpleSpanProcessor
            from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        except ImportError:
            self.skipTest('optional OTel dependency not installed')
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        self.addCleanup(provider.shutdown)
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        with patch.object(observability, '_tracer', provider.get_tracer('test')):
            with observability.span('circular.analyze') as root:
                with observability.span('assistant.ask') as child:
                    self.assertRegex(root, r'^[0-9a-f]{32}$')
                    self.assertEqual(root, child)
            with observability.span('assistant.scan') as other:
                self.assertNotEqual(root, other)
        spans = {item.name: item for item in exporter.get_finished_spans()}
        self.assertEqual(int(root, 16), spans['circular.analyze'].context.trace_id)
        self.assertEqual(int(child, 16), spans['assistant.ask'].context.trace_id)
        self.assertEqual(spans['assistant.ask'].parent.span_id, spans['circular.analyze'].context.span_id)
        self.assertEqual(int(other, 16), spans['assistant.scan'].context.trace_id)


if __name__ == '__main__':
    unittest.main()
