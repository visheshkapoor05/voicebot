"use client";
// Calls in Supabase: one row per call, one row per turn, and the stereo recording in the private
// "recordings" bucket under <user id>/<call id>.wav. Row-level security limits all of it to the
// signed-in user (see supabase/schema.sql).
import { supabase } from "./supabase";

export function summarise(turns) {
  const lat = turns.map((t) => t.total_ms).filter((v) => typeof v === "number").sort((a, b) => a - b);
  return {
    cost: turns.reduce((s, t) => s + (t.cost_inr || 0), 0),
    median: lat.length ? lat[Math.floor(lat.length / 2)] : null,
  };
}

export async function saveCall({ userId, call, turns, blob }) {
  const { cost, median } = summarise(turns);
  const { data, error } = await supabase.from("calls").insert({
    mode: call.mode, agent: call.agent, stt: call.stt, llm: call.llm, tts: call.tts, voice: call.voice,
    duration_s: call.duration_s, turns_count: turns.length, cost_inr: cost, median_latency_ms: median,
    outcome: call.outcome || null, notes: call.notes || null,
  }).select("id").single();
  if (error) throw error;
  const id = data.id;
  if (turns.length) {
    const { error: e2 } = await supabase.from("turns").insert(turns.map((t, i) => ({
      call_id: id, idx: i, caller: t.caller, bot: t.bot, stt_ms: t.stt_ms, llm_ms: t.llm_ms, tts_ms: t.tts_ms,
      total_ms: t.total_ms, cost_inr: t.cost_inr, metrics: t.metrics || null,
    })));
    if (e2) throw e2;
  }
  if (blob && blob.size > 44) {
    const path = `${userId}/${id}.wav`;
    const { error: e3 } = await supabase.storage.from("recordings").upload(path, blob, { contentType: "audio/wav", upsert: true });
    if (!e3) await supabase.from("calls").update({ recording_path: path }).eq("id", id);
  }
  return id;
}

export async function listCalls() {
  const { data, error } = await supabase.from("calls").select("*").order("created_at", { ascending: false }).limit(200);
  if (error) throw error;
  return data;
}

export async function getTurns(callId) {
  const { data, error } = await supabase.from("turns").select("*").eq("call_id", callId).order("idx");
  if (error) throw error;
  return data;
}

export async function recordingUrl(path) {
  const { data, error } = await supabase.storage.from("recordings").createSignedUrl(path, 3600);
  if (error) throw error;
  return data.signedUrl;
}

export async function deleteCall(call) {
  if (call.recording_path) await supabase.storage.from("recordings").remove([call.recording_path]);
  const { error } = await supabase.from("calls").delete().eq("id", call.id);
  if (error) throw error;
}
