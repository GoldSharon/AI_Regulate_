import React, { useState } from 'react';
import {
  Check,
  Download,
  UserRound,
} from 'lucide-react';
import { api, enc, finished, fmtDate, fmtVersion, go, overdue, regulatory } from './api';
import { AuditList, Empty, SectionHead, Tag, TextLink } from './common';
import { PolicyReader } from './PolicyReader';

function download(blob, filename) {
  const url = URL.createObjectURL(blob),
    anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function DecisionLinks({ rows, regulator, approvals, showRule = false }) {
  return (
    <ul>
      {rows.map((row) => {
        const approval = approvals.get(row.id);
        return (
          <li key={row.id} className="flex flex-wrap items-baseline gap-x-2">
            <TextLink onClick={() => go('finding', row.id, regulator)}>{row.title}</TextLink>
            <span className="muted meta">
              {[
                showRule && row.rule_id,
                row.operation,
                approval?.actor,
                approval && fmtDate(approval.at),
              ].filter(Boolean).join(' · ')}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

export function Handbook({ data, regulator, busy, run }) {
  const [version, setVersion] = useState('');
  if (!Object.hasOwn(regulatory, regulator)) return null;

  const exportVersion = version || String(data.handbook_version);
  const current = data.rules.filter((rule) => rule.regulator === regulator);
  const currentIds = new Set(current.map((rule) => rule.id));
  const approvals = new Map(
    data.audit
      .filter((entry) => entry.event === 'Final approval recorded')
      .map((entry) => [entry.finding_id, entry]),
  );
  const published = data.findings
    .filter((row) => row.regulator === regulator && row.status === 'Published')
    .sort((first, second) =>
      (approvals.get(second.id)?.at ?? '').localeCompare(approvals.get(first.id)?.at ?? ''),
    );
  const retired = published.filter((row) => !currentIds.has(row.rule_id));

  return (
    <>
      <PolicyReader rules={current} version={data.handbook_version} regulator={regulator} />
      <details className="book-records">
        <summary>Workspace records &amp; exports</summary>
        <div className="panel pad">
          <SectionHead title="Export a handbook snapshot" note="Downloading an older version does not change the current policies.">
            <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
              event.preventDefault();
              run(async () => download(
                await api(`handbook/${enc(exportVersion)}.csv?regulator=${enc(regulator)}`, undefined, 'csv'),
                `handbook-${regulator}-v${exportVersion}.csv`,
              ));
            }}>
              <label className="field">Export version
                <select value={exportVersion} onChange={(event) => setVersion(event.target.value)}>
                  {Array.from({ length: data.handbook_version }, (_, index) => {
                    const item = data.handbook_version - index;
                    return <option key={item} value={item}>{fmtVersion(item)}</option>;
                  })}
                </select>
              </label>
              <button className="btn" disabled={busy}><Download size={15} /> Download CSV</button>
            </form>
          </SectionHead>
          {current.map((rule) => {
            const decisions = published.filter((row) => row.rule_id === rule.id);
            const controls = data.controls.filter((item) => item.rule_id === rule.id);
            if (!controls.length && !decisions.length) return null;
            return (
              <details className="details" key={rule.id}>
                <summary>{rule.title} · {rule.id}</summary>
                {decisions.length > 0 && (
                  <div>
                    <h4>Published decisions</h4>
                    <DecisionLinks rows={decisions} {...{ regulator, approvals }} />
                  </div>
                )}
                {controls.length > 0 && <h4>Control evidence</h4>}
                {controls.map((item) => (
                  <div key={item.id} className="compact-row">
                    <div>
                      <strong>{item.system}</strong>
                      <p>{item.evidence}</p>
                      <small>{item.owner} · {item.id}</small>
                    </div>
                  </div>
                ))}
              </details>
            );
          })}
          {retired.length > 0 && (
            <section className="panel pad">
              <h3>Retired rule history</h3>
              <DecisionLinks rows={retired} {...{ regulator, approvals }} showRule />
            </section>
          )}
        </div>
      </details>
    </>
  );
}

export function Tasks({ data, tasks, regulator, role, setRole, mutate, busy }) {
  const [filter, setFilter] = useState('All tasks');
  const rows = tasks.filter(
    (task) =>
      filter === 'All tasks' ||
      (filter === 'Assigned to me' ? task.owner === role : !finished(task)),
  );
  return (
    <>
      <section className="panel pad">
        <SectionHead title="Owner tasks" note={`Follow up on approved ${regulator} findings and record completion as the assigned owner.`}>
          <select
            aria-label="Task filter"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          >
            {['All tasks', 'Assigned to me', 'Open tasks'].map((item) => (
              <option key={item}>{item}</option>
            ))}
          </select>
        </SectionHead>
        {rows.map((task) => (
          <div key={task.id} className="task-row">
            <div>
              <span className="kicker">{task.id}</span>
              <h3>{task.title}</h3>
              <p className="muted flex flex-wrap items-center gap-2">
                <UserRound size={14} />
                {task.owner}
              </p>
              <p className="meta mt-2">
                Remediation due: {fmtDate(task.due_date)}{' '}
                {overdue(task) && <Tag type="rejected">Overdue</Tag>}
              </p>
              <p className="meta">
                Regulatory trigger:{' '}
                {data.findings.find((item) => item.id === task.finding_id)?.deadline ||
                  task.deadline ||
                  'Not recorded'}
              </p>
              <TextLink onClick={() => go('finding', task.finding_id, regulator, 'tasks')}>Open finding</TextLink>
            </div>
            <div className="task-actions">
              <Tag>{task.status}</Tag>
              {!finished(task) &&
                (role === task.owner ? (
                  <button
                    className="btn primary"
                    disabled={busy}
                    onClick={() =>
                      mutate(
                        () => api(`tasks/${enc(task.id)}/complete`, { role }),
                        'Task marked complete.',
                      )
                    }
                  >
                    <Check size={15} />
                    Complete task
                  </button>
                ) : (
                  <button className="btn" disabled={busy} onClick={() => setRole(task.owner)}>
                    Switch to {task.owner}
                  </button>
                ))}
            </div>
          </div>
        ))}
        {!rows.length && (
          <Empty title="No tasks in this view">
            Owner assignments appear here when published changes require follow-up.
          </Empty>
        )}
      </section>
    </>
  );
}
export function Audit({ audit, regulator }) {
  const [search, setSearch] = useState('');
  const query = search.trim().toLowerCase();
  const rows = audit.filter((item) => [item.event, item.actor, item.finding_id, item.detail].some((value) =>
    String(value ?? '').toLowerCase().includes(query)));
  return (
      <section className="panel pad">
        <SectionHead title="Audit trail" note={`Who did what and when across ${regulator} sources, reviews, and owner tasks.`}>
          <input
            aria-label="Filter audit events"
            placeholder="Filter by event or actor…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </SectionHead>
        {query && !rows.length ? <Empty title="No matching audit events">Try another event, finding ID, or actor.</Empty>
          : <AuditList rows={rows} regulator={regulator} />}
      </section>
  );
}

export { Scan } from './Discovery';
