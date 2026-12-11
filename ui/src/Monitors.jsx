import React, { useEffect, useState } from 'react';
import { ExternalLink, Link2, Radio, RefreshCw } from 'lucide-react';
import { api, enc, regulatory } from './api';
import { Empty, RegIcon, SectionHead, Tag } from './common';

const schedules = { '15m': 'Every 15 minutes', hourly: 'Hourly', daily: 'Daily' };
const scanTime = new Intl.DateTimeFormat('en-GB', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC',
});

function utc(value, fallback) {
  if (!value) return fallback;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'Unknown' : `${scanTime.format(date)} UTC`;
}

function httpsUrl(value) {
  try {
    const address = new URL(value);
    if (address.protocol === 'https:' && !address.username && !address.password && !address.port)
      return address;
  } catch {}
  return null;
}

function SiteLink({ url, children }) {
  const address = httpsUrl(url);
  return address ? (
    <a className="text-link monitor-link" href={address.href} target="_blank" rel="noopener noreferrer">
      <span>{children}</span><ExternalLink size={13} aria-hidden="true" />
    </a>
  ) : <span>{children}</span>;
}

function useMonitorList() {
  const [monitors, setMonitors] = useState(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [refreshing, setRefreshing] = useState(true);
  useEffect(() => {
    let active = true;
    let timer;
    async function readStatus() {
      try {
        const result = await api('monitors');
        if (!Array.isArray(result?.monitors)) throw new Error('The monitor list was incomplete.');
        if (active) {
          setMonitors(result.monitors);
          setError('');
        }
      } catch (problem) {
        if (active) setError(problem.message);
      } finally {
        if (active) {
          setRefreshing(false);
          timer = window.setTimeout(readStatus, 5000);
        }
      }
    }
    readStatus();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [revision]);
  function refresh() {
    setRefreshing(true);
    setRevision((value) => value + 1);
  }
  return { monitors, error, refreshing, refresh };
}

function MonitorFeedback({ error, monitors, refreshing, refresh }) {
  if (error) return (
    <div className="error" role="alert">
      Could not refresh monitor status. {error} {monitors && 'Showing the last known status.'}{' '}
      <button className="text-link" disabled={refreshing} onClick={refresh}>Retry</button>
    </div>
  );
  return monitors ? null : <p className="muted" role="status">Loading tracked sites…</p>;
}

function scheduleLabel({ cadence, daily_time }) {
  return cadence === 'daily' ? `Daily at ${daily_time} UTC` : schedules[cadence];
}

function ScheduleFields({ initialCadence = 'daily', initialTime = '09:00' }) {
  const [cadence, setCadence] = useState(initialCadence);
  return (
    <>
      <label className="field">
        Scan cadence
        <select name="cadence" value={cadence} onChange={(event) => setCadence(event.target.value)}>
          {Object.entries(schedules).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <div hidden={cadence !== 'daily'}>
        <label className="field">
          Daily time (UTC)
          <input
            name="daily_time"
            type={cadence === 'daily' ? 'time' : 'hidden'}
            step="60"
            required={cadence === 'daily'}
            defaultValue={initialTime}
          />
        </label>
      </div>
    </>
  );
}

function scheduleFrom(form) {
  return { cadence: form.get('cadence'), daily_time: (form.get('daily_time') || '09:00').slice(0, 5) };
}

function Registration({ regulator, regulatorField, change, busy, onAdded }) {
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const domain = regulatory[regulator].domain;
  async function submit(event) {
    event.preventDefault();
    setError('');
    const form = new FormData(event.currentTarget);
    const title = form.get('title').trim();
    if (!title) return setError('Enter a title for this monitor.');
    const address = httpsUrl(url.trim());
    if (!address || !(address.hostname === domain || address.hostname.endsWith(`.${domain}`)))
      return setError(`Use an official HTTPS listing or feed on ${domain} or one of its subdomains.`);
    const ok = await change('monitors', { regulator, title, url: address.href, ...scheduleFrom(form) }, 'Website added to tracked sites.');
    if (ok) onAdded();
  }
  return (
    <>
      <SectionHead title="Monitor a website" note="New publications are flagged for human inspection. They are not automatically sent to Azure or published." />
      <form onSubmit={submit}>
        <fieldset className="form-grid" disabled={busy}>
          {regulatorField}
          <label className="field">
            Monitor title
            <input name="title" required maxLength={160} placeholder="e.g. Regulatory notifications" />
          </label>
          <label className="field full">
            Official listing URL
            <input type="url" required maxLength={2500} value={url} onChange={(event) => setUrl(event.target.value)} placeholder={`https://${domain}/…`} />
            <small>Use the regulator’s publication listing or feed, not an individual document.</small>
          </label>
          {regulator === 'RBI' && (
            <div className="full">
              <button className="text-link" type="button" onClick={() => { setUrl('https://www.rbi.org.in/notifications_rss.xml'); setError(''); }}>
                <Link2 size={14} /> Use RBI notifications feed
              </button>
            </div>
          )}
          <ScheduleFields />
          {error && <p className="error full" role="alert">{error}</p>}
          <div className="full">
            <button className="btn primary" type="submit"><Radio size={15} /> Add monitor</button>
          </div>
        </fieldset>
      </form>
    </>
  );
}

function TrackedSite({ monitor, change, busy }) {
  const [editing, setEditing] = useState(false);
  const { id, title, url, regulator, enabled, cadence, daily_time, running, recent } = monitor;
  const path = `monitors/${enc(id)}`;
  async function save(event) {
    event.preventDefault();
    const settings = scheduleFrom(new FormData(event.currentTarget));
    if (await change(`${path}/settings`, { ...settings, enabled }, 'Monitor schedule updated.')) setEditing(false);
  }
  return (
    <article className="tracked-site stack" aria-label={title}>
      <div className="source-head">
        <span className={`reg-mini ${regulator}`}><RegIcon name={regulator} /></span>
        <div className="grow">
          <div className="kicker">{regulator}</div>
          <h3>{title}</h3>
          <SiteLink url={url}>{url}</SiteLink>
        </div>
        <div className="flex flex-wrap gap-2">
          <Tag type={enabled ? 'published' : 'paused'}>{enabled ? 'Active' : 'Paused'}</Tag>
          {running && <Tag type="in-progress">Scanning</Tag>}
        </div>
      </div>
      <dl className="monitor-schedule">
        <div><dt>Schedule</dt><dd>{scheduleLabel(monitor)}</dd></div>
        <div><dt>Last scan</dt><dd>{utc(monitor.last_scan, 'Not scanned yet')}</dd></div>
        <div><dt>Next scan</dt><dd>{utc(monitor.next_scan, 'Not scheduled')}</dd></div>
        <div><dt>New publications</dt><dd>{monitor.new_count}</dd></div>
      </dl>
      <p className="muted"><strong>Last message:</strong> {monitor.message || 'No scan message yet.'}</p>
      <div className="flex flex-wrap gap-2">
        <button className="btn" disabled={busy || running || !enabled} onClick={() => change(`${path}/scan`, {}, 'Scan queued. Status updates here automatically.')}>
          <RefreshCw size={14} /> Scan now
        </button>
        <button className="btn" disabled={busy} onClick={() => change(`${path}/settings`, { cadence, daily_time, enabled: !enabled }, enabled ? 'Monitor paused.' : 'Monitor resumed.')}>
          {enabled ? 'Pause' : 'Resume'}
        </button>
        <button className="btn" disabled={busy} aria-expanded={editing} onClick={() => setEditing(!editing)}>Change cadence</button>
      </div>
      {editing && (
        <form onSubmit={save} aria-label={`Schedule for ${title}`}>
          <fieldset className="form-grid" disabled={busy}>
            <ScheduleFields initialCadence={cadence} initialTime={daily_time} />
            <div className="full flex flex-wrap gap-2">
              <button className="btn primary" type="submit">Save schedule</button>
              <button className="btn" type="button" onClick={() => setEditing(false)}>Cancel</button>
            </div>
          </fieldset>
        </form>
      )}
      <div>
        <h4>Recently discovered publications</h4>
        {recent.length ? (
          <ul>
            {recent.map((item) => (
              <li key={item.url} className="compact-row">
                <SiteLink url={item.url}>{item.title || item.url}</SiteLink>
                <small>{utc(item.at, 'Discovery time unavailable')}</small>
              </li>
            ))}
          </ul>
        ) : <p className="muted">No new publications flagged for inspection yet.</p>}
      </div>
    </article>
  );
}

export default function Monitors({ regulator, regulatorField, run, busy }) {
  const { monitors, error, refreshing, refresh } = useMonitorList();
  const [formKey, setFormKey] = useState(0);
  async function change(path, body, notice) {
    const ok = await run(() => api(path, body), notice);
    refresh();
    return ok;
  }
  return (
    <>
      <Registration key={formKey} {...{ regulator, regulatorField, change, busy }} onAdded={() => setFormKey((value) => value + 1)} />
      <section className="section">
        <SectionHead title="Tracked sites" note="The server runs scheduled scans. Status updates while this view is open." />
        <MonitorFeedback {...{ error, monitors, refreshing, refresh }} />
        {monitors?.length === 0 && !error && <Empty title="No tracked sites yet" icon={Radio}>Add an official listing to start monitoring it.</Empty>}
        {monitors?.map((monitor) => <TrackedSite key={monitor.id} {...{ monitor, change }} busy={busy || refreshing || Boolean(error)} />)}
      </section>
    </>
  );
}
