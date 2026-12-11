"""Published-handbook chat and evidence judges."""

import asyncio
import os

import handbook_chat
from observability import conversation, metric_event, span, trace_input, trace_output, trace_url
from trust_metrics import judge as _judge, judge_retrieval


def _approved(row):
    return (isinstance(row, dict) and row.get('is_current', True) is True
            and row.get('approved', True) is True and row.get('published', True) is True
            and str(row.get('status', 'published')).casefold() in {'approved', 'published', 'active'})


def _snapshot(rules):
    current = {}
    conflicts = set()
    for rule in rules:
        if not _approved(rule):
            continue
        rule_id = rule.get('rule_id') or rule.get('id')
        version, text = rule.get('version'), rule.get('text')
        if (not isinstance(rule_id, str) or not rule_id.strip() or type(version) not in (str, int)
                or not str(version).strip() or not isinstance(text, str) or not text.strip()):
            continue
        title = rule.get('title', '')
        passage = {'rule_id': rule_id, 'version': version, 'text': text, 'title': title if isinstance(title, str) else '',
                   'regulator': rule.get('regulator', '')}
        if rule_id in current and current[rule_id] != passage:
            conflicts.add(rule_id)
        current[rule_id] = passage
    return {key: value for key, value in current.items() if key not in conflicts}


def _retrieval_evaluation(query, passages):
    with span('retriever.evaluate', rule_count=len(passages)):
        trace_input({'ranked_rule_ids': [row['rule_id'] for row in passages]}, query)
        result = asyncio.run(judge_retrieval(query, passages))
        trace_output(result)
        metric_event('Retriever · DeepEval contextual relevancy', result['score'], result.get('passages'))
        return result


def _evaluation(question, answer, citations):
    if not citations:
        return {'status': 'not_applicable'}
    if not all(os.getenv(key) for key in ('AZURE_OPENAI_API_KEY', 'AZURE_OPENAI_BASE_URL', 'AZURE_OPENAI_CHAT_DEPLOYMENT')):
        return {'status': 'not_configured'}
    try:
        with span('generator.evaluate', citation_count=len(citations)):
            trace_input({'citation_count': len(citations), 'judges': ['ragas', 'deepeval']}, question)
            verdicts = {}
            evaluation = asyncio.run(_judge(question, answer, citations, verdicts=verdicts))
            if verdicts:
                evaluation = {**evaluation, 'verdicts': verdicts}
            trace_output(evaluation)
            return evaluation
    except Exception:
        return {'status': 'unavailable'}


def ask(question: str, load_handbook, *, history=(), conversation_id=None, current_version=None, evaluate: bool | None = None):
    def load_snapshot():
        book = load_handbook()
        return book['version'], _snapshot(book['rules'])

    with span('assistant.ask') as trace_id:
        conversation(conversation_id)
        trace_input({'history_turns': len(history)}, question)
        enabled = os.getenv('CLAUSEWORK_LIVE_EVAL') == '1' if evaluate is None else evaluate
        result = handbook_chat.answer(question, load_snapshot, history, evaluator=_evaluation if enabled else None,
                                      retrieval_evaluator=_retrieval_evaluation if enabled else None)
        if current_version and result.get('handbook_version') is not None and current_version() != result['handbook_version']:
            raise handbook_chat.EditionChanged('A new handbook edition was published while I was answering. Retry this message for the current wording.')
        weighted = result.get('score')
        if weighted is not None:
            metric_event('RAG · Weighted score (50/50)', weighted, {
                'retriever': result['retrieval_evaluation']['score'], 'generator': result['evaluation']['score'],
                'faithfulness': result['evaluation']['ragas'], 'answer_quality': result['evaluation']['deepeval'],
                'formula': '0.5 × retriever + 0.5 × ((faithfulness + answer_quality) / 2)',
                'top_k': result['retrieval_evaluation']['top_k'], 'retrieved': result['retrieval_evaluation']['retrieved']})
        trace_output({'outcome': result.get('outcome'), 'method': result.get('method'), 'handbook_version': result.get('handbook_version'),
                      'cited_ids': [row['rule_id'] for row in result['citations']],
                      'weighted_score': weighted,
                      'retriever_status': result.get('retrieval_evaluation', {}).get('status'),
                      'generator_status': result.get('evaluation', {}).get('status')}, result['answer'])
        if trace_id:
            result['trace_id'] = trace_id
            if link := trace_url(trace_id):
                result['trace_url'] = link
        return result
