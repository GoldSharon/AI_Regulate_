import React, { useState } from 'react';
import {
  Activity,
  ArrowUpRight,
  CheckCheck,
  CircleSlash,
  ClipboardList,
  Clock3,
  FilePlus2,
  Search,
  SlidersHorizontal,
  ChevronRight,
} from 'lucide-react';
import { regulatory, states, go } from './api';
import { Empty, Heading, SectionHead, Tag, TextLink, RegIcon } from './common';

const metrics = [
  [states[0], ClipboardList],
  [states[1], Clock3],
  [states[2], CheckCheck],
  [states[3], CircleSlash],
];
function SignalArt() {
  return (
    <svg
      viewBox="0 0 390 150"
      preserveAspectRatio="xMaxYMid slice"
      aria-hidden="true"
      className="signal-art"
    >
      <defs>
        <pattern id="dot-field" width="12" height="12" patternUnits="userSpaceOnUse">
          <circle cx="2" cy="2" r=".9" fill="#96b5ba" opacity=".5" />
        </pattern>
      </defs>
      <rect width="390" height="150" fill="url(#dot-field)" />
      {Array.from({ length: 15 }, (_, index) => (
        <path
          key={index}
          transform={`translate(${index * 9} ${-index * 2})`}
          d="M-20 160 88 161 Q100 161 109 152 L184 77 Q194 67 205 67 H233 Q243 67 253 57 L350 -40"
          fill="none"
          stroke={index % 5 === 0 ? '#efb479' : '#81a9ad'}
          opacity={index % 5 === 0 ? '.7' : '.42'}
          strokeWidth="1"
        />
      ))}
    </svg>
  );
}
function FindingRows({ rows }) {
  return rows.length ? (
    <div className="finding-grid" aria-label="Findings">
      <div className="finding-cols" aria-hidden="true">
        <span>Finding / source</span>
        <span>Severity</span>
        <span>Review stage</span>
        <span />
      </div>
      {rows.map((row) => (
        <button className="finding-row" key={row.id} onClick={() => go('finding', row.id, row.regulator)}>
          <span className="row-title">
            <span className={`reg-mini ${row.regulator}`}>
              <RegIcon name={row.regulator} size={18} />
            </span>
            <span>
              <strong>{row.title}</strong>
              <small>
                {row.regulator} <i>·</i> {row.id}
              </small>
            </span>
          </span>
          <span>
            <Tag>{row.severity || 'Unrated'}</Tag>
          </span>
          <span>
            <Tag>{row.status}</Tag>
          </span>
          <ChevronRight className="row-arrow" size={16} />
        </button>
      ))}
    </div>
  ) : (
    <Empty title="No findings to show">New findings appear here after source analysis.</Empty>
  );
}

export function Dashboard({ data, initial }) {
  const pending = data.findings.filter((row) => states.slice(0, 2).includes(row.status));
  const stageSelected = states.includes(initial);
  if (stageSelected || initial === 'review') {
    return (
      <>
        <Heading label="Review pipeline" title={stageSelected ? 'Pipeline details' : 'Open reviews'} description="Select a finding to open it in its regulator workspace.">
          <TextLink onClick={() => go('dashboard')}>Back to dashboard</TextLink>
        </Heading>
        <FindingQueue findings={stageSelected ? data.findings : pending} stages={stageSelected ? states : states.slice(0, 2)} initial={initial} />
      </>
    );
  }
  return (
    <>
      <Heading
        label="Workspace overview"
        title="Compliance dashboard"
        description="Track regulatory changes from source intake to published policy."
      >
        <button className="btn primary" onClick={() => go('sources')}>
          <FilePlus2 size={17} />
          Add a source
        </button>
      </Heading>
      <section className="pipeline" aria-label="Review pipeline">
        <div className="pipeline-top">
          <SignalArt />
          <div className="pipeline-caption">
            <Activity size={14} /> WORKFLOW MONITOR
          </div>
          <h2>Review pipeline</h2>
          <p>Where findings stand across your workspace.</p>
        </div>
        <div className="pipeline-stats">
          {metrics.map(([state, Icon]) => (
            <button key={state} onClick={() => go('dashboard', state)}>
              <div>
                <Icon size={15} />
                {state}
              </div>
              <strong>{data.findings.filter((row) => row.status === state).length}</strong>
              <ArrowUpRight className="metric-arrow" size={14} />
            </button>
          ))}
        </div>
      </section>
      <section className="section">
        <SectionHead title="Regulator workspaces">
          <TextLink onClick={() => go('sources')}>Source setup</TextLink>
        </SectionHead>
        <div className="reg-grid">
          {Object.entries(regulatory).map(([id, dep]) => {
            const policies = data.rules.filter((row) => row.regulator === id);
            const awaiting = pending.filter((row) => row.regulator === id);
            return (
              <button className={`reg-card ${id}`} key={id} onClick={() => go(id)}>
                <div className="reg-cover">
                  <span className="dep-symbol">
                    <RegIcon name={id} size={23} />
                  </span>
                  <span className="sector">{dep.field}</span>
                  <span className="reg-watermark">
                    <RegIcon name={id} size={112} />
                  </span>
                </div>
                <div className="reg-body">
                  <div className="reg-title">
                    <h3>{id}</h3>
                    <ArrowUpRight size={16} />
                  </div>
                  <p>{dep.name}</p>
                  <div className="reg-foot">
                    <span>
                      <b>{policies.length}</b> {policies.length === 1 ? 'policy' : 'policies'}
                    </span>
                    <span>
                      <b>{awaiting.length}</b> to review
                    </span>
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      </section>
      <section className="section" aria-label="Review queue">
        <SectionHead title="Review queue" note="Across RBI, SEBI, and IRDAI. Open a finding to see its regulator workspace." />
        <FindingQueue findings={pending} stages={states.slice(0, 2)} />
      </section>
      <footer className="workspace-foot">
        <span><i />Workspace connected</span>
        <span>{[data.backend, data.analysis_mode, data.trace_enabled ? 'Tracing on' : 'Tracing off'].filter(Boolean).join(' · ')}</span>
      </footer>
    </>
  );
}

export function FindingQueue({ findings, regulator, stages = states, initial = '' }) {
  const [status, setStatus] = useState(states.includes(initial) ? initial : ''),
    [search, setSearch] = useState(''),
    [agency, setAgency] = useState('');
  const rows = findings.filter(
    (row) =>
      (!regulator || row.regulator === regulator) &&
      (!agency || row.regulator === agency) &&
      (!status || row.status === status) &&
      [row.title, row.id, row.owner, row.category, row.rule_id].some((value) =>
        String(value ?? '')
          .toLowerCase()
          .includes(search.toLowerCase().trim()),
      ),
  );
  return (
      <section className="panel overflow-hidden">
        <div className="filter-bar">
          <label className="search">
            <Search size={16} />
            <input
              aria-label="Search findings"
              placeholder="Search findings…"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>
          <label className="filter">
            <SlidersHorizontal size={14} />
            <select
              aria-label="Review stage"
              value={status}
              onChange={(event) => setStatus(event.target.value)}
            >
              <option value="">All stages</option>
              {stages.map((state) => (
                <option key={state}>{state}</option>
              ))}
            </select>
          </label>
          {!regulator && (
            <select
              aria-label="Filter by regulator"
              value={agency}
              onChange={(event) => setAgency(event.target.value)}
            >
              <option value="">All regulators</option>
              {Object.keys(regulatory).map((id) => (
                <option key={id}>{id}</option>
              ))}
            </select>
          )}
        </div>
        {rows.length ? <FindingRows rows={rows} /> : <Empty title={search || agency || status ? 'No findings match these filters' : 'No findings to show'} />}
        <div className="list-foot">
          {rows.length} {rows.length === 1 ? 'finding' : 'findings'} shown
        </div>
      </section>
  );
}
