import React, { useEffect, useRef } from 'react';
import {
  LayoutDashboard,
  BookOpen,
  Files,
  MessageSquareText,
  ScanLine,
  Menu,
  X,
  ChevronsUpDown,
  ChevronRight,
  CalendarDays,
  PanelLeft,
  CircleUserRound,
} from 'lucide-react';
import { go, fmtDate, regulatory } from './api';
import { RegIcon } from './common';

const groups = [
  [
    'Workspace',
    [
      ['dashboard', 'Dashboard', LayoutDashboard],
      ['handbook', 'Policy handbook', BookOpen],
      ['sources', 'Source setup', Files],
    ],
  ],
  ['Regulator workspaces', Object.keys(regulatory).map((name) => [name, name, null])],
  [
    'AI agents',
    [
      ['ask', 'Employee Q&A', MessageSquareText],
      ['scan', 'Data scanner', ScanLine],
    ],
  ],
];
function Brand() {
  return (
    <span className="cw-brand">
      <span className="cw-brandmark">
        <img src="/clausework.svg" alt="" width="30" height="30" />
      </span>
      <span>
        Clausework<span className="cw-lab"> Lab</span>
      </span>
    </span>
  );
}
function Nav({ page, role, roles, setRole, close }) {
  return (
    <>
      <div className="cw-brandbar">
        <Brand />
        {close && (
          <button className="icon-btn" onClick={close} aria-label="Close navigation">
            <X size={19} />
          </button>
        )}
      </div>
      <nav className="cw-nav" aria-label="Workspace navigation">
        {groups.map(([label, links]) => (
          <div className="cw-navgroup" key={label}>
            <p>{label}</p>
            {links.map(([id, name, Icon]) => (
              <button
                key={id}
                aria-current={page === id ? 'page' : undefined}
                onClick={() => {
                  close?.();
                  go(id);
                }}
              >
                {Icon ? <Icon size={17} /> : <RegIcon name={id} size={17} />}
                <span>{name}</span>
              </button>
            ))}
          </div>
        ))}
      </nav>
      <div className="persona">
        <div className="persona-icon">
          <CircleUserRound size={21} />
        </div>
        <label>
          <small>DEMO PERSONA</small>
          <span>{role}</span>
          <select
            aria-label="Demo persona"
            value={role}
            onChange={(event) => setRole(event.target.value)}
          >
            {roles.map((item) => (
              <option key={item}>{item}</option>
            ))}
          </select>
        </label>
        <ChevronsUpDown size={14} />
      </div>
    </>
  );
}
export default function Shell({ page, role, roles, setRole, children }) {
  const drawer = useRef(null);
  useEffect(() => {
    const media = matchMedia('(min-width: 851px)');
    const close = () => {
      if (media.matches) drawer.current?.close();
    };
    media.addEventListener('change', close);
    return () => media.removeEventListener('change', close);
  }, []);
  const name =
    groups.flatMap(([, links]) => links).find(([id]) => id === page)?.[1] ||
    (page === 'finding' ? 'Finding detail' : 'Workspace');
  return (
    <>
      <a
        className="skip"
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById('main-content')?.focus();
        }}
      >
        Skip to content
      </a>
      <aside className="cw-sidebar">
        <Nav {...{ page, role, roles, setRole }} />
      </aside>
      <dialog
        className="drawer"
        ref={drawer}
        aria-label="Navigation"
        onClick={(event) => {
          if (event.target === drawer.current) drawer.current.close();
        }}
      >
        <div className="drawer-inner">
          <Nav {...{ page, role, roles, setRole }} close={() => drawer.current.close()} />
        </div>
      </dialog>
      <div className="cw-main">
        <div className="topbar">
          <button
            className="mobile-menu icon-btn"
            aria-label="Open navigation"
            onClick={() => drawer.current.showModal()}
          >
            <Menu size={20} />
          </button>
          <PanelLeft className="desktop-mark" size={16} />
          <span className="desktop-crumb">Workspace</span>
          <ChevronRight className="desktop-crumb" size={13} />
          <strong>{name}</strong>
          <span className="top-date">
            <CalendarDays size={15} />
            {fmtDate(new Date())}
          </span>
        </div>
        <main className="content" id="main-content" tabIndex={-1}>
          {children}
        </main>
      </div>
    </>
  );
}
