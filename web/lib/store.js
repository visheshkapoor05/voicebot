"use client";
// Per-browser settings, kept in localStorage: the backend address, the API keys and the agent setup.
// Keys never leave this browser except inside a call request to the backend you configured.
import { useCallback, useEffect, useState } from "react";

function read(key, fallback) {
  try {
    const v = localStorage.getItem(key);
    return v ? { ...fallback, ...JSON.parse(v) } : fallback;
  } catch {
    return fallback;
  }
}

export function useStored(key, fallback) {
  const [value, setValue] = useState(fallback);
  useEffect(() => setValue(read(key, fallback)), [key]); // eslint-disable-line react-hooks/exhaustive-deps
  const update = useCallback((patch) => {
    setValue((prev) => {
      const next = typeof patch === "function" ? patch(prev) : { ...prev, ...patch };
      try { localStorage.setItem(key, JSON.stringify(next)); } catch {}
      return next;
    });
  }, [key]);
  return [value, update];
}

export const DEFAULT_SETTINGS = {
  backend: process.env.NEXT_PUBLIC_DEFAULT_BACKEND || "http://localhost:8000",
  keys: {},
};
