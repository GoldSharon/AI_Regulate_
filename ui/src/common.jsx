import React from 'react';
import {
  ArrowRight,
  Banknote,
  BarChart3,
  Landmark,
  ShieldCheck,
  Inbox,
  ExternalLink,
  History,
} from 'lucide-react';
import { fmtDate, go } from './api';

export const regIcons = { RBI: Landmark, SEBI: BarChart3, IRDAI: ShieldCheck };
export function RegIcon({ name, size = 20 }) {
  const Icon = regIcons[name] || Banknote;
  return <Icon size={size} aria-hidden="true" />;
}
export function Tag({ children, type = '' }) {
  return (
    <span
      className={`tag ${String(type || children)
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')}`}
    >
      {children}
    </span>
  );
}
export function Heading({ label, title, description, children }) {
  return (
    <header className="page-heading">
      <div>
        <div className="eyebrow">
          <i />
          {label}
        </div>
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {children}
    </header>
  );
}
export function SectionHead({ title, note, children }) {
  return (
    <div className="section-head">
      <div>
        <h2>{title}</h2>
        {note && <p className="muted">{note}</p>}
      </div>
      {children}
    </div>
  );
}
export function Empty({ title, children, icon: Icon = Inbox }) {
  return (
    <div className="empty">
      <Icon size={27} aria-hidden="true" />
      <strong>{title}</strong>
      {children && <p>{children}</p>}
    </div>
  );
}
export function TextLink({ children, onClick }) {
  return (
    <button className="text-link" onClick={onClick}>
      {children}
      <ArrowRight size={15} />
    </button>
  );
}
export function Citation({ item, openPdf, busy }) {
  return (
    <div className="citation">
      <div className="flex flex-wrap items-center gap-2">
        <span className="mono">{item.source_id}</span>
        <span>
          Clause {item.clause} · p. {item.page}
        </span>
        {openPdf && (
          <button
            className="text-link"
            disabled={busy}
            onClick={() => openPdf(item.source_id, item.page)}
          >
            View PDF <ExternalLink size={13} />
          </button>
        )}
      </div>
      <blockquote>{item.quote}</blockquote>
    </div>
  );
}
export function AuditList({ rows, regulator }) {
  return rows.length ? (
    <ol className="timeline">
      {[...rows]
        .sort((first, second) => String(second.at).localeCompare(String(first.at)))
        .map((entry, index) => (
          <li key={`${entry.at}-${index}`}>
            <History size={16} />
            <div>
              <div className="flex flex-wrap items-baseline gap-2">
                <strong>{entry.event}</strong>
                <span className="meta">{fmtDate(entry.at, true)}</span>
              </div>
              <p>
                {entry.actor}
                {entry.detail
                  ? ` · ${typeof entry.detail === 'string' ? entry.detail : JSON.stringify(entry.detail)}`
                  : ''}
              </p>
              {regulator && entry.finding_id && (
                <TextLink onClick={() => go('finding', entry.finding_id, regulator, 'audit')}>
                  {entry.finding_id}
                </TextLink>
              )}
            </div>
          </li>
        ))}
    </ol>
  ) : (
    <Empty title="No audit events yet">Recorded decisions will appear here.</Empty>
  );
}
