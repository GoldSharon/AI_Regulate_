import React, { useEffect, useRef, useState } from 'react';
import { ScanLine } from 'lucide-react';

export const regulators = ['RBI', 'SEBI', 'IRDAI'];

function isLocalHost(host) {
  const name = host.trim().toLowerCase();
  if (name === 'localhost') return true;
  if (/^127(?:\.(?:0|[1-9]\d{0,2})){3}$/.test(name)) return name.split('.').every(part => Number(part) <= 255);
  if (!name.includes(':') || !/^[a-f\d:.]+$/.test(name)) return false;
  try {
    const literal = new URL(`http://[${name}]`).hostname;
    return literal === '[::1]' || /^\[::ffff:7f[\da-f]{2}:[\da-f]{1,4}\]$/.test(literal);
  } catch { return false; }
}

export function ModelConsent({ custom = false, available = true, ...props }) {
  const disclosure = custom ? 'connection-ai-disclosure' : 'demo-ai-disclosure';
  return <div>
    <label className="inline-flex items-center gap-2">
      <input type="checkbox" name="ai" aria-describedby={disclosure} disabled={!available} {...props} />
      AI sensitivity review
    </label>
    <p className="muted" id={disclosure}>{available
      ? 'If selected, table names, column names and SQL types are sent to the configured model. No row values or credentials are sent to the model. Leave off for local checks only.'
      : 'The model is off. Only local sensitivity patterns and register checks will run.'}</p>
  </div>;
}

export function DiscoveryConnection({ busy, pending, error, modelAvailable, onScan, onCancel }) {
  const [host, setHost] = useState('');
  const [tls, setTls] = useState('verify-full');
  const hostInput = useRef(null), passwordInput = useRef(null);
  const local = isLocalHost(host);

  useEffect(() => { hostInput.current?.focus(); }, []);
  useEffect(() => { if (error) passwordInput.current?.focus(); }, [error]);

  function submit(event) {
    event.preventDefault();
    if (pending || busy) return;
    const fields = event.currentTarget.elements;
    const hostname = fields.host.value.trim();
    const request = {
      host: hostname, port: Number(fields.port.value), database: fields.database.value.trim(),
      username: fields.username.value.trim(), password: fields.password.value,
      schema_name: fields.schema_name.value.trim(), sslmode: isLocalHost(hostname) ? fields.sslmode.value : 'verify-full',
      regulator: fields.regulator.value, ai: modelAvailable && fields.ai.checked,
    };
    fields.password.value = '';
    fields.ai.checked = false;
    onScan(request);
  }

  return <form method="post" autoComplete="off" onSubmit={submit} className="stack">
    <p>Use a read-only PostgreSQL account. Connection details go to the scanner for this attempt only; this UI does not save them.</p>
    <fieldset disabled={busy || pending} className="stack min-w-0">
      <legend className="sr-only">PostgreSQL connection settings</legend>
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="field">Host<input ref={hostInput} name="host" placeholder="db.example.org" required pattern={'.*\\S.*'} spellCheck={false} value={host} onChange={event => {
          setHost(event.target.value);
          if (!isLocalHost(event.target.value)) setTls('verify-full');
        }} /></label>
        <label className="field">Port<input name="port" type="number" min="1" max="65535" step="1" defaultValue="5432" required /></label>
        <label className="field">Database<input name="database" required pattern={'.*\\S.*'} spellCheck={false} /></label>
        <label className="field">Schema name<input name="schema_name" defaultValue="public" required pattern={'.*\\S.*'} spellCheck={false} /></label>
        <label className="field">Username<input name="username" required pattern={'.*\\S.*'} autoComplete="off" spellCheck={false} /></label>
        <label className="field">Password<input ref={passwordInput} name="password" type="password" required autoComplete="off" /></label>
        <label className="field">Regulator workspace<select name="regulator" defaultValue="RBI">{regulators.map(name => <option key={name}>{name}</option>)}</select></label>
        <label className="field">TLS mode<select name="sslmode" aria-describedby="connection-tls" value={local ? tls : 'verify-full'} onChange={event => setTls(event.target.value)}>
          <option value="verify-full">Verify certificate and hostname (verify-full)</option>
          {local && <>
            <option value="require">Require TLS (require)</option>
            <option value="disable">Disable TLS (disable)</option>
          </>}
        </select></label>
      </div>
      <p className="muted" id="connection-tls">Remote hosts require full certificate and hostname verification. Only localhost or a loopback address may use another mode. The scanner server must allow the exact host:port.</p>
      <ModelConsent key={String(modelAvailable)} custom available={modelAvailable} />
    </fieldset>
    {error && <p className="error" role="alert">{error} Re-enter your password to retry.</p>}
    <div className="flex flex-wrap gap-2">
      <button className="btn primary" type="submit" disabled={busy || pending}><ScanLine size={16} aria-hidden="true" />{pending ? 'Scanning…' : error ? 'Retry connection and scan' : 'Connect and scan'}</button>
      <button className="btn" type="button" onClick={onCancel}>Cancel</button>
    </div>
  </form>;
}
