"use client";
// One page, four tabs (the URL hash keeps the tab). Every tab stays mounted, so a call keeps going
// while you look at Pricing or the Dashboard.
import { useCallback, useEffect, useRef, useState } from "react";
import Sidebar from "@/components/Sidebar";
import VoicebotTab, { DEFAULT_AGENT } from "@/components/VoicebotTab";
import SamplesTab from "@/components/SamplesTab";
import AnnounceTab from "@/components/AnnounceTab";
import PricingTab from "@/components/PricingTab";
import DashboardTab from "@/components/DashboardTab";
import { DEFAULT_SETTINGS, useStored } from "@/lib/store";

const TABS = ["voicebot", "samples", "announce", "pricing", "dashboard"];

export default function Home() {
  const [tab, setTab] = useState("voicebot");
  const [settings] = useStored("vb.settings", DEFAULT_SETTINGS);
  const [agent, setAgent] = useStored("vb.agent", DEFAULT_AGENT);
  const [backendOk, setBackendOk] = useState(null);
  const [localCalls, setLocalCalls] = useState([]);
  const [savedDot, setSavedDot] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const dashIcon = useRef(null);

  useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash.replace("#", "");
      if (TABS.includes(h)) setTab(h);
    };
    fromHash();
    window.addEventListener("hashchange", fromHash);
    return () => window.removeEventListener("hashchange", fromHash);
  }, []);

  const goTo = useCallback((t) => {
    setTab(t);
    if (window.location.hash !== `#${t}`) history.replaceState(null, "", `#${t}`);
    if (t === "dashboard") setSavedDot(false);
  }, []);

  useEffect(() => {
    let stop = false;
    const ping = async () => {
      try {
        const r = await fetch("/api/health", { cache: "no-store" });
        if (!stop) setBackendOk(r.ok);
      } catch {
        if (!stop) setBackendOk(false);
      }
    };
    ping();
    const id = setInterval(ping, 15000);
    return () => { stop = true; clearInterval(id); };
  }, []);

  return (
    <div className="app">
      <Sidebar ref={dashIcon} tab={tab} onTab={goTo} savedDot={savedDot} backendOk={backendOk} />
      <main className="main">
        <div hidden={tab !== "voicebot"} style={{ flex: 1, display: tab === "voicebot" ? "flex" : undefined, flexDirection: "column" }}>
          <VoicebotTab
            agent={agent} setAgent={setAgent} settings={settings} dashIcon={dashIcon} goTo={goTo}
            onSaved={() => setRefresh((n) => n + 1)}
            onLocalCall={(c) => setLocalCalls((prev) => [{ ...c, createdAt: Date.now(), startedKey: `local-${Date.now()}` }, ...prev])}
            onSavedDot={() => setSavedDot(true)}
          />
        </div>
        <div hidden={tab !== "samples"}>
          <SamplesTab onUse={(a) => { setAgent({ agentId: a.id, prompt: a.prompt }); goTo("voicebot"); }} />
        </div>
        <div hidden={tab !== "announce"}><AnnounceTab /></div>
        <div hidden={tab !== "pricing"}><PricingTab /></div>
        <div hidden={tab !== "dashboard"}>
          <DashboardTab localCalls={localCalls} refresh={refresh} active={tab === "dashboard"} />
        </div>
      </main>
    </div>
  );
}
