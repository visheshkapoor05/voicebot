"use client";
// Calls are kept by the server the page came from (backend/call_store.py): a SQLite row per call, a
// row per turn, and the stereo recording (caller left, bot right) as a WAV file on its disk.

export function summarise(turns) {
  const lat = turns.map((t) => t.total_ms).filter((v) => typeof v === "number").sort((a, b) => a - b);
  return {
    cost: turns.reduce((s, t) => s + (t.cost_inr || 0), 0),
    median: lat.length ? lat[Math.floor(lat.length / 2)] : null,
  };
}

async function ok(r) {
  if (!r.ok) throw new Error(`${r.status} ${(await r.text().catch(() => "")).slice(0, 120)}`);
  return r;
}

export async function saveCall({ call, turns, blob }) {
  const r = await ok(await fetch("/api/calls", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({
      call: {
        mode: call.mode, agent: call.agent, stt: call.stt, llm: call.llm, tts: call.tts, voice: call.voice,
        duration_s: call.duration_s, outcome: call.outcome || null, notes: call.notes || null,
      },
      turns: turns.map((t) => ({
        caller: t.caller, bot: t.bot, stt_ms: t.stt_ms, llm_ms: t.llm_ms, tts_ms: t.tts_ms,
        total_ms: t.total_ms, cost_inr: t.cost_inr, metrics: t.metrics || null,
      })),
    }),
  }));
  const { id } = await r.json();
  if (blob && blob.size > 44) {
    // the call is already saved; a failed upload only means no recording
    await fetch(`/api/calls/${id}/recording`, { method: "PUT", headers: { "content-type": "audio/wav" }, body: blob }).catch(() => {});
  }
  return id;
}

export async function listCalls() {
  return (await ok(await fetch("/api/calls", { cache: "no-store" }))).json();
}

export async function getTurns(callId) {
  return (await ok(await fetch(`/api/calls/${callId}/turns`, { cache: "no-store" }))).json();
}

export const recordingUrl = (callId) => `/api/calls/${callId}/recording`;

export async function deleteCall(call) {
  await ok(await fetch(`/api/calls/${call.id}`, { method: "DELETE" }));
}
