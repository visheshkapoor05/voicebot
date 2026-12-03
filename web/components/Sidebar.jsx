"use client";
import { forwardRef } from "react";

const ICONS = {
  voicebot: <><circle cx="12" cy="12" r="3" /><path d="M5 12a7 7 0 0 1 14 0M2 12a10 10 0 0 1 20 0" /></>,
  samples: <><rect x="4" y="4" width="7" height="7" rx="1.5" /><rect x="13" y="4" width="7" height="7" rx="1.5" /><rect x="4" y="13" width="7" height="7" rx="1.5" /><rect x="13" y="13" width="7" height="7" rx="1.5" /></>,
  announce: <><path d="M4 10v4h3l5 4V6L7 10H4z" /><path d="M16 9a4 4 0 0 1 0 6M18.5 6.5a8 8 0 0 1 0 11" /></>,
  pricing: <path d="M4 19V9M10 19V5M16 19v-7M22 19H2" />,
  dashboard: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M3 9h18M8 14h4" /></>,
};
const TABS = [["voicebot", "Voicebot"], ["samples", "Samples"], ["announce", "Announce"], ["pricing", "Pricing"], ["dashboard", "Dashboard"]];

// dashIcon: the Dashboard icon's element, the landing spot of the end-of-call animation.
const Sidebar = forwardRef(function Sidebar({ tab, onTab, savedDot, backendOk }, dashIcon) {
  return (
    <aside className="side">
      <div className="brand">
        <div className="brand-name"><span className="brand-dot" aria-hidden="true" />Dhinchak Pooja</div>
        <div className="brand-line">It may not be perfect,<br />but it will be popular.</div>
      </div>
      <nav className="nav" aria-label="Main">
        {TABS.map(([id, label]) => (
          <button key={id} type="button" className={tab === id ? "on" : ""} aria-current={tab === id ? "page" : undefined} onClick={() => onTab(id)}>
            <span ref={id === "dashboard" ? dashIcon : undefined} style={{ display: "flex", width: 18, height: 18 }}>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">{ICONS[id]}</svg>
            </span>
            {label}
            {id === "dashboard" && <span className="saved-dot" style={{ opacity: savedDot ? 1 : 0 }} aria-hidden="true" />}
          </button>
        ))}
      </nav>
      <div className="side-foot">
        <div><span className="status-dot" style={{ background: backendOk === null ? "var(--dim)" : backendOk ? "var(--green)" : "var(--red)" }} />
          {backendOk === null ? "Checking backend…" : backendOk ? "Backend connected" : "Backend not reachable"}</div>
        <div>Calls are saved on the server</div>
      </div>
    </aside>
  );
});

export default Sidebar;
