"use client";
import { createClient } from "@supabase/supabase-js";

const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
const anon = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

// null when the project isn't configured yet: the app still makes calls, it just can't save them.
export const supabase = url && anon
  ? createClient(url, anon, { auth: { persistSession: true, detectSessionInUrl: true, flowType: "pkce" } })
  : null;
