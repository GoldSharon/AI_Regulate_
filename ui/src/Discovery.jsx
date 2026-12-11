import React, { useEffect, useRef, useState } from 'react';
import { Database, Plus, ScanLine } from 'lucide-react';
import { fmtVersion } from './api';
import { Empty, Heading, SectionHead, Tag } from './common';
import { DiscoveryConnection, ModelConsent, regulators } from './DiscoveryConnection';

async function scanApi(path, signal, payload) {
  const response = await fetch(`/api/scan${path}`, {
    signal, cache: 'no-store', redirect: 'error',
    ...(payload && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }),
  });
  if (!response.ok) throw Object.assign(new Error(), { status: response.status });
  return response.json();
}

function useDemoCatalog() {
  const [catalog, setCatalog] = useState(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    scanApi('/catalog', controller.signal).then(data => {
      if (!Array.isArray(data?.tables) || !data.tables.every(item => typeof item?.id === 'string' && typeof item.regulator === 'string')) throw new Error();
      if (!controller.signal.aborted) setCatalog(data);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [attempt]);
  return { catalog, failed, retry: () => { setFailed(false); setCatalog(null); setAttempt(value => value + 1); } };
}

function scanError(custom, status) {
  if (!custom) return 'The demo scan did not finish. Check that the demo database is available and retry.';
  if (status === 403) return 'This connection was blocked. Ask the scanner administrator to allow the exact host:port in the server allowlist (CLAUSEWORK_SCAN_TARGETS).';
  if (status === 401) return 'Access was denied. Check the username, password and permission to inspect the schema.';
  if (status === 502) return 'Could not connect or read the catalog. Check the username, password, TLS settings and read access to the schema.';
  if (status === 413) return 'The schema exceeds the scan limit. Choose a smaller schema.';
  if ([400, 422].includes(status)) return 'Check the connection settings, credentials and TLS certificate, then try again.';
  if ([404, 405, 501].includes(status)) return 'The PostgreSQL scan is unavailable. Check that the service supports this connection and the schema exists.';
  return 'Could not complete the PostgreSQL scan. Check service availability, database access and TLS settings.';
}

export function Scan({ busy }) {
  const { catalog, failed, retry } = useDemoCatalog();
  const [scope, setScope] = useState('RBI'), [table, setTable] = useState(''), [ai, setAi] = useState(false);
  const [custom, setCustom] = useState(false), [scan, setScan] = useState({});
  const active = useRef(null), addButton = useRef(null), restoreFocus = useRef(false);
  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    if (!custom && restoreFocus.current) { addButton.current?.focus(); restoreFocus.current = false; }
  }, [custom]);

  function reset() {
    active.current?.abort(); active.current = null;
    setScan({});
  }
  function changeSource(next) {
    reset(); restoreFocus.current = !next; setCustom(next);
  }
  async function inspect(payload) {
    if (active.current || busy) return;
    const controller = new AbortController();
    active.current = controller;
    setScan({ pending: true });
    const source = custom ? `Custom schema · ${payload.regulator}` : `Built-in demo · ${scope || 'All workspaces'}${table ? ` · ${table}` : ''}`;
    const requestedAi = payload.ai;
    try {
      const result = await scanApi(custom ? '/postgres' : '', controller.signal, payload);
      if (!Array.isArray(result?.rows) || result.summary?.fields !== result.rows.length ||
        !result.rows.every(row => ['table', 'field', 'type', 'coverage'].every(key => typeof row?.[key] === 'string'))) throw new Error();
      if (!controller.signal.aborted) setScan({ result, source, requestedAi });
    } catch (error) {
      if (!controller.signal.aborted) setScan({ error: scanError(custom, error.status) });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  const engine = ['PostgreSQL', 'SQLite'].includes(catalog?.engine) ? catalog.engine : '';
  const tables = (catalog?.tables || []).filter(item => !scope || item.regulator === scope);
  return <>
    <Heading label="AI agents / Discovery" title="Personal-data scanner" description="Inspect table names, column names and SQL types against a regulator’s approved data uses. No customer rows are read.">
      {!custom && <button ref={addButton} className="btn" onClick={() => changeSource(true)}><Plus size={16} aria-hidden="true" />Add connection</button>}
    </Heading>
    <section className="panel pad" aria-labelledby="scan-source">
      <div className="agent-intro"><span className="feature-icon"><Database size={24} aria-hidden="true" /></span><div>
        <span className="kicker">{custom ? 'One-time connection' : 'Built-in demo'}</span>
        <h2 id="scan-source">{custom ? 'PostgreSQL schema' : 'Fictional discovery database'}</h2>
        <p className="muted">{custom ? 'A schema does not declare how a field is used. Even a registered field can be marked “Unknown purpose”.' : <>{engine && <>Demo catalog: {engine}. </>}The demo register is fictional. A flag calls for review; it is not a legal ruling.</>}</p>
      </div></div>
      {custom ? scan.result ? <div className="stack"><p>Connection details cleared. No connection was saved.</p><div className="flex flex-wrap gap-2">
        <button className="btn" onClick={reset}>Add another connection</button><button className="btn" onClick={() => changeSource(false)}>Back to demo</button>
      </div></div> : <DiscoveryConnection busy={busy} pending={scan.pending} error={scan.error} modelAvailable={catalog?.live_available !== false} onScan={inspect} onCancel={() => changeSource(false)} />
      : failed ? <div role="alert">Could not load the demo catalog. You can still add a PostgreSQL connection. <button className="btn" onClick={retry}>Retry catalog</button></div>
      : !catalog ? <p role="status">Loading demo tables…</p> :
        <fieldset className="stack" disabled={busy || scan.pending}>
          <legend className="sr-only">Demo scan settings</legend>
          <div className="flex flex-wrap gap-4">
            <label className="field">Regulator workspace<select value={scope} onChange={event => { setScope(event.target.value); setTable(''); reset(); }}>{['', ...regulators].map(value => <option key={value} value={value}>{value || 'All workspaces'}</option>)}</select></label>
            <label className="field">Demo table<select value={table} onChange={event => { setTable(event.target.value); reset(); }}><option value="">All tables in scope</option>{tables.map(item => <option key={item.id} value={item.id}>{item.id}</option>)}</select></label>
          </div>
          <ModelConsent available={catalog.live_available === true} checked={ai} onChange={event => { setAi(event.target.checked); reset(); }} />
          {!tables.length && <p role="status">No demo tables are available in this workspace.</p>}
          {scan.error && <p className="error" role="alert">{scan.error}</p>}
          <div><button className="btn primary" disabled={!tables.length} onClick={() => inspect({ regulator: scope || null, table: table || null, ai })}><ScanLine size={16} aria-hidden="true" />{scan.pending ? 'Inspecting schema…' : scan.error ? 'Retry demo scan' : scan.result ? 'Run scan again' : 'Run scan'}</button></div>
        </fieldset>}
      <div role="status">{scan.pending && <p className="mt-2 muted">{custom ? 'Connecting and inspecting PostgreSQL metadata… Cancel stops waiting for this request.' : 'Inspecting demo metadata…'}</p>}</div>
    </section>
    {scan.result && <ScanResults {...scan} custom={custom} />}
  </>;
}

function reviewWarning(requested, status) {
  if (!requested || ['Completed', 'Not requested', 'No fields to classify'].includes(status)) return null;
  if (typeof status === 'string' && status.includes('64-field')) return 'AI review skipped: the selection exceeds the 64-field limit. Showing local checks.';
  return 'AI review did not finish. Showing local checks only.';
}

function ScanResults({ result, source, requestedAi, custom }) {
  const [filter, setFilter] = useState('All fields');
  const region = useRef(null);
  useEffect(() => { region.current?.focus(); }, []);
  const rows = result.rows.filter(item => filter === 'All fields' ||
    (filter === 'Sensitive indicators' ? item.sensitivity : filter === 'Outside allowlist' ? item.coverage !== 'Allowed' : item.coverage === 'Allowed'));
  const totals = result.summary, evaluation = !custom && result.evaluation;
  const warning = reviewWarning(requestedAi, result.ai_status);
  return <section ref={region} tabIndex={-1} className="section" aria-label={`Scan results: ${source}`}>
      <SectionHead title="Scan results" note={`${source} · ${totals.fields} ${totals.fields === 1 ? 'column' : 'columns'} inspected`}>
        <select aria-label="Filter scan results" value={filter} onChange={event => setFilter(event.target.value)}>{['All fields', 'Outside allowlist', 'Sensitive indicators', 'Allowed uses'].map(name => <option key={name}>{name}</option>)}</select>
      </SectionHead>
      {warning && <p role="status" className="mb-4">{warning}</p>}
      {(evaluation || result.trace_id) && <div className="panel pad mb-4 stack">
        {evaluation && <div><h3>Flagging faithfulness · {evaluation.score == null ? 'Not scored' : new Intl.NumberFormat(undefined, {style: 'percent', maximumFractionDigits: 1}).format(evaluation.score)}</h3>
          <p>{evaluation.score == null ? 'No raised flags could be graded.' : `${evaluation.supported_flags} of ${evaluation.graded_flags} graded flags have the correct policy reason, citation and sensitivity label.`}</p>
          <p className="muted">Demo reference covers {evaluation.reference_fields} of {evaluation.inspected_fields} inspected fields · {evaluation.ungraded_flags} ungraded flags · {evaluation.missed_flags} expected flags missed.</p></div>}
        {result.trace_id && <p className="doc-meta break-all">{result.trace_url ? <a className="text-link" href={result.trace_url} target="_blank" rel="noreferrer">Open LangWatch trace</a> : 'Trace ID'} <code>{result.trace_id}</code></p>}</div>}
      <div className="stack">{rows.map(item => <article className="panel pad" key={`${item.regulator}:${item.table}:${item.field}`}>
        <div className="section-head"><div className="min-w-0"><div className="kicker break-all">{item.regulator} / {item.table}</div><h3 className="break-all">{item.field}</h3></div><Tag type={item.coverage === 'Allowed' ? 'approved' : 'flagged'}>{item.coverage}</Tag></div>
        <p><b>SQL type:</b> {item.type}{!custom && <> · <b>Declared purpose:</b> {item.purpose || 'Not recorded'}</>}</p><p className="muted mt-2">{item.reason}</p>
        {item.sensitivity && <p className="mt-2"><b>Sensitive indicator:</b> {item.sensitivity} · {item.sensitivity_source}</p>}
        {!!item.allowed_uses?.length && <details className="details"><summary>Approved-use evidence</summary>{item.allowed_uses.map(use => <div className="mt-2" key={`${use.rule_id}:${use.purpose}`}><b>{use.rule_id} · {fmtVersion(use.version)}</b> · {use.purpose}<blockquote>{use.text}</blockquote></div>)}</details>}
        {!!item.stale_uses?.length && <details className="details"><summary>Stale policy pins (not authorizing)</summary>{item.stale_uses.map(use => <div className="mt-2" key={`${use.rule_id}:${use.version}:${use.purpose}`}><b>{use.rule_id} · {fmtVersion(use.version)}</b> · {use.purpose}<p>{use.current_version == null ? 'Policy no longer published' : `Current policy: ${fmtVersion(use.current_version)}`}</p>{use.text && <blockquote>{use.text}</blockquote>}</div>)}</details>}
      </article>)}{!rows.length && <Empty title={totals.fields ? 'No matching fields' : 'No visible columns'}>{totals.fields ? 'Try another result filter.' : 'Check the selected scope and whether the account can see the intended schema.'}</Empty>}</div>
    </section>;
}
