"""LangWatch OTLP spans. Metadata by default; bounded, redacted demo previews are opt-in."""

import json
import os
import re
from contextlib import contextmanager
from urllib.parse import urlsplit


_OPERATIONS = {
    'register.interpret', 'register.draft', 'register.verify',
    'discovery.list_tables', 'discovery.fetch_schema', 'discovery.compare_register', 'discovery.ai_sensitivity', 'discovery.flag_fields', 'discovery.evaluate_flags',
    'circular.analyze', 'circular.parse_pdf', 'circular.website_intake', 'review.decision', 'task.complete',
    'assistant.ask', 'assistant.plan', 'assistant.no_lookup_check', 'assistant.open_policies', 'assistant.pgvector', 'assistant.generate', 'assistant.verify',
    'assistant.grounding', 'generator.evaluate', 'retriever.evaluate', 'deepeval.relevance', 'ragas.claims', 'ragas.verdicts', 'deepeval.quality', 'assistant.evaluate', 'assistant.scan', 'assistant.embed', 'circular.map', 'website.scan',
}
_COUNTS = {'rule_count', 'register_count', 'citation_count'}
_TYPES = {'register.interpret': 'workflow', 'register.draft': 'llm', 'register.verify': 'llm', 'assistant.scan': 'agent', 'discovery.ai_sensitivity': 'llm', 'discovery.evaluate_flags': 'evaluation', 'assistant.ask': 'agent', 'assistant.plan': 'llm', 'assistant.no_lookup_check': 'llm', 'assistant.open_policies': 'rag', 'assistant.pgvector': 'rag',
          'assistant.generate': 'llm', 'assistant.verify': 'evaluation', 'assistant.grounding': 'llm', 'assistant.evaluate': 'evaluation',
          'ragas.claims': 'llm', 'ragas.verdicts': 'llm', 'deepeval.quality': 'llm', 'deepeval.relevance': 'llm',
          'retriever.evaluate': 'evaluation', 'generator.evaluate': 'evaluation',
          'assistant.embed': 'tool', 'circular.analyze': 'workflow', 'circular.map': 'llm'}
_SECRET = re.compile(r'(?i)\bBearer\s+[^\s,;]+|(?:api[ _-]?key|password|token|secret)\s*[=:]\s*["\x27]?[^\s,;"\x27]+'
                     r'|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[A-Z]{5}\d{4}[A-Z]\b|\b[A-Za-z0-9_/+=-]{32,}\b'
                     r'|(?<!\w)\+?\d[\d ().-]{7,}\d(?!\w)')


def _configure():
    endpoint = os.getenv('LANGWATCH_ENDPOINT', '').rstrip('/')
    key = os.getenv('LANGWATCH_API_KEY')
    if not endpoint or not key:
        return None
    try:
        origin = urlsplit(endpoint)
        if (origin.scheme not in {'https', 'http'} or not origin.hostname or origin.username is not None
                or origin.query or origin.fragment or origin.path):
            return None
        if origin.scheme == 'http' and origin.hostname not in {
            'localhost', '127.0.0.1', '::1', 'host.docker.internal', 'k3d-langwatch-serverlb', 'langwatch',
        }:
            return None
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        headers = {'Authorization': 'Bearer ' + key, 'X-Auth-Token': key}
        if project := os.getenv('LANGWATCH_PROJECT_ID'):
            headers['X-Project-Id'] = project
        exporter = OTLPSpanExporter(endpoint=endpoint + '/api/otel/v1/traces', headers=headers, timeout=4)
        provider = TracerProvider(resource=Resource({'service.name': 'clausework'}))
        provider.add_span_processor(BatchSpanProcessor(exporter))
        return provider.get_tracer('clausework.backend')
    except (ImportError, ValueError):
        return None


_tracer = _configure()
export_enabled = _tracer is not None


def _active():
    if _tracer is not None:
        from opentelemetry.trace import get_current_span
        current = get_current_span()
        if current.is_recording():
            return current
    return None


def _preview(text):
    if os.getenv('CLAUSEWORK_TRACE_PREVIEWS') != '1' or not isinstance(text, str):
        return None
    cleaned = _SECRET.sub('[redacted]', text)
    return cleaned[:750] + ('…' if len(cleaned) > 750 else '')


def trace_url(trace_id):
    slug = os.getenv('CLAUSEWORK_LANGWATCH_PROJECT_SLUG', '')
    origin = urlsplit(os.getenv('LANGWATCH_ENDPOINT', ''))
    if (not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', slug) or not re.fullmatch(r'[a-f0-9]{32}', trace_id)
            or not origin.hostname or origin.username is not None or origin.password is not None or origin.scheme not in {'http', 'https'}):
        return None
    return f'{origin.scheme}://{origin.netloc}/{slug}/traces?drawer.open=traceV2Details&drawer.traceId={trace_id}'


def _io(field, summary, preview):
    if active := _active():
        value = _preview(preview)
        data = {'type': 'text', 'value': value} if value else {'type': 'json', 'value': summary}
        active.set_attribute('langwatch.' + field, json.dumps(data, ensure_ascii=False))
        if value and summary:
            active.set_attribute('clausework.' + field + '.summary', json.dumps(summary))


def trace_input(summary, preview=None):
    _io('input', summary, preview)


def trace_output(summary, preview=None):
    _io('output', summary, preview)


def verdict_preview(text):
    value = _preview(text)
    return value[:300] + ('…' if len(value) > 300 else '') if value else None


def metric_event(name, value, details=None):
    active = _active()
    if not active or type(value) not in (float, int) or not 0 <= value <= 1:
        return
    metric = {'name': name, 'status': 'processed', 'score': value, 'label': f'{value:g}/1',
              'span_id': format(active.get_span_context().span_id, '016x')}
    if details:
        metric['details'] = json.dumps(details, ensure_ascii=False)
    active.add_event('langwatch.evaluation.custom', {'json_encoded_event': json.dumps(metric)})


def verification_output(evaluation, grounding):
    verdicts = evaluation.get('verdicts', {})
    trace_output({'status': evaluation['status'],
                  'ragas_faithfulness': evaluation.get('ragas'), 'deepeval_answer_quality': evaluation.get('deepeval'),
                  'metric_scale': 1, 'grounding_gate': grounding, 'verdicts': verdicts})
    for key, name in [('ragas', 'Generator · Ragas Faithfulness'), ('deepeval', 'Generator · DeepEval answer quality')]:
        metric_event(name, evaluation.get(key), verdicts.get(key))


def trace_contexts(passages):
    if active := _active():
        contexts = [{'document_id': row['rule_id'], 'chunk_id': f"{row['rule_id']}@v{row['version']}",
                     'content': _preview(row['text']) or '[policy text not captured]'} for row in passages[:5]]
        active.set_attribute('langwatch.rag.contexts', json.dumps(contexts, ensure_ascii=False))


def conversation(identifier):
    if identifier is not None and (active := _active()):
        active.set_attribute('gen_ai.conversation.id', str(identifier))
        active.set_attribute('langwatch.thread.id', str(identifier))


def model_request(model, provider='azure.ai.openai', operation='chat'):
    if active := _active():
        for key, value in [('gen_ai.provider.name', provider), ('gen_ai.operation.name', operation), ('gen_ai.request.model', model)]:
            active.set_attribute(key, value)


def model_response(response):
    if not (active := _active()) or not isinstance(response, dict):
        return
    usage = response.get('usage')
    if isinstance(usage, dict):
        for source, target in [('prompt_tokens', 'input_tokens'), ('completion_tokens', 'output_tokens')]:
            value = usage.get(source)
            if type(value) is int and value >= 0:
                active.set_attribute('gen_ai.usage.' + target, value)
    if isinstance(response.get('model'), str):
        active.set_attribute('gen_ai.response.model', response['model'][:160])


@contextmanager
def embedding_span(model, count):
    with span('assistant.embed'):
        model_request(model, operation='embeddings')
        trace_input({'input_count': count})

        def record(dimensions, prompt_tokens):
            model_response({'usage': {'prompt_tokens': prompt_tokens}})
            trace_output({'vector_count': count, 'dimensions': dimensions})

        yield record


@contextmanager
def span(name, **safe_attrs):
    """Yield the active sampled trace's 32-digit hex ID, or None (not a delivery receipt)."""
    if _tracer is None:
        yield
        return
    from opentelemetry.trace import StatusCode, format_trace_id

    attributes = {key: value for key, value in safe_attrs.items()
                  if key in _COUNTS and type(value) is int and 0 <= value <= 1_000_000}
    if name in _OPERATIONS:
        attributes['langwatch.span.type'] = _TYPES.get(name, 'tool')
    with _tracer.start_as_current_span(
        name if name in _OPERATIONS else 'backend.operation', attributes=attributes,
        record_exception=False, set_status_on_exception=False,
    ) as active:
        context = active.get_span_context()
        trace_id = (format_trace_id(context.trace_id) if active.is_recording() and context.is_valid
                    and context.trace_flags.sampled else None)
        try:
            yield trace_id
        except BaseException as exc:
            category = type(exc).__name__
            active.set_attribute('error.type', category)
            active.set_attribute('langwatch.output', json.dumps({'type': 'json', 'value': {'status': 'failed', 'error_type': category}}))
            active.set_status(StatusCode.ERROR)
            raise
        else:
            active.set_status(StatusCode.OK)
