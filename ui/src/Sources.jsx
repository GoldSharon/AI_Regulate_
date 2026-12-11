import React, { useState } from 'react';
import { FilePlus2, Link2, Upload } from 'lucide-react';
import { api, go, regulatory } from './api';
import { Heading, SectionHead } from './common';
import Monitors from './Monitors';

function PdfIntake({ regulator, regulatorField, mutate, busy }) {
  const [error, setError] = useState('');
  async function submit(event) {
    event.preventDefault();
    setError('');
    const body = new FormData(event.currentTarget);
    const title = body.get('title').trim();
    const file = body.get('file');
    if (!title) return setError('Enter a source title.');
    if (file.size > 8 * 1024 * 1024) return setError('Choose a PDF of 8 MiB or smaller.');
    try {
      if (!file.size || !/\.pdf$/i.test(file.name) || !(await file.slice(0, 5).text()).startsWith('%PDF-'))
        return setError('Select a non-empty PDF document.');
    } catch {
      return setError('The PDF could not be read. Choose the file again.');
    }
    body.set('title', title);
    const ok = await mutate(() => api('intake/pdf', body), 'PDF intake recorded.');
    if (ok) go(regulator, 'sources');
  }
  return (
    <>
      <SectionHead title="Upload a PDF" note="Submit a regulator document for analysis. Existing PDFs are in the regulator inboxes." />
      <form onSubmit={submit}>
        <fieldset disabled={busy} className="form-grid">
          {regulatorField}
          <label className="field">
            Source title
            <input required name="title" maxLength={200} placeholder="Name of the circular or notice" />
          </label>
          <label className="field full">
            PDF document
            <input required name="file" type="file" accept=".pdf,application/pdf" />
            <small>Maximum file size: 8 MiB.</small>
          </label>
          {error && <p role="alert" className="error full">{error}</p>}
          <div className="full">
            <button className="btn primary" type="submit"><FilePlus2 size={15} /> Submit PDF</button>
          </div>
        </fieldset>
      </form>
    </>
  );
}

export default function Sources({ detail, mutate, busy, run }) {
  const [mode, setMode] = useState(detail === 'monitor' ? 'monitor' : 'pdf');
  const [regulator, setRegulator] = useState(Object.hasOwn(regulatory, detail) ? detail : 'RBI');
  const regulatorField = (
    <label className="field">
      Regulator
      <select name="regulator" value={regulator} onChange={(event) => setRegulator(event.target.value)}>
        {Object.keys(regulatory).map((id) => <option key={id}>{id}</option>)}
      </select>
    </label>
  );
  return (
    <>
      <Heading label="Source management" title="Source setup" description="Upload a PDF or schedule automatic scans of an official regulator website." />
      <section className="panel pad intake">
        <div className="segmented" role="group" aria-label="Source options">
          <button aria-pressed={mode === 'pdf'} onClick={() => setMode('pdf')}>
            <Upload size={15} /> Upload PDF
          </button>
          <button aria-pressed={mode === 'monitor'} onClick={() => setMode('monitor')}>
            <Link2 size={15} /> Add website to monitor
          </button>
        </div>
        {mode === 'pdf'
          ? <PdfIntake {...{ regulator, regulatorField, mutate, busy }} />
          : <Monitors {...{ regulator, regulatorField, run, busy }} />}
      </section>
    </>
  );
}
