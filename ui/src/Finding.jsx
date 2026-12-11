import React, { useMemo, useState } from 'react';
import { ArrowLeft, Check, Copy, FilePenLine, ShieldCheck, X } from 'lucide-react';
import { api, citationKey, enc, fmtDate, fmtVersion, go, officer, states } from './api';
import { AuditList, Citation, Empty, Heading, SectionHead, Tag } from './common';
import { wordDiff } from './diff';

function TraceReference({ id }) {
  const [message, setMessage] = useState('');
  async function copy() {
    try {
      await navigator.clipboard.writeText(String(id));
      setMessage('Trace ID copied.');
    } catch {
      setMessage('Clipboard unavailable. Select the trace ID to copy it manually.');
    }
  }
  return (
    <div className="trace-ref">
      <div className="flex items-center justify-between gap-2">
        <strong>Trace ID</strong>
        <button className="text-link" onClick={copy} aria-label="Copy trace ID">
          <Copy size={14} />
          Copy
        </button>
      </div>
      <code>{id}</code>
      {message && (
        <p role="status" className="meta">
          {message}
        </p>
      )}
    </div>
  );
}

function Diff({ before, after, published }) {
  const chunks = useMemo(() => wordDiff(before, after), [before, after]);
  return (
    <>
      <div className="diff-key">
        <span>
          <i className="added" />
          Added text
        </span>
        <span>
          <i className="removed" />
          Removed text
        </span>
      </div>
      <div className="diff-text">
        {chunks.map(({ type, text }, index) =>
          type === 'added' ? (
            <ins key={index}>{text}</ins>
          ) : type === 'removed' ? (
            <del key={index}>{text}</del>
          ) : (
            <React.Fragment key={index}>{text}</React.Fragment>
          ),
        )}
      </div>
      <details className="details">
        <summary>Read both versions in full</summary>
        <h4>{published ? 'Wording before sign-off' : 'Current wording'}</h4>
        <p className="preserve">{before || 'No existing rule text.'}</p>
        <h4>{published ? 'Wording signed off' : 'Proposed wording'}</h4>
        <p className="preserve">{after || 'No replacement text.'}</p>
      </details>
    </>
  );
}
function Decision({ row, data, role, setRole, mutate, busy }) {
  const required =
    row.status === states[0] ? officer : row.status === states[1] ? row.reviewer : null;
  const [editing, setEditing] = useState(false),
    [proposal, setProposal] = useState(row.proposal || ''),
    [comment, setComment] = useState(''),
    [error, setError] = useState('');
  const [selected, setSelected] = useState((row.citations || []).map(citationKey));
  const [dueDate, setDueDate] = useState(row.due_date || '');
  const originals = (row.citations || [])
    .filter((item) => item.source_id === row.source_id)
    .map(citationKey);
  const choices = [
    ...new Map(
      [...(row.citations || []), ...data.sources.flatMap((item) => item.clauses || [])].map(
        (item) => [citationKey(item), item],
      ),
    ).values(),
  ];
  const citations = choices.filter((item) => selected.includes(citationKey(item)));
  const second = row.status === states[1];
  async function submit(decision) {
    setError('');
    if (!required || role !== required) return setError('Switch to the assigned reviewer first.');
    if (!comment.trim()) return setError('Enter a decision comment for the audit trail.');
    if (decision === 'edit' && !proposal.trim())
      return setError('The proposed wording cannot be blank.');
    if (decision === 'edit' && !citations.length)
      return setError('Select at least one supporting source clause.');
    if (
      decision === 'edit' &&
      !(originals.length ? originals : (row.citations || []).map(citationKey)).some((key) =>
        selected.includes(key),
      )
    )
      return setError('Retain at least one original citation on this finding.');
    if (decision === 'approve' && !second && dueDate && !/^\d{4}-\d{2}-\d{2}$/.test(dueDate))
      return setError('Choose a valid remediation due date (yyyy-mm-dd).');
    if (
      decision === 'edit' &&
      proposal === row.proposal &&
      selected.length === (row.citations || []).length &&
      (row.citations || []).every((item) => selected.includes(citationKey(item)))
    )
      return setError('Change the wording or supporting citations before saving.');
    const ok = await mutate(
      () =>
        api(`findings/${enc(row.id)}/decision`, {
          decision,
          role,
          revision: row.revision,
          comment: comment.trim(),
          ...(decision === 'edit' ? { proposal, citations } : {}),
          ...(decision === 'approve' && !second && dueDate ? { due_date: dueDate } : {}),
        }),
      decision === 'edit'
        ? 'Edited proposal saved for compliance review.'
        : decision === 'reject'
          ? 'Finding rejected.'
          : second
            ? 'Second approval recorded.'
            : 'Compliance approval recorded.',
    );
    if (ok) {
      setEditing(false);
      setComment('');
    }
  }
  return (
    <section className="panel pad">
      <SectionHead title="Review decision" />
      <div className="decision-stage">
        <ShieldCheck size={19} />
        <div>
          <strong>
            {required
              ? `Stage ${second ? '2' : '1'} of 2 · ${second ? 'Owner approval' : 'Compliance approval'}`
              : row.status}
          </strong>
          <p>
            {required
              ? `Assigned reviewer: ${required}`
              : row.status === 'Published'
                ? row.operation === 'retire' ? 'The rule has been retired from current policies.'
                  : row.operation === 'retain' ? 'Sign-off is recorded. The published policy wording is unchanged.'
                  : 'The approved policy change is published.'
                : row.status === 'Rejected'
                  ? 'This review is closed.'
                  : 'No reviewer is available for this stage.'}
          </p>
        </div>
      </div>
      {required &&
        (role !== required ? (
          <div className="mt-4">
            <p className="muted mb-3">
              You are viewing as {role}. Only the assigned reviewer can act.
            </p>
            <button className="btn" disabled={busy} onClick={() => setRole(required)}>
              Switch to {required}
            </button>
          </div>
        ) : (
          <fieldset disabled={busy} className="stack mt-4">
            {editing && (
              <>
                <label className="field">
                  Proposed wording
                  <textarea
                    maxLength={16000}
                    rows="6"
                    value={proposal}
                    onChange={(event) => setProposal(event.target.value)}
                  />
                </label>
                <fieldset className="citation-picker">
                  <legend>Supporting citations</legend>
                  <p className="muted mb-2">
                    Choose clauses from any source document. Keep at least one original citation.
                  </p>
                  {choices.map((item) => {
                    const key = citationKey(item);
                    return (
                      <label key={key}>
                        <input
                          type="checkbox"
                          checked={selected.includes(key)}
                          onChange={(event) =>
                            setSelected(
                              event.target.checked
                                ? [...selected, key]
                                : selected.filter((id) => id !== key),
                            )
                          }
                        />
                        <span>
                          <strong>
                            {item.source_id} · {item.clause} · p. {item.page}
                          </strong>
                          <span className="preserve">{item.quote}</span>
                        </span>
                      </label>
                    );
                  })}
                  {!choices.length && <p>No source clauses available.</p>}
                </fieldset>
                {second && (
                  <p className="hint">
                    Saving an owner edit sends the new revision back to compliance review.
                  </p>
                )}
              </>
            )}
            {!second && !editing && (
              <label className="field">
                Owner remediation due date (optional)
                <input
                  name="due_date"
                  type="date"
                  value={dueDate}
                  onChange={(event) => setDueDate(event.target.value)}
                />
                <small>
                  Internal target for the owner task; separate from the regulatory trigger.
                </small>
              </label>
            )}
            <label className="field">
              Decision comment
              <textarea
                maxLength={2000}
                rows="2"
                placeholder="Explain your decision for the audit trail…"
                value={comment}
                onChange={(event) => setComment(event.target.value)}
              />
            </label>
            {error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              {editing ? (
                <>
                  <button className="btn primary" onClick={() => submit('edit')}>
                    Save edit
                  </button>
                  <button
                    className="btn"
                    onClick={() => {
                      setEditing(false);
                      setError('');
                      setProposal(row.proposal || '');
                      setSelected((row.citations || []).map(citationKey));
                    }}
                  >
                    Cancel edit
                  </button>
                </>
              ) : (
                <>
                  <button className="btn primary" onClick={() => submit('approve')}>
                    <Check size={16} />
                    {second ? 'Approve & publish' : 'Approve & route'}
                  </button>
                  <button
                    className="btn"
                    onClick={() => {
                      setError('');
                      setEditing(true);
                    }}
                  >
                    <FilePenLine size={15} />
                    Edit proposal
                  </button>
                  <button className="btn danger" onClick={() => submit('reject')}>
                    <X size={15} />
                    Reject
                  </button>
                </>
              )}
            </div>
          </fieldset>
        ))}
    </section>
  );
}
export default function Finding({ data, id, section, openPdf, ...actions }) {
  const row = data.findings.find((item) => String(item.id) === id);
  if (!row)
    return (
      <>
        <Heading label="Review desk" title="Finding not found" />
        <button className="btn" onClick={() => go('dashboard')}>
          Return to dashboard
        </button>
      </>
    );
  const fields = [
    ['Rule', row.rule_id],
    ['Base version', fmtVersion(row.base_version)],
    ['Category', [row.category, row.subcategory].filter(Boolean).join(' / ')],
    ['Mapped categories', row.categories?.join(', ')],
    ['Owner', row.owner],
    ['Reviewer', row.reviewer],
    ['Responsible actor', row.actor],
    ['Regulatory trigger timing', row.deadline || 'Not recorded'],
    ['Owner remediation due', fmtDate(row.due_date)],
    ['Gap', row.gap],
    ['Confidence', row.confidence],
    ['Operation', row.operation],
    ['Action', row.action],
  ];
  const events = data.audit.filter((item) => item.finding_id === row.id);
  const backSection = section || (row.status === 'Published' ? '' : row.status === 'Rejected' ? 'audit' : 'review');
  const backLabel = { '': 'Current policies', tasks: 'Owner tasks', audit: 'Audit trail', review: 'Review' }[backSection];
  return (
    <>
      <button className="text-link back" onClick={() => go(row.regulator, backSection)}>
        <ArrowLeft size={15} />
        {row.regulator} / {backLabel}
      </button>
      <Heading label={`${row.regulator} / ${row.id} / Rev ${row.revision}`} title={row.title} />
      <div className="flex flex-wrap gap-2 mb-5">
        <Tag>{row.status}</Tag>
        <Tag>{row.severity}</Tag>
      </div>
      <div className="detail-layout">
        <div className="stack">
          <section className="panel pad">
            <SectionHead title={row.status === 'Published' ? 'Published decision' : 'Proposed policy change'} note={row.reason} />
            <Diff before={row.before} after={row.proposal} published={row.status === 'Published'} />
          </section>
          <section className="panel pad">
            <SectionHead
              title="Source evidence"
              note="Exact quotations from the clauses supporting this finding."
            />
            {row.citations?.length ? (
              row.citations.map((item, index) => (
                <Citation key={index} {...{ item, openPdf }} busy={actions.busy} />
              ))
            ) : (
              <Empty title="No citations attached" />
            )}
            {row.trace_id && <TraceReference id={row.trace_id} />}
          </section>
          <Decision
            key={`${row.id}-${row.revision}-${row.status}-${actions.role}`}
            {...{ data, row, ...actions }}
          />
          <section className="panel pad">
            <SectionHead title="Finding audit trail" />
            <AuditList rows={events} />
          </section>
        </div>
        <aside className="panel pad detail-aside">
          <div className="eyebrow">Finding record</div>
          <dl>
            {fields
              .filter(([, value]) => value !== '' && value != null)
              .map(([label, value]) => (
                <React.Fragment key={label}>
                  <dt>{label}</dt>
                  <dd>{String(value)}</dd>
                </React.Fragment>
              ))}
          </dl>
        </aside>
      </div>
    </>
  );
}
