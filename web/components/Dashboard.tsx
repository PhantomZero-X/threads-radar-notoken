"use client";
import { useEffect, useMemo, useState } from "react";
import type { Post, RadarState } from "@/lib/types";

const fmt = (n: number) =>
  n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "K" : String(n);
const rel = (ts: number) => {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 3600) return Math.max(1, Math.floor(s / 60)) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
};
const COLORS = ["#f43f5e", "#f59e0b", "#10b981", "#3b82f6", "#8b5cf6", "#ec4899", "#14b8a6", "#f97316"];
const colorFor = (u: string) => COLORS[[...u].reduce((a, c) => a + c.charCodeAt(0), 0) % COLORS.length];

function MediaGrid({ post }: { post: Post }) {
  const ms = (post.media || []).slice(0, 4);
  if (!ms.length) return null;
  return (
    <div className={`media n${ms.length}`}>
      {ms.map((m, i) =>
        m.kind === "video" ? (
          <a key={i} href={post.url} target="_blank" rel="noopener noreferrer">
            <video controls preload="none" playsInline poster={m.poster || undefined} src={m.url} />
          </a>
        ) : (
          <a key={i} href={post.url} target="_blank" rel="noopener noreferrer">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img loading="lazy" alt={`Photo from @${post.username} on Threads`} src={m.url}
              onError={(e) => (e.currentTarget.closest("a") as HTMLElement)?.remove()} />
          </a>
        ))}
    </div>
  );
}

function PostCard({ post, surging }: { post: Post; surging?: boolean }) {
  return (
    <article className="post">
      <div className="post-head">
        <span className="avatar" style={{ background: colorFor(post.username || "?") }}>
          {(post.username || "?")[0].toUpperCase()}
        </span>
        <a className="user" href={post.url} target="_blank" rel="noopener noreferrer">@{post.username}</a>
        <time dateTime={post.taken_at ? new Date(post.taken_at * 1000).toISOString() : undefined}>
          {rel(post.taken_at)}
        </time>
        {surging && post.velocity ? <span className="velocity">▲ {fmt(Math.round(post.velocity))}/h</span> : null}
      </div>
      {post.text ? <p className="post-text">{post.text}</p> : null}
      <MediaGrid post={post} />
      <div className="post-meta">
        <span>♥ {fmt(post.likes)}</span><span>↩ {fmt(post.replies)}</span>
        <span>↻ {fmt(post.reposts)}</span>
        {(post.keywords || []).map((k) => <span key={k} className="tag">{k}</span>)}
      </div>
    </article>
  );
}

export default function Dashboard({ initial }: { initial: RadarState }) {
  const [data, setData] = useState(initial);
  const [tab, setTab] = useState<"latest" | "surging">("latest");
  const [filterKw, setFilterKw] = useState("");
  const [query, setQuery] = useState("");
  const [shown, setShown] = useState(30);
  const [theme, setTheme] = useState("dark");
  const [error, setError] = useState("");

  useEffect(() => {
    const saved = localStorage.getItem("radar-theme") || "dark";
    setTheme(saved); document.documentElement.dataset.theme = saved;
  }, []);
  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next); document.documentElement.dataset.theme = next;
    localStorage.setItem("radar-theme", next);
  };
  const refresh = async () => {
    try {
      const r = await fetch("/api/state", { cache: "no-store" });
      if (!r.ok) throw new Error(String(r.status));
      setData(await r.json()); setError("");
    } catch { setError("Refresh failed — showing the last good snapshot."); }
  };

  const list = useMemo(() => {
    let src = tab === "surging" ? data.surging : data.posts;
    if (filterKw) src = src.filter((p) => (p.keywords || []).includes(filterKw));
    if (query) {
      const q = query.toLowerCase();
      src = src.filter((p) => (p.text || "").toLowerCase().includes(q) ||
        (p.username || "").toLowerCase().includes(q.replace(/^@/, "")));
    }
    return src;
  }, [data, tab, filterKw, query]);

  const live = data.keywords.filter((k) => k.status === "ok").length;
  const newLast = data.keywords.reduce((a, k) => a + (k.new_count || 0), 0);
  const engagement = data.keywords.reduce((a, k) => a + (k.engagement || 0), 0);
  const maxNew = Math.max(1, ...data.keywords.map((k) => k.new_count || 0));

  return (
    <>
      <header className="topbar">
        <div className="wrap topbar-in">
          <a className="brand" href="/"><span className="logo" aria-hidden="true" />Threads Radar</a>
          <span className={`pill ${data.last_status === "ok" ? "ok" : "bad"}`}>
            <span className="dot" />{data.last_status}
          </span>
          <span className="spacer" />
          <button className="btn" onClick={refresh}>Refresh</button>
          <button className="btn" onClick={toggleTheme} aria-label="Toggle theme">{theme === "dark" ? "Light" : "Dark"}</button>
        </div>
      </header>
      <main className="wrap">
        <section className="hero">
          <h1>Trending on Threads, no token required.</h1>
          <p>Keyword spikes, rising terms and surging posts from public Threads pages —
            Indonesia watchlist plus Google Trends discovery, polled every 30 minutes,
            server-rendered on every visit.</p>
          <p className="muted">Last poll {data.last_cycle ? new Date(data.last_cycle * 1000).toLocaleString() : "—"}</p>
        </section>
        {error ? <div className="banner" role="alert">{error}</div> : null}
        <section className="stats" aria-label="Statistics">
          <div className="stat"><strong>{fmt(data.total_posts)}</strong><span>posts tracked</span></div>
          <div className="stat"><strong>{fmt(newLast)}</strong><span>new last poll</span></div>
          <div className="stat"><strong>{fmt(engagement)}</strong><span>engagement seen</span></div>
          <div className="stat"><strong>{live}/{data.keywords.length}</strong><span>keywords live</span></div>
        </section>
        <div className="layout">
          <aside>
            <section className="card">
              <h2>Watchlist heat</h2>
              {data.keywords.map((k) => (
                <button key={k.keyword} className={`kw ${filterKw === k.keyword ? "active" : ""}`}
                  onClick={() => { setFilterKw(filterKw === k.keyword ? "" : k.keyword); setShown(30); }}>
                  <span className="kw-top"><span className="kw-name">{k.keyword}</span>
                    <span className={`badge ${k.status}`}>{k.status}</span></span>
                  <span className="kw-sub">{k.new_count} new · {k.gathered} seen · {fmt(k.engagement)} engagement</span>
                  <span className="bar"><span style={{ width: `${Math.round((k.new_count / maxNew) * 100)}%` }} /></span>
                </button>
              ))}
              {!data.keywords.length ? <p className="muted">No poll data yet.</p> : null}
            </section>
            <section className="card">
              <h2>Rising terms</h2>
              <div className="chips">
                {data.rising.map((r) => (
                  <span key={r.term} className="chip">{r.term} <em>{r.ratio}×</em></span>
                ))}
                {!data.rising.length ? <p className="muted">Nothing rising above baseline yet.</p> : null}
              </div>
            </section>
            <section className="card">
              <h2>Alerts</h2>
              {data.alerts.slice(0, 8).map((a) => (
                <p key={a.id} className="alert">{a.message}<span>{rel(a.ts)}</span></p>
              ))}
              {!data.alerts.length ? <p className="muted">No alerts yet.</p> : null}
            </section>
          </aside>
          <section className="card feed">
            <div className="feed-head">
              <div className="tabs" role="tablist">
                <button role="tab" aria-selected={tab === "latest"} className={tab === "latest" ? "on" : ""}
                  onClick={() => { setTab("latest"); setShown(30); }}>Latest</button>
                <button role="tab" aria-selected={tab === "surging"} className={tab === "surging" ? "on" : ""}
                  onClick={() => { setTab("surging"); setShown(30); }}>Surging</button>
              </div>
              <input type="search" placeholder="Search posts or @username" value={query}
                onChange={(e) => { setQuery(e.target.value); setShown(30); }} aria-label="Search posts" />
            </div>
            {filterKw ? (
              <button className="chip clear" onClick={() => setFilterKw("")}>
                Filtering: {filterKw} ✕
              </button>
            ) : null}
            <p className="muted count">{Math.min(shown, list.length)} of {list.length} shown</p>
            {list.slice(0, shown).map((p) => <PostCard key={p.code} post={p} surging={tab === "surging"} />)}
            {!list.length ? <p className="muted pad">No posts match. Try clearing the filter or search.</p> : null}
            {list.length > shown ? (
              <button className="loadmore" onClick={() => setShown(shown + 30)}>
                Load more posts ({list.length - shown} remaining)
              </button>
            ) : null}
          </section>
        </div>
        <footer>
          <p>Public Threads data only — no login, no token, no private accounts. Bounded sample per poll;
            media served from Meta CDN and refreshed on re-sighting. Source:{" "}
            <a href="https://github.com/PhantomZero-X/threads-radar-notoken" rel="noopener noreferrer">GitHub</a>.</p>
        </footer>
      </main>
    </>
  );
}
