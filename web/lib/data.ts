import type { RadarState } from "./types";

// The poller (GitHub Actions, proven IP) publishes data.json; this SSR app
// renders it per-request. History carryover is stripped server-side so the
// browser never downloads megabytes of baseline data.
export const DATA_URL = process.env.RADAR_DATA_URL ||
  "https://phantomzero-x.github.io/threads-radar-notoken/data.json";
export const SITE_URL = (process.env.NEXT_PUBLIC_SITE_URL ||
  "https://threads-radar-jet.vercel.app").replace(/\/$/, "");

const EMPTY: RadarState = { last_cycle: 0, last_status: "unavailable", total_posts: 0,
  keywords: [], rising: [], alerts: [], surging: [], posts: [] };

export async function getState(): Promise<RadarState> {
  try {
    const r = await fetch(DATA_URL, { cache: "no-store",
      signal: AbortSignal.timeout(10000),
      headers: { "user-agent": "threads-radar-ssr/1.0" } });
    if (!r.ok) return EMPTY;
    const data = await r.json();
    delete data.history;
    return { ...EMPTY, ...data };
  } catch { return EMPTY; }
}
