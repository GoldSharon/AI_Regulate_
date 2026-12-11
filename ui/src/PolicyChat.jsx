import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowUp, ArrowUpRight, BookOpen, ChevronDown, FileText, LoaderCircle, MessageSquarePlus, RotateCcw } from 'lucide-react';
import { api, regulatory } from './api';
import { RegIcon } from './common';
import './chat.css';

const questionLimit = 1000;
const starterQuestions = {
  RBI: { ruleId: 'HB-RBI-02', question: 'Can I use an onboarding email address for marketing?' },
  SEBI: { ruleId: 'HB-SEBI-01', question: 'When do I need to send a trade confirmation?' },
  IRDAI: { ruleId: 'HB-IRDAI-03', question: 'Who can read the notes on a claim?' },
};

function bounded(text, limit) {
  return text.slice(0, limit).replace(/[\uD800-\uDBFF]$/u, '');
}

function historyTurn({ question, result }) {
  const citedIds = result.method === 'no_lookup' ? [] : result.citations.map((item) => item.rule_id)
    .filter((id) => typeof id === 'string' && id.trim() && Array.from(id).length <= 200);
  return { question: bounded(question, questionLimit), answer: bounded(result.answer, 4000), rule_ids: [...new Set(citedIds)].slice(0, 36) };
}

function editionNumber(version) {
  const number = typeof version === 'string' && /^\d+$/.test(version) ? Number(version) : version;
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

export function usePolicyChat() {
  const [turns, setTurns] = useState([]);
  const [draft, setDraft] = useState('');
  const lock = useRef(false);
  const conversationId = useRef(null);
  const pending = turns.some((turn) => turn.status === 'pending');

  async function send(text, retryId) {
    const question = text.trim();
    const end = retryId ? turns.findIndex((turn) => turn.id === retryId) : turns.length;
    if (lock.current || end < 0 || question.length < 2 || question.length > questionLimit) return;
    const history = turns.slice(0, end).filter((turn) => turn.status === 'complete').slice(-4).map(historyTurn);
    lock.current = true;
    const id = retryId || crypto.randomUUID();
    const patchTurn = (patch) => setTurns((items) => items.map((item) => item.id === id ? { ...item, ...patch } : item));
    if (retryId) patchTurn({ status: 'pending', error: '' });
    else {
      setTurns((items) => [...items, { id, question, time: Date.now(), status: 'pending' }]);
      setDraft('');
    }
    try {
      conversationId.current ??= crypto.randomUUID();
      const result = await api('ask', { question, history, conversation_id: conversationId.current });
      if (typeof result?.answer !== 'string' || !result.answer.trim() || !Array.isArray(result.citations))
        throw new Error('The handbook returned an incomplete answer.');
      patchTurn({ status: 'complete', result });
    } catch (error) {
      patchTurn({ status: 'error', error: error.message || 'The handbook could not be reached.' });
    } finally {
      lock.current = false;
    }
  }

  function reset() {
    if (lock.current) return;
    conversationId.current = null;
    setTurns([]);
    setDraft('');
  }
  return { turns, draft, setDraft, pending, send, reset };
}

function Welcome({ rules, send }) {
  const suggestions = Object.keys(regulatory).flatMap((agency) => {
    const published = rules.filter(rule => rule.regulator === agency && rule.title?.trim());
    const starter = starterQuestions[agency];
    if (published.some(rule => rule.id === starter?.ruleId)) return [{ agency, question: starter.question }];
    if (!published.length) return [];
    const title = bounded(published[0].title.trim(), questionLimit - 60);
    return [{ agency, question: `What does our ${agency} policy say about “${title}”?` }];
  });
  return (
    <div className="chat-welcome">
      <img src="/clausework.svg" width="56" height="56" alt="" />
      <h2>How can the handbook help?</h2>
      <p>{suggestions.length ? 'Choose a question below or ask your own about a published policy.' : 'Ask a question about the published handbook.'}</p>
      {suggestions.length > 0 && <div className="chat-starters" role="group" aria-label="Suggested handbook questions">
        {suggestions.map(({ agency, question }) => (
          <button key={agency} onClick={() => send(question)}>
            <span className="chat-starter-label"><RegIcon name={agency} size={16} />{agency}<ArrowUpRight size={14} /></span>
            <span>{question}</span>
          </button>
        ))}
      </div>}
    </div>
  );
}

function metricLabel(value, status) {
  if (Number.isFinite(value) && value >= 0 && value <= 1) return value.toFixed(2);
  return ({ no_results: 'No passages returned', disabled: 'Off', not_configured: 'Not configured',
    not_applicable: 'Not applicable', partial: 'Incomplete' })[status] || 'Unavailable';
}

function GeneratorMetrics({ generation, weighted = false }) {
  return <>
    <dt>Generator · Mean{weighted && ' (50%)'}</dt><dd>{metricLabel(generation?.score, generation?.status)}</dd>
    <dt>Generator · Faithfulness</dt><dd>{metricLabel(generation?.ragas, generation?.status)}</dd>
    <dt>Generator · Answer quality</dt><dd>{metricLabel(generation?.deepeval, generation?.status)}</dd>
  </>;
}

function StageChecks({ result }) {
  const retrieval = result.retrieval_evaluation, generation = result.evaluation;
  return <details className="chat-check stage-checks">
    <summary>Weighted RAG score: <strong>{Number.isFinite(result.score) ? `${metricLabel(result.score)} / 1.00` : 'Not scored'}</strong> · Details</summary>
    <dl>
      <dt>Retriever · Contextual relevancy (50%)</dt><dd>{metricLabel(retrieval?.score, retrieval?.status)}</dd>
      <GeneratorMetrics generation={generation} weighted />
    </dl>
    {Number.isInteger(retrieval?.top_k) && <p>Top‑k = {retrieval.top_k}: search returns up to {retrieval.top_k} ranked policies. Returned for this question: {retrieval.retrieved}.</p>}
    {retrieval?.total > 0 && <p>DeepEval marked {retrieval.relevant} of {retrieval.total} retrieved statements relevant.</p>}
    {retrieval?.passages?.length > 0 && <ol aria-label="Policies in retrieval order">{retrieval.passages.map(row =>
      <li key={row.rank}>#{row.rank} · {row.rule_id} v{row.version} · {metricLabel(row.score)}</li>)}</ol>}
    <p>Half the score comes from retrieval. The other half is the mean of faithfulness and answer quality. All three measurements are required; the grounding gate is separate.</p>
    {result.trace_url && <a className="text-link" href={result.trace_url} target="_blank" rel="noreferrer">Inspect these verdicts in LangWatch <ArrowUpRight size={13} /></a>}
  </details>;
}

function Evidence({ result }) {
  const { grounding_check: check, evaluation } = result;
  const noLookup = result.method === 'no_lookup', direct = result.method === 'current_policy_lookup', search = result.method === 'semantic_pgvector';
  const details = [
    ['Generation model', result.generation_model], ['Embedding model', search ? result.embedding_model : null],
    ['Retrieval method', search ? 'Semantic search · pgvector cosine distance' : null],
    ['Evaluation status', noLookup ? null : evaluation?.status],
    ['LangWatch trace ID', result.trace_id],
  ].filter(([, value]) => value != null);
  return <>
    {noLookup && <p className="chat-method"><strong>Conversation</strong> · No policy lookup.</p>}
    {direct && <p className="chat-method"><strong>Direct lookup</strong> · {result.citations.length ? 'Opened the cited policies by ID from the current handbook.' : 'Checked the current handbook by policy ID.'} No ranked search.</p>}
    {search && <p className="chat-method"><strong>Semantic search</strong> · Searched for policies by meaning and ranked the matches.</p>}
    {!noLookup && result.outcome === 'answered' && result.citations.length > 0 && <p className="chat-grounding">Published policy cited.</p>}
    {!noLookup && result.outcome === 'conversation' && <p className="chat-grounding">Conversational reply.</p>}
    {!noLookup && result.outcome === 'insufficient_evidence' && <p className="chat-grounding">Insufficient policy evidence.</p>}
    {!noLookup && check?.status && <p className="chat-grounding">Grounding gate: {check.status === 'insufficient' ? 'draft withheld' : check.status}
      {Number.isFinite(check.rating) && Number.isFinite(check.scale) && ` (${check.rating}/${check.scale})`}</p>}
    {!noLookup && result.citations.map((item, index) => <details className="chat-source" key={`${index}-${item.rule_id}-${item.version}`}>
      <summary><FileText size={15} aria-hidden="true" /><span>[{index + 1}] {item.rule_id} · Rule version {item.version}</span><ChevronDown size={14} aria-hidden="true" /></summary>
      <div className="chat-source-body">
        {item.title && <strong>{item.title}</strong>}
        {item.regulator && <p>Regulator: {item.regulator}</p>}
        {search && Number.isFinite(item.similarity) && <p>Retrieval similarity (cosine): {item.similarity.toFixed(3)} · Measures the source match, not answer trust.</p>}
        {item.quotes?.length > 0 && <><strong>Supporting quotes</strong>
          {item.quotes.map((quote, position) => <blockquote key={position}>{quote}</blockquote>)}
        </>}
        <strong>Full policy text</strong><blockquote>{item.text}</blockquote>
      </div>
    </details>)}
    {search && <StageChecks result={result} />}
    {direct && <div className="chat-check stage-checks"><strong>Generator metrics</strong><dl><GeneratorMetrics generation={evaluation} /></dl></div>}
    {(details.length > 0 || result.trace_url) && <details className="chat-check">
      <summary>Answer details</summary>
      {details.map(([label, value]) => <p key={label}>{label}: {value}</p>)}
      {result.trace_url && <a className="text-link" href={result.trace_url} target="_blank" rel="noreferrer">Open trace in LangWatch <ArrowUpRight size={13} /></a>}
    </details>}
  </>;
}

function Turn({ turn, retry, pending, latestEdition }) {
  const edition = editionNumber(turn.result?.handbook_version);
  return <div className="chat-turn">
    <div className="chat-user">
      <div className="chat-byline">You <time dateTime={new Date(turn.time).toISOString()}>{new Date(turn.time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time></div>
      <p>{turn.question}</p>
    </div>
    <div className="chat-assistant">
      <img src="/clausework.svg" width="27" height="27" alt="" />
      <div>
        <div className="chat-byline">Handbook assistant {edition !== null && <span>Handbook edition {edition}</span>}</div>
        {edition !== null && edition < latestEdition && <p className="chat-stale">A newer handbook edition ({latestEdition}) is available. Ask again to check the current wording.</p>}
        {turn.status === 'pending' ? <p className="chat-wait"><LoaderCircle className="rotating" size={15} aria-hidden="true" /> Preparing your reply…</p>
          : turn.status === 'error' ? <div className="chat-error"><p>Couldn’t retrieve an answer. {turn.error}</p><button className="text-link" disabled={pending} onClick={retry}><RotateCcw size={14} />Retry message</button></div>
          : <><p className="chat-answer">{turn.result.answer}</p><Evidence result={turn.result} /></>}
      </div>
    </div>
  </div>;
}

export default function PolicyChat({ data, chat }) {
  const { turns, draft, setDraft, pending, reset } = chat;
  const latestEdition = turns.reduce((latest, turn) => Math.max(latest, editionNumber(turn.result?.handbook_version) ?? 0), editionNumber(data.handbook_version) ?? 0);
  const composer = useRef(null), transcript = useRef(null), follow = useRef(true);
  const [confirmReset, setConfirmReset] = useState(false);
  useLayoutEffect(() => {
    const field = composer.current;
    field.style.height = 'auto';
    field.style.height = `${Math.min(112, field.scrollHeight)}px`;
  }, [draft]);
  useEffect(() => {
    if (!turns.length) transcript.current.scrollTop = 0;
    else if (follow.current) transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [turns]);
  function send(question, retryId) {
    if (pending || question.trim().length < 2) return;
    follow.current = true;
    setConfirmReset(false);
    chat.send(question, retryId);
    composer.current.focus({ preventScroll: true });
  }
  return <section className="policy-chat" aria-labelledby="chat-title">
    <header className="chat-header">
      <div><span className="chat-overline"><BookOpen size={14} />Employee Q&A</span><h1 id="chat-title">Handbook chat</h1>
        {latestEdition > 0 && <p className="chat-edition">Latest known handbook edition: {latestEdition}</p>}</div>
      {(turns.length > 0 || draft.length > 0) && (confirmReset ? <div className="chat-reset" role="group" aria-label="Start a new chat?">
        <span>Clear this chat?</span><button className="btn" onClick={() => setConfirmReset(false)}>Cancel</button><button className="btn primary" onClick={() => { reset(); setConfirmReset(false); composer.current.focus(); }}>Clear chat</button>
      </div> : <button className="btn" disabled={pending} onClick={() => setConfirmReset(true)}><MessageSquarePlus size={16} />New chat</button>)}
    </header>
    <div className="chat-scroll" ref={transcript} tabIndex={0} role="region" aria-label="Conversation" onScroll={(event) => {
      const box = event.currentTarget;
      follow.current = box.scrollHeight - box.clientHeight - box.scrollTop < 72;
    }}>
      {turns.length === 0 ? <Welcome rules={data.rules} send={send} /> : <div className="chat-thread" role="log" aria-label="Chat messages" aria-live="polite" aria-relevant="additions text">
        {turns.map((turn) => <Turn key={turn.id} turn={turn} pending={pending} latestEdition={latestEdition} retry={() => send(turn.question, turn.id)} />)}
      </div>}
    </div>
    <footer className="chat-footer"><div className="chat-compose-wrap">
      <form className="chat-compose" onSubmit={(event) => { event.preventDefault(); send(draft); }}>
        <textarea aria-label="Message the handbook assistant" ref={composer} rows="1" maxLength={questionLimit} placeholder="Message the handbook assistant…" value={draft} onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) { event.preventDefault(); send(draft); }
        }} />
        <button className="chat-send" type="submit" aria-label="Send message" title="Send message" disabled={pending || draft.trim().length < 2}><ArrowUp size={20} /></button>
      </form>
      <div className="chat-hint"><span>{data.trace_previews ? 'Demo trace previews are on. Use fictional details only.' : 'Don’t include customer details.'}</span><span>Shift + Enter for a new line</span></div>
    </div></footer>
  </section>;
}
