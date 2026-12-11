import React, { useEffect, useState } from 'react';
import { ArrowLeft, BookOpen, Check, ChevronDown, ChevronRight, ExternalLink, FileText, Library, Search, X } from 'lucide-react';
import { api, enc, fmtVersion, regulatory } from './api';
import { RegIcon } from './common';
import './reader.css';

function ReaderSources({ citations }) {
  if (!citations?.length) return null;
  return <details className="reader-sources">
    <summary><FileText size={16} /> Source {citations.length === 1 ? 'clause' : 'clauses'} ({citations.length}) <ChevronDown size={15} /></summary>
    {citations.map((citation, index) => <div key={index} className="reader-source">
      <a href={`/api/sources/${enc(citation.source_id)}/pdf#page=${enc(citation.page)}`} target="_blank" rel="noreferrer">
        {citation.source_id} · Clause {citation.clause} · p. {citation.page} <ExternalLink size={13} />
      </a>
      <blockquote>{citation.quote}</blockquote>
    </div>)}
  </details>;
}

export function PolicyReader({ rules, version, regulator }) {
  const [search, setSearch] = useState('');
  const [selectedId, setSelectedId] = useState('');
  const query = search.trim().toLowerCase();
  const matches = rules.filter((rule) => [rule.title, rule.id, rule.text, rule.category, rule.subcategory, rule.owner]
    .some((value) => String(value ?? '').toLowerCase().includes(query)));
  const groups = new Map();
  for (const rule of matches) {
    const category = rule.category || 'General';
    if (!groups.has(category)) groups.set(category, []);
    groups.get(category).push(rule);
  }
  const selected = matches.find((rule) => rule.id === selectedId) || matches[0];
  return <section className="policy-book" aria-label={`${regulator} published policy reader`}>
    <aside className="book-index" aria-label="Policy index">
      <header className="index-header"><Library size={19} /><h2>Contents</h2></header>
      <div className="book-search"><Search size={16} aria-hidden="true" />
        <input type="search" aria-label={`Search ${regulator} policies`} placeholder="Search policies" value={search} onChange={(event) => setSearch(event.target.value)} />
        {search && <button type="button" aria-label="Clear policy search" onClick={() => setSearch('')}><X size={15} /></button>}
      </div>
      <p className="index-count" role="status">{query ? `${matches.length} of ${rules.length}` : rules.length} {rules.length === 1 ? 'policy' : 'policies'}</p>
      <nav className="index-groups" aria-label="Choose a published policy">{Array.from(groups, ([category, entries]) => <div key={category}>
        <h3>{category}</h3>
        {entries.map((rule) => <button key={rule.id} type="button" aria-current={selected?.id === rule.id ? 'true' : undefined}
          aria-controls="policy-page" onClick={() => setSelectedId(rule.id)}>{rule.title}<ChevronRight size={15} aria-hidden="true" /></button>)}
      </div>)}</nav>
      {selected && <label className="mobile-index">Choose a policy
        <select value={selected.id} onChange={(event) => setSelectedId(event.target.value)}>
          {Array.from(groups, ([category, entries]) => <optgroup key={category} label={category}>{entries.map((rule) => <option key={rule.id} value={rule.id}>{rule.title}</option>)}</optgroup>)}
        </select>
      </label>}
    </aside>
    {selected ? <article className="book-page" id="policy-page" aria-labelledby="policy-title" key={selected.id}>
      <div className="book-imprint"><span><BookOpen size={16} aria-hidden="true" /> {regulator} handbook</span><span className="book-status"><Check size={13} aria-hidden="true" /> Published</span></div>
      <p className="book-topic">{[selected.category, selected.subcategory].filter(Boolean).join(' / ')}</p>
      <h2 id="policy-title">{selected.title}</h2>
      <div className="book-wording"><h3>Approved wording</h3><p>{selected.text}</p></div>
      <dl className="book-metadata">
        <div><dt>Responsible team</dt><dd>{selected.owner || 'Not recorded'}</dd></div>
        <div><dt>Policy ID</dt><dd>{selected.id}</dd></div>
        <div><dt>Policy version</dt><dd>{fmtVersion(selected.version)}</dd></div>
      </dl>
      <ReaderSources citations={selected.citations} />
      <footer className="book-colophon">Current handbook · {fmtVersion(version)} · Fictional demo policy</footer>
    </article> : <div className="book-empty" id="policy-page"><BookOpen size={28} aria-hidden="true" />
      <h2>{query ? 'No matching policies' : 'No published policies yet'}</h2>
      <p>{query ? 'Try a policy title, topic, team or word from the policy.' : `Published ${regulator} rules will appear here.`}</p>
      {query && <button className="btn" onClick={() => setSearch('')}>Clear search</button>}
    </div>}
  </section>;
}

export function EmployeeHandbook({ regulator }) {
  const [edition, setEdition] = useState(null);
  const [failed, setFailed] = useState(false);
  const [attempt, retry] = useState(0);
  useEffect(() => {
    let active = true;
    setFailed(false);
    api(`handbook/current?regulator=${enc(regulator)}`).then((result) => {
      if (!Array.isArray(result?.rules) || result.handbook_version == null) throw new Error('Invalid edition');
      if (active) setEdition(result);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [regulator, attempt]);
  return <div className="employee-library">
    <a className="skip" href="#reader-main" onClick={(event) => { event.preventDefault(); document.getElementById('reader-main')?.focus(); }}>Skip to handbook</a>
    <header className="library-mast"><div><img src="/clausework.svg" alt="" width="29" height="29" /><strong>Clausework <span>Lab</span></strong></div>
      <a href={`#${regulator}`}><ArrowLeft size={15} /> Workspace</a></header>
    <main className="library-main" id="reader-main" tabIndex={-1}>
      <p className="eyebrow"><i /> Employee library</p><h1>Policy handbook</h1>
      <p className="library-intro">Browse the current, approved policies for your team.</p>
      <nav className="library-regs" aria-label="Choose a regulator">{Object.keys(regulatory).map((name) => <a key={name} href={`#handbook/${name}`} aria-current={name === regulator ? 'page' : undefined}>
        <RegIcon name={name} size={16} />{name}</a>)}</nav>
      {edition ? <PolicyReader regulator={regulator} rules={edition.rules} version={edition.handbook_version} />
        : failed ? <div className="book-empty panel" role="alert"><h2>Handbook unavailable</h2><p>We couldn’t load the published policies.</p><button className="btn" onClick={() => retry(attempt + 1)}>Try again</button></div>
        : <p role="status" className="panel pad">Loading published policies…</p>}
    </main>
  </div>;
}
