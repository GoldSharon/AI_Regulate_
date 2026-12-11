import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Archive, BookOpen, ChevronDown, ClipboardList, Database, FilePlus2, ListChecks, RefreshCw, ScanLine } from 'lucide-react';
import { api, enc, fmtVersion, officer } from './api';
import { Empty, Tag } from './common';
import './allowed-data.css';

const operations = { add: 'Add a use', modify: 'Modify a use', remove: 'Remove a use' };
const entryFields = { table: 'Table', field: 'Field', purpose: 'Allowed purpose', owner: 'Responsible owner' };
const ruleKey = (id, version) => JSON.stringify([id, version]);
const fieldName = (entry) => `${entry.table}.${entry.field}`;

function PolicyEvidence({ id, version, text, title, citations, current }) {
  return <div className="adu-evidence">
    <div className="adu-caption"><BookOpen size={15} /> Policy evidence</div>
    <strong>{[title, id, version != null && fmtVersion(version)].filter(Boolean).join(' · ') || 'No policy selected'}</strong>
    {current === false && <p className="adu-warning">This pinned policy version is no longer current.</p>}
    <blockquote>{text || 'No wording supplied for this policy version.'}</blockquote>
    {!!citations?.length && <ul className="adu-citations">{citations.map((citation, index) => <li key={index}>
      <strong>{[citation.source_id, citation.clause && `Clause ${citation.clause}`, citation.page && `p. ${citation.page}`].filter(Boolean).join(' · ')}</strong>
      {citation.quote && <blockquote>{citation.quote}</blockquote>}
    </li>)}</ul>}
  </div>;
}

function EntryEvidence({ entry }) {
  return <PolicyEvidence id={entry.rule_id} version={entry.rule_version} title={entry.policy_title} text={entry.policy_text}
    citations={entry.citations} current={entry.policy_current} />;
}

function RegisterHeader({ register, historical, busy, load }) {
  const Icon = historical ? Archive : Database;
  return <header className={`adu-cover${historical ? ' adu-archived' : ''}`}>
    <div className="adu-cover-main">
      <div className="adu-imprint"><Icon size={17} /> {register.regulator} / {historical ? 'Historical snapshot' : 'Current publication'}</div>
      <h2>{historical ? 'Archived register' : 'Published register'}</h2>
      <p>{historical ? `Read-only snapshot. The current register is ${fmtVersion(register.current_version)}. Drafts and scans are only available in the current view.`
        : 'Fields, purposes and owners approved for use under this regulator’s policies.'}</p>
      <dl className="adu-totals">{[['published use', register.entries.length], ['table', new Set(register.entries.map(entry => entry.table)).size], ['version', register.versions.length]].map(([label, count]) =>
        <div key={label}><dt>{label}{count === 1 ? '' : 's'}</dt><dd>{count}</dd></div>)}</dl>
    </div>
    <div className="adu-edition">
      <label className="field">Published version<select disabled={busy} value={register.version} onChange={event => {
        const version = Number(event.target.value);
        load(version === register.current_version ? null : version);
      }}>{register.versions.map(version => <option value={version} key={version}>{fmtVersion(version)} · {version === register.current_version ? 'Current' : 'Historical'}</option>)}</select></label>
      <button className="btn" disabled={busy} onClick={() => load()}><RefreshCw size={15} /> {historical ? 'Return to current' : 'Refresh register'}</button>
    </div>
  </header>;
}

function EntryLedger({ register, historical, canWrite, busy, propose }) {
  return <section className="panel adu-panel">
    <div className="adu-heading"><div><h3>Approved uses</h3><p>Open a field to read its pinned policy and supporting evidence.</p></div>
      {!historical && canWrite && <button className="btn primary" disabled={busy} onClick={propose}><FilePlus2 size={16} /> Propose a change</button>}
    </div>
    {register.entries.length ? <div className="adu-ledger">
      <div className="adu-columns adu-labels" aria-hidden="true"><span>Field / table</span><span>Allowed purpose</span><span>Responsible owner</span></div>
      {register.entries.map(entry => <details key={entry.id} className="adu-record">
        <summary className="adu-columns"><span className="adu-identifier"><strong>{entry.field}</strong><code>{entry.table}</code></span>
          <span><small className="adu-mobile-label">Allowed purpose</small>{entry.purpose}</span>
          <span><small className="adu-mobile-label">Owner</small>{entry.owner}</span><ChevronDown size={16} />
          {entry.policy_current === false && <span className="adu-pin-note">Superseded policy · excluded from current scan permissions</span>}
        </summary><EntryEvidence entry={entry} />
      </details>)}
    </div> : <Empty title="No approved uses in this version" icon={Database}>There are no published data uses in this snapshot.</Empty>}
  </section>;
}

function ProposalForm({ register, busy, saving, submit, cancel }) {
  const [operation, setOperation] = useState(register.live_available || !register.entries.length ? 'add' : 'remove');
  const [target, setTarget] = useState(''), [description, setDescription] = useState('');
  const removal = operation === 'remove';
  const selected = register.entries.find(entry => entry.id === target);
  const example = register.regulator === 'RBI' && register.entries.find(entry => entry.table === 'customer_profiles' && entry.field === 'customer_id' && entry.policy_current !== false);
  const ready = description.trim().length >= 5 && (operation === 'add' || selected) && (removal || register.live_available);
  function useExample() {
    setOperation('modify'); setTarget(example.id);
    setDescription('For customer onboarding only, record the customer ID under the name “customer reference” in customer profiles instead of customer_id. Keep the same team responsible.');
  }
  return <form className="adu-form" onSubmit={event => {
    event.preventDefault();
    if (ready && !busy) submit({ operation, description: description.trim(), target_id: operation === 'add' ? null : target, base_version: register.version });
  }}>
    <fieldset disabled={busy} className="adu-stack"><legend>New proposal</legend>
      <p className="adu-note">Based on {fmtVersion(register.version)}. Saving a draft does not change any approved use.</p>
      <div className="adu-inputs"><label className="field">Operation<select value={operation} onChange={event => setOperation(event.target.value)}>
        {Object.entries(operations).map(([value, label]) => <option key={value} value={value} disabled={value !== 'add' && !register.entries.length}>{label}</option>)}
      </select></label>
      {operation !== 'add' && <label className="field">Target use<select value={target} required onChange={event => setTarget(event.target.value)}>
        <option value="">Select an approved use</option>{register.entries.map(entry => <option key={entry.id} value={entry.id}>{fieldName(entry)} · {entry.purpose}</option>)}
      </select></label>}</div>
      {operation !== 'add' && selected && <EntryEvidence entry={selected} />}
      <label className="field">Change description (at least 5 characters)<textarea rows={3} required minLength={5} maxLength={2000} value={description} onChange={event => setDescription(event.target.value)}
        placeholder={removal ? 'Explain why this use should be removed.' : 'Describe the table, field, purpose and owner.'} /></label>
      {example && register.live_available && <button type="button" className="text-link adu-inline" onClick={useExample}>Use RBI onboarding example</button>}
      {!removal && <details className="adu-scan-policies"><summary>Published policies in scope ({register.rules.length})</summary>
        {register.rules.map(rule => <PolicyEvidence key={ruleKey(rule.id, rule.version)} {...rule} />)}</details>}
      <p className={removal || register.live_available ? 'adu-note' : 'adu-warning'}>{removal ? 'Removal is explicit: only the selected use is proposed for removal. No model is called.'
        : register.live_available ? 'A live model drafts the entry against published policy. A new snake_case field can be an alias; the register does not change the physical database.'
        : 'Live drafting is unavailable. Add and modify require the configured model; explicit removals do not.'}</p>
      <div className="adu-actions"><button className="btn primary" disabled={!ready}>{saving ? 'Saving draft…' : removal ? 'Save removal draft' : 'Generate draft'}</button>
        <button className="btn" type="button" onClick={cancel}>Cancel</button></div>
    </fieldset>
  </form>;
}

function ReviewDraft({ proposal, register, busy, canWrite, decide, saving }) {
  const target = register.entries.find(entry => entry.id === proposal.target_id);
  const entry = proposal.entry || (proposal.operation === 'remove' ? target : null);
  const [fields, setFields] = useState(() => Object.fromEntries(Object.keys(entryFields).map(name => [name, entry?.[name] ?? ''])));
  const [policy, setPolicy] = useState(ruleKey(entry?.rule_id, entry?.rule_version)), [comment, setComment] = useState('');
  const stale = proposal.base_version !== register.current_version;
  const editable = canWrite && !stale && proposal.operation !== 'remove';
  const rule = register.rules.find(item => ruleKey(item.id, item.version) === policy);
  const pinnedRule = register.rules.find(item => item.id === entry?.rule_id && item.version === entry?.rule_version);
  const values = Object.fromEntries(Object.entries(fields).map(([name, value]) => [name, value.trim()]));
  const unchanged = editable && target && rule?.id === target.rule_id && rule.version === target.rule_version && Object.keys(values).every(name => values[name] === target[name]);
  const duplicate = editable && register.entries.some(item => item.id !== proposal.target_id && item.table === values.table && item.field === values.field && item.purpose.toLowerCase() === values.purpose.toLowerCase());
  const approvable = !stale && !duplicate && !unchanged && comment.trim() && (proposal.operation === 'remove' ? !!target : rule && Object.values(values).every(Boolean));
  function approve(event) {
    event.preventDefault();
    if (!approvable || busy || !canWrite) return;
    const updates = editable ? { entry: { ...values, rule_id: rule.id, rule_version: rule.version } } : {};
    decide(proposal.id, { decision: 'approve', comment: comment.trim(), ...updates });
  }
  return <div className="adu-review">
    {stale && <p className="adu-warning">Stale draft: based on {fmtVersion(proposal.base_version)}, not current {fmtVersion(register.current_version)}. Reject it and draft again against the current register.</p>}
    {proposal.target_id && <p><b>Target use:</b> {target ? `${fieldName(target)} · ${target.purpose}` : proposal.target_id}</p>}
    {proposal.operation === 'remove' && <p className="adu-warning">Publishing removes this allowed use from the register. It does not delete a database field.</p>}
    <form onSubmit={approve}><fieldset disabled={busy} className="adu-stack">
      {editable ? <><div className="adu-inputs">{Object.entries(entryFields).map(([name, label]) => <label key={name} className="field">{label}
        <input required maxLength={{ table: 63, field: 63, purpose: 200, owner: 160 }[name]}
          pattern={name === 'field' || name === 'table' ? '[a-z][a-z0-9_]{0,62}' : undefined}
          title={name === 'field' || name === 'table' ? 'Use lowercase letters, digits and underscores, starting with a letter.' : undefined}
          value={fields[name]} onChange={event => setFields({ ...fields, [name]: event.target.value })} /></label>)}</div>
        <label className="field">Published policy<select value={rule ? policy : ''} required onChange={event => setPolicy(event.target.value)}>
          <option value="">Select a published policy</option>{register.rules.map(item => <option key={ruleKey(item.id, item.version)} value={ruleKey(item.id, item.version)}>{item.title} · {item.id} · {fmtVersion(item.version)}</option>)}
        </select></label></> : entry && <dl className="adu-read-fields">{Object.entries(entryFields).map(([name, label]) => <div key={name}><dt>{label}</dt><dd>{entry[name]}</dd></div>)}</dl>}
      {editable && rule ? <PolicyEvidence id={rule.id} version={rule.version} title={rule.title} text={rule.text} citations={rule.citations} />
        : entry && <PolicyEvidence id={entry.rule_id} version={entry.rule_version} text={entry.policy_text ?? pinnedRule?.text} citations={entry.citations ?? pinnedRule?.citations} current={entry.policy_current} />}
      {(unchanged || duplicate) && <p className="adu-warning" role="status">{unchanged ? 'These fields match the existing use. Make a change or reject the draft.' : 'This table, field and purpose are already registered. Edit the use or reject the draft.'}</p>}
      {canWrite && <><label className="field">Decision comment (required)<textarea rows={2} required maxLength={1000} value={comment} onChange={event => setComment(event.target.value)} /></label>
        <div className="adu-actions"><button className="btn danger" type="button" disabled={!comment.trim()} onClick={() => decide(proposal.id, { decision: 'reject', comment: comment.trim() })}>
          {saving === `reject:${proposal.id}` ? 'Rejecting…' : 'Reject draft'}</button>
          <button className="btn primary" disabled={!approvable}>{saving === `approve:${proposal.id}` ? 'Publishing…' : 'Approve and publish'}</button></div></>}
    </fieldset></form>
  </div>;
}

function ProposalQueue({ register, canWrite, busy, composing, setComposing, create, decide, saving }) {
  const pending = register.proposals.filter(item => item.status === 'Pending');
  const decided = register.proposals.filter(item => item.status !== 'Pending');
  return <section className="panel adu-panel"><div className="adu-heading"><div><h3>Proposals</h3>
    <p>{canWrite ? 'Review the wording and policy before publishing a new register version.' : 'Read-only access. Only the Compliance officer can draft, approve or reject a change.'}</p></div>
    {canWrite && !composing && <button className="btn primary" disabled={busy} onClick={() => setComposing(true)}><FilePlus2 size={16} /> Propose a change</button>}</div>
    {canWrite && composing && <ProposalForm register={register} busy={busy} saving={saving === 'create'} submit={create} cancel={() => setComposing(false)} />}
    <h4 className="adu-caption">Pending review · {pending.length}</h4>
    {pending.length ? pending.map(proposal => <details className="adu-draft" key={proposal.id}>
      <summary><div><div className="adu-actions"><Tag type="pending">Pending</Tag><strong>{operations[proposal.operation]}</strong>
        {proposal.base_version !== register.current_version && <Tag type="flagged">Stale draft</Tag>}</div>
        <p>{proposal.description}</p><small>Based on {fmtVersion(proposal.base_version)}{proposal.model && ` · ${proposal.model}`}</small></div><ChevronDown size={16} /></summary>
      <ReviewDraft {...{ proposal, register, busy, canWrite, decide, saving }} /></details>) : <p className="adu-quiet">No drafts awaiting review.</p>}
    <h4 className="adu-caption">Decision history · {decided.length}</h4>
    {decided.length ? decided.map(proposal => <article key={proposal.id} className="adu-decision"><div className="adu-actions"><Tag>{proposal.status}</Tag>
      <strong>{operations[proposal.operation]}</strong><small>Based on {fmtVersion(proposal.base_version)}</small></div><p>{proposal.description}</p>
      {proposal.published_version != null && <p className="adu-note">Published in {fmtVersion(proposal.published_version)}</p>}
      {proposal.comment && <p className="adu-note">Decision: {proposal.comment}</p>}</article>) : <p className="adu-quiet">No recorded decisions.</p>}
  </section>;
}

function ScanPanel({ register, busy, refresh }) {
  const [result, setResult] = useState(null), [error, setError] = useState(''), [scanning, setScanning] = useState(false);
  async function scan() {
    setScanning(true); setResult(null); setError('');
    try {
      const report = await api('scan', { regulator: register.regulator, ai: false });
      if (report?.register_versions?.[register.regulator] !== register.version) throw new Error('The scan could not be matched to this register version. Refresh the register and scan again.');
      if (!Array.isArray(report.rows) || !report.summary) throw new Error('The scan response is incomplete. Run the scan again.');
      setResult(report);
    } catch (failure) { setError(failure.message); }
    finally { setScanning(false); }
  }
  return <section className="panel adu-panel"><div className="adu-heading"><div><h3>Schema scan</h3>
    <p>Check database fields against the current register. No customer rows are read and no model is called.</p></div>
    <button className="btn primary" disabled={busy || scanning} onClick={scan}><ScanLine size={16} />{scanning ? 'Scanning…' : result ? 'Run scan again' : 'Run scan'}</button></div>
    {error && <div className="adu-warning" role="alert">{error} <button className="text-link" disabled={busy} onClick={() => refresh()}>Refresh register</button></div>}
    {scanning && <p className="adu-quiet" role="status">Inspecting the {register.regulator} database schema…</p>}
    {!result && !error && !scanning && <Empty title="No scan in this view" icon={ScanLine}>Run a scan to see coverage and sensitivity flags for {fmtVersion(register.version)}.</Empty>}
    {result && <><p role="status" className="sr-only">Scan complete. {result.rows.length} fields inspected.</p>
      {!result.rows.length && <Empty title="No fields found" icon={ScanLine}>No columns were found for {register.regulator}.</Empty>}
      {result.rows.map(row => <article className="adu-scan-row" key={fieldName(row)}><div className="adu-actions"><Tag type={row.status === 'flagged' ? 'flagged' : 'published'}>{row.status === 'flagged' ? 'Flagged' : 'Not flagged'}</Tag>
        <strong>{fieldName(row)}</strong><small>{row.type}</small></div>
        <p><b>{row.coverage}.</b> {row.reason}</p>
        {row.sensitivity && <p><b>Sensitive indicator:</b> {row.sensitivity}{row.sensitivity_source && ` · ${row.sensitivity_source}`}</p>}
        <p className="adu-note">Declared purpose: {row.purpose || 'Not recorded'}</p>
        {[[row.allowed_uses, 'Approved-use evidence'], [row.stale_uses, 'Superseded policy evidence']].map(([uses, label]) =>
          !!uses?.length && <details className="adu-scan-policies" key={label}><summary>{label} ({uses.length})</summary>
            {uses.map((use, index) => <PolicyEvidence key={index} id={use.rule_id} version={use.version} text={use.text} title={use.purpose} current={uses === row.stale_uses ? false : undefined} />)}</details>)}
      </article>)}</>}
  </section>;
}

export default function AllowedDataUses({ regulator, workspace, role, busy, mutate }) {
  const path = `data-register/${enc(regulator)}`;
  const request = useRef(0);
  const [register, setRegister] = useState(null), [error, setError] = useState('');
  const [area, setArea] = useState('entries'), [composing, setComposing] = useState(false), [saving, setSaving] = useState('');
  const load = useCallback(async (version = null) => {
    const sequence = ++request.current;
    setRegister(null); setError(''); setComposing(false);
    try {
      const response = await api(path + (version == null ? '' : `?version=${enc(version)}`));
      if (response?.regulator !== regulator || !Number.isInteger(response.version) || !Number.isInteger(response.current_version) ||
        response.version !== (version ?? response.current_version) || ['entries', 'rules', 'proposals', 'versions'].some(name => !Array.isArray(response[name]))) {
        throw new Error('The requested register snapshot was not returned. Refresh to load the current register.');
      }
      if (sequence === request.current) setRegister(response);
    } catch (failure) { if (sequence === request.current) setError(failure.message); }
  }, [path, regulator]);
  useEffect(() => { load(); return () => { request.current++; }; }, [load, workspace]);
  const historical = register && register.version !== register.current_version;
  const canWrite = role === officer;
  const blocked = busy || !!saving;
  async function write(action, suffix, body, message) {
    if (!register || historical || !canWrite || blocked) return;
    setSaving(action);
    let accepted = false;
    try {
      const refreshed = await mutate(async () => {
        await api(`${path}/proposals${suffix}`, { ...body, role });
        accepted = true;
        setRegister(null); setComposing(false);
      }, message);
      if (accepted && !refreshed) await load();
    } finally { setSaving(''); }
  }
  if (!register) return <section className="panel pad" aria-label="Allowed data uses">
    {error ? <><p role="alert"><strong>Register unavailable.</strong> {error}</p><button className="btn mt-3" onClick={() => load()}>Load latest register</button></>
      : <p role="status">Loading {regulator} register…</p>}
  </section>;
  const pending = register.proposals.filter(item => item.status === 'Pending').length;
  return <div className="adu"><RegisterHeader {...{ register, historical, load }} busy={blocked} />
    {!historical && <nav className="adu-nav" aria-label="Register views">{[['entries', 'Approved uses', ListChecks], ['proposals', 'Proposals', ClipboardList], ['scan', 'Schema scan', ScanLine]].map(([id, label, Icon]) =>
      <button key={id} aria-current={area === id ? 'true' : undefined} disabled={!!saving} onClick={() => { setArea(id); setComposing(false); }}>
        <Icon size={16} />{label}{id === 'proposals' && <span aria-label={`${pending} pending`}>{pending}</span>}</button>)}</nav>}
    {historical || area === 'entries' ? <EntryLedger {...{ register, historical, canWrite }} busy={blocked} propose={() => { setArea('proposals'); setComposing(true); }} />
      : area === 'scan' ? <ScanPanel key={`${regulator}:${register.version}`} register={register} busy={blocked} refresh={load} />
      : <ProposalQueue {...{ register, canWrite, composing, setComposing, saving }} busy={blocked}
        create={body => write('create', '', body, 'Pending proposal saved. The published register is unchanged.')}
        decide={(id, body) => write(`${body.decision}:${id}`, `/${enc(id)}/decision`, body, body.decision === 'approve' ? 'Proposal published. Loading the latest register.' : 'Draft rejected. The published register is unchanged.')} />}
  </div>;
}
