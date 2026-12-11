import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { AlertCircle, CheckCircle2, Download, LoaderCircle, RefreshCw, X } from 'lucide-react';
import { api, enc, go, officer, readRoute, regulatory, states, validateWorkspace } from './api';
import { Empty, Heading } from './common';
import Shell from './Shell';
import { Dashboard } from './Overview';
import Sources from './Sources';
import Finding from './Finding';
import { Scan } from './Tools';
import PolicyChat, { usePolicyChat } from './PolicyChat';
import RegulatorWorkspace from './RegulatorWorkspace';
import { EmployeeHandbook } from './PolicyReader';
import './styles.css';

function PdfReader({ pdf, close }) {
  const ref = useRef(null);
  useEffect(() => {
    ref.current.showModal();
    return () => URL.revokeObjectURL(pdf.url);
  }, [pdf]);
  return (
    <dialog className="pdf-dialog" ref={ref} aria-label="Source PDF" onClose={close}>
      <header>
        <div>
          <div className="kicker">SOURCE DOCUMENT</div>
          <h2>{pdf.title}</h2>
        </div>
        <button className="icon-btn" aria-label="Close PDF" onClick={() => ref.current.close()}>
          <X size={20} />
        </button>
      </header>
      <object
        aria-label="Original source PDF"
        data={`${pdf.url}${pdf.page ? '#page=' + enc(pdf.page) : ''}`}
        type="application/pdf"
      >
        <p>Use the download link to read the source PDF.</p>
      </object>
      <footer>
        <span className="meta">
          {pdf.page ? `Citation on page ${pdf.page}` : 'Original document'}
        </span>
        <a href={pdf.url} download={pdf.filename} className="btn">
          <Download size={15} />
          Download PDF
        </a>
      </footer>
    </dialog>
  );
}
function LegacyPage({ page, detail }) {
  useEffect(() => {
    const regulator = Object.hasOwn(regulatory, detail) ? detail : 'RBI';
    if (page === 'findings' && !Object.hasOwn(regulatory, detail)) {
      window.location.replace(`#dashboard/${states.includes(detail) ? enc(detail) : 'review'}`);
    } else {
      const section = { policy: '', findings: '/review', tasks: '/tasks', audit: '/audit' }[page];
      window.location.replace(`#${regulator}${section}`);
    }
  }, [page, detail]);
  return null;
}
function App() {
  const [[page, detail, origin, section], setRoute] = useState(readRoute),
    [data, setData] = useState(null),
    [busy, setBusy] = useState(false),
    [stale, setStale] = useState(false),
    [notice, setNotice] = useState(null),
    [pdf, setPdf] = useState(null);
  const [person, setPerson] = useState(() => {
    try {
      return sessionStorage.getItem('cw-persona') || officer;
    } catch {
      return officer;
    }
  });
  const locked = useRef(false);
  const chat = usePolicyChat();
  const isReader = page === 'handbook';
  const load = useCallback(async () => {
    setData(validateWorkspace(await api('workspace')));
    setStale(false);
  }, []);
  const run = useCallback(
    async (action, message = '') => {
      if (locked.current) return false;
      locked.current = true;
      setBusy(true);
      setNotice(null);
      try {
        await action();
        if (message) setNotice({ text: message });
        return true;
      } catch (error) {
        let text = error.message || 'Request failed. Please try again.';
        if ([409, 412].includes(error.status)) {
          try {
            await load();
            text += ' Latest workspace loaded; review the current revision.';
          } catch {
            setStale(true);
            text += ' Refresh the workspace before acting.';
          }
        }
        setNotice({ text, error: true });
        return false;
      } finally {
        locked.current = false;
        setBusy(false);
      }
    },
    [load],
  );
  const refresh = useCallback(() => run(load), [run, load]);
  useEffect(() => {
    if (!isReader) refresh();
  }, [refresh, isReader]);
  useEffect(() => {
    const change = () => {
      setRoute(readRoute());
      window.scrollTo(0, 0);
      document.getElementById('main-content')?.focus({ preventScroll: true });
    };
    window.addEventListener('hashchange', change);
    return () => window.removeEventListener('hashchange', change);
  }, []);
  useEffect(() => {
    document.title = `${document.querySelector('h1')?.textContent || 'Compliance workspace'} · Clausework Lab`;
  }, [page, detail, data]);
  const mutate = (action, message) =>
    run(async () => {
      if (stale) throw new Error('Refresh the workspace before submitting another change.');
      await action();
      try {
        await load();
      } catch (error) {
        setStale(true);
        throw new Error(`Change accepted, but refresh failed: ${error.message} Do not resubmit.`);
      }
    }, message);
  const roles = [
    ...new Set(
      [
        officer,
        ...(data?.findings || []).flatMap((row) => [row.reviewer, row.owner]),
        ...(data?.tasks || []).map((row) => row.owner),
        'Employee',
      ].filter(Boolean),
    ),
  ];
  const role = roles.includes(person) ? person : officer;
  function setRole(value) {
    if (locked.current) return;
    setPerson(value);
    try {
      sessionStorage.setItem('cw-persona', value);
    } catch {}
    setNotice({ text: `Demo persona changed to ${value}.` });
  }
  const ingest = (source) =>
    mutate(
      () => api(`sources/${enc(source.id)}/ingest`, {}),
      `${source.regulator} source ingested. Workspace refreshed.`,
    );
  const openPdf = (id, pageNumber) =>
    run(async () => {
      const blob = await api(`sources/${enc(id)}/pdf`, undefined, 'pdf'),
        source = data.sources.find((item) => item.id === id);
      setPdf({
        url: URL.createObjectURL(new Blob([blob], { type: 'application/pdf' })),
        title: source?.title || String(id),
        filename: source?.filename || `${id}.pdf`,
        page: pageNumber,
      });
    });
  const props = { data, role, setRole, mutate, busy: busy || stale, ingest, openPdf, run };
  const pages = {
    dashboard: Dashboard,
    findings: LegacyPage,
    sources: Sources,
    finding: Finding,
    policy: LegacyPage,
    tasks: LegacyPage,
    audit: LegacyPage,
    ask: PolicyChat,
    scan: Scan,
  };
  const isReg = Object.hasOwn(regulatory, page),
    Page = isReg ? RegulatorWorkspace : Object.hasOwn(pages, page) ? pages[page] : null;
  const findingRegulator = page === 'finding' && data?.findings.find((row) => row.id === detail)?.regulator;
  if (isReader) {
    const regulator = Object.hasOwn(regulatory, detail) ? detail : 'RBI';
    return <EmployeeHandbook key={regulator} regulator={regulator} />;
  }
  return (
    <Shell
      page={findingRegulator || page} {...{ role, roles, setRole }}
    >
      {data && (
        <div className="sync-line">
          <button
            className="icon-btn"
            disabled={busy}
            aria-label="Refresh workspace"
            title="Refresh workspace"
            onClick={refresh}
          >
            <RefreshCw size={15} className={busy ? 'rotating' : ''} />
          </button>
        </div>
      )}
      {stale && (
        <div role="alert" className="error mb-4">
          Workspace data is out of date.{' '}
          <button className="text-link" disabled={busy} onClick={refresh}>
            Refresh workspace
          </button>
        </div>
      )}
      {!data ? (
        <>
          <Heading
            label="Workspace overview"
            title="Compliance dashboard"
            description="Your regulatory operations workspace."
          />
          <div className="panel pad connection">
            {busy ? (
              <div className="empty" role="status">
                <LoaderCircle size={25} className="rotating" />
                <strong>Loading workspace…</strong>
              </div>
            ) : (
              <>
                <Empty icon={AlertCircle} title="Workspace unavailable">
                  The API could not load your workspace. No sample counts or findings are being
                  substituted.
                </Empty>
                {notice?.error && (
                  <p className="error" role="alert">
                    {notice.text}
                  </p>
                )}
                <button className="btn" onClick={refresh}>
                  <RefreshCw size={15} />
                  Retry connection
                </button>
              </>
            )}
          </div>
        </>
      ) : Page ? (
        <Page
          key={`${page}/${detail}`}
          {...props}
          {...(page === 'ask' ? { chat } : {})}
          {...{ page, detail, initial: detail, id: detail, section: findingRegulator === origin ? section : '', regulator: isReg ? page : undefined }}
        />
      ) : (
        <>
          <Heading label="Navigation" title="Page not found" />
          <button className="btn" onClick={() => go('dashboard')}>
            Back to dashboard
          </button>
        </>
      )}
      {data && notice && (
        <div
          className={`toast ${notice.error ? 'bad' : ''}`}
          role={notice.error ? 'alert' : 'status'}
        >
          {notice.error ? <AlertCircle size={18} /> : <CheckCircle2 size={18} />}
          <span>{notice.text}</span>
          <button className="icon-btn" aria-label="Dismiss message" onClick={() => setNotice(null)}>
            <X size={16} />
          </button>
        </div>
      )}
      {pdf && <PdfReader pdf={pdf} close={() => setPdf(null)} />}
    </Shell>
  );
}
createRoot(document.getElementById('root')).render(<App />);
