"use client";
// One page, four tabs (the URL hash keeps the tab). Every tab stays mounted, so a call keeps going
// while you look at Pricing or the Dashboard.
import { useCallback, useEffect, useRef, useState } from "react";
import Sidebar from "@/components/Sidebar";
import VoicebotTab, { DEFAULT_AGENT } from "@/components/VoicebotTab";
import SamplesTab from "@/components/SamplesTab";
import PricingTab from "@/components/PricingTab";
import DashboardTab from "@/components/DashboardTab";
import { DEFAULT_SETTINGS, useStored } from "@/lib/store";
import { supabase } from "@/lib/supabase";

const TABS = ["voicebot", "samples", "pricing", "dashboard"];

export default function Home() {
  const [tab, setTab] = useState("voicebot");
  const [settings, setSettings] = useStored("vb.settings", DEFAULT_SETTINGS);
  const [agent, setAgent] = useStored("vb.agent", DEFAULT_AGENT);
  const [user, setUser] = useState(null);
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
    if (!supabase) return;
    supabase.auth.getSession().then(({ data }) => setUser(data.session?.user ?? null));
    const { data } = supabase.auth.onAuthStateChange((_e, session) => setUser(session?.user ?? null));
    return () => data.subscription.unsubscribe();
  }, []);

  useEffect(() => {
    let stop = false;
    const ping = async () => {
      try {
        const r = await fetch(`${settings.backend.replace(/\/$/, "")}/api/health`, { cache: "no-store" });
        if (!stop) setBackendOk(r.ok);
      } catch {
        if (!stop) setBackendOk(false);
      }
    };
    ping();
    const id = setInterval(ping, 15000);
    return () => { stop = true; clearInterval(id); };
  }, [settings.backend]);

  return (
    <div className="app">
      <Sidebar ref={dashIcon} tab={tab} onTab={goTo} savedDot={savedDot} backendOk={backendOk} user={user} />
      <main className="main">
        <div hidden={tab !== "voicebot"} style={{ flex: 1, display: tab === "voicebot" ? "flex" : undefined, flexDirection: "column" }}>
          <VoicebotTab
            agent={agent} setAgent={setAgent} settings={settings} user={user} dashIcon={dashIcon} goTo={goTo}
            onSaved={() => setRefresh((n) => n + 1)}
            onLocalCall={(c) => setLocalCalls((prev) => [{ ...c, createdAt: Date.now(), startedKey: `local-${Date.now()}` }, ...prev])}
            onSavedDot={() => setSavedDot(true)}
          />
        </div>
        <div hidden={tab !== "samples"}>
          <SamplesTab onUse={(a) => { setAgent({ agentId: a.id, prompt: a.prompt }); goTo("voicebot"); }} />
        </div>
        <div hidden={tab !== "pricing"}><PricingTab /></div>
        <div hidden={tab !== "dashboard"}>
          <DashboardTab user={user} settings={settings} setSettings={setSettings} localCalls={localCalls} refresh={refresh} active={tab === "dashboard"} />
        </div>
      </main>
    </div>
  );
}
