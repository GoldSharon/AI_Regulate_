import React from 'react';
import { ArrowRight, BookOpen, ClipboardList, Database, ExternalLink, History, Inbox, ListChecks } from 'lucide-react';
import { go, regulatory, states } from './api';
import { Empty, Heading, SectionHead, Tag, TextLink } from './common';
import { FindingQueue } from './Overview';
import { Audit, Handbook, Tasks } from './Tools';
import AllowedDataUses from './AllowedDataUses';

const openStages = states.slice(0, 2);
const sections = [
  ['policies', 'Current policies', BookOpen],
  ['data-uses', 'Allowed data uses', Database],
  ['sources', 'Inbox sources', Inbox],
  ['review', 'Review', ClipboardList],
  ['tasks', 'Owner tasks', ListChecks],
  ['audit', 'Audit trail', History],
];

function SourceInbox({ regulator, sources, openPdf, ingest, busy }) {
  return (
    <section className="panel pad">
      <SectionHead title="Inbox sources" note="Open an original circular or ingest it to draft findings for review.">
        <TextLink onClick={() => go('sources', regulator)}>Add a source</TextLink>
      </SectionHead>
      {sources.length ? sources.map((source) => (
        <div className="compact-row" key={source.id}>
          <div>
            <strong>{source.title}</strong>
            <small>{source.ingested ? 'Ingested' : 'Ready for ingestion'} · {source.filename || source.id}</small>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button className="btn" disabled={busy} onClick={() => openPdf(source.id)}>View PDF <ExternalLink size={14} /></button>
            {source.ingested ? <Tag type="published">Ingested</Tag> : (
              <button className="btn" disabled={busy} onClick={() => ingest(source)}>Ingest source <ArrowRight size={14} /></button>
            )}
          </div>
        </div>
      )) : <Empty title={`No ${regulator} sources yet`}>Add a circular to start a review.</Empty>}
    </section>
  );
}

export default function RegulatorWorkspace({ data, regulator, detail, busy, run, openPdf, ingest, role, setRole, mutate }) {
  const active = sections.some(([id]) => id === detail) ? detail : 'policies';
  const sources = data.sources.filter((source) => source.regulator === regulator);
  const review = data.findings.filter((finding) => finding.regulator === regulator && openStages.includes(finding.status));
  const tasks = data.tasks.filter((task) => task.regulator === regulator);
  const audit = data.audit.filter((event) => event.regulator === regulator);
  const counts = { policies: data.rules.filter((rule) => rule.regulator === regulator).length, sources: sources.length, review: review.length, tasks: tasks.length, audit: audit.length };
  return (
    <>
      <Heading label="Regulator workspace" title={`${regulator} ${active === 'policies' ? 'policy handbook' : active === 'data-uses' ? 'allowed data uses' : 'workspace'}`} description={regulatory[regulator].name}>
        {active === 'policies' && <a className="btn" href={`#handbook/${regulator}`}><BookOpen size={16} /> Employee reading view</a>}
      </Heading>
      <nav className="reg-workspace-nav adu-workspace-nav" aria-label={`${regulator} workspace sections`}>
        {sections.map(([id, label, Icon]) => (
          <a key={id} href={id === 'policies' ? `#${regulator}` : `#${regulator}/${id}`} aria-current={active === id ? 'page' : undefined}>
            <Icon size={17} aria-hidden="true" /> {label} {counts[id] != null && <span>{counts[id]}</span>}
          </a>
        ))}
      </nav>
      {active === 'policies' ? <Handbook {...{ data, regulator, busy, run, openPdf }} />
        : active === 'data-uses' ? <AllowedDataUses key={regulator} workspace={data} {...{ regulator, role, busy, mutate }} />
        : active === 'sources' ? <SourceInbox {...{ regulator, sources, busy, openPdf, ingest }} />
        : active === 'tasks' ? <Tasks {...{ data, tasks, regulator, role, setRole, busy, mutate }} />
        : active === 'audit' ? <Audit {...{ audit, regulator }} />
        : <section>
          <SectionHead title="Findings awaiting review" note="Both compliance and owner sign-off are required before a policy change is published." />
          {review.length ? <FindingQueue findings={review} regulator={regulator} stages={openStages} /> : (
            <div className="panel"><Empty title={`No ${regulator} findings awaiting review`}>New findings appear here after a circular is analyzed.</Empty></div>
          )}
        </section>}
    </>
  );
}
