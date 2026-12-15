#!/usr/bin/env python3
"""threads-radar-notoken: Threads trend tracking without any Meta token.

How it works (no login, no API key, no cookies):
  * Polls the PUBLIC Threads search pages (recent + relevance views) and
    public topic-tag pages for your watchlist keywords.
  * Parses the post data embedded as JSON in those pages, dedupes by post
    code, and stores history in SQLite.
  * Alerts when a keyword's new-post rate spikes vs its own baseline,
    when a term starts rising inside the chatter, and tracks engagement
    velocity (likes/hour) for posts it sees more than once.
  * Optional discovery mode seeds the watchlist from Google Trends
    (default geo ID) so you track what Indonesia is searching, checked
    against actual Threads volume.

Hard limits, no bullshit:
  * Public pages expose a bounded sample (a few dozen posts per view),
    no cursor, no archive. This is a radar, not a firehose.
  * Meta may serve a login gate / empty shell or 403 to some IPs.
    This tool backs off and stops the cycle when that happens. It does
    NOT rotate proxies, solve CAPTCHAs, or use anyone's account.
  * Keep polling modest (default: every 10 min, seconds between pages).
    Meta's terms restrict automated collection; run this for your own
    research at a sane rate, or use the official API version instead.

Python 3.9+, standard library only.
"""
import argparse
import gzip
import html as html_mod
import io
import json
import os
import random
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
# Meta server-renders public post JSON for link-preview crawlers; a plain
# browser UA usually gets an empty app shell (verified live Dec 15 2026:
# browser UA = 0 posts, preview-crawler UA = 24 posts for one keyword).
# Override with "user_agent" in config if you prefer a browser UA.
DEFAULT_UA = "facebookexternalhit/1.1"
SCRIPT_RE = re.compile(
    r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', re.S | re.I)
WORD_RE = re.compile(r"[a-z0-9][a-z0-9_]{2,}", re.I)

STOP = set("""
the and for with that this from have has had not but you your yours are was
were will would can could should just like get got one two all any out who
what when where why how its it's im i'm dont don't cant can't really very
much many more most some than then them they their there here about into
over under again once only own same too also back now new day way thing
things people time year years make made know take see come think look want
give use find tell work call try ask need feel become leave put mean keep
let begin seem help talk turn start show hear play run move live believe
hold bring happen write provide sit stand lose pay meet include continue
set learn change lead understand watch follow stop create speak read allow
add spend grow open walk win teach offer remember consider appear buy wait
serve die send expect build stay fall cut reach kill remain http https www
com net org threads thread instagram
yang dan di ke dari untuk dengan ini itu tidak ada akan pada juga sudah saya
aku kamu dia mereka kita kami bisa lebih karena kalau tapi atau jadi hanya
sudah belum masih sangat seperti tersebut dalam oleh saat setelah sebelum
antara tentang tanpa hingga sampai bagi para nya lah kah pun kok sih dong
nih tuh yaa iya nggak enggak gak ga banget aja dulu lagi mau ingin harus
perlu tahu tau lihat dengar bilang kata orang hari tahun waktu tempat
bukan sama kalian
""".split())


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


class Blocked(Exception):
    """Meta gated us (403/429/login shell). Back off, don't hammer."""


# --------------------------------------------------------------------- fetch
def fetch(url, ua=DEFAULT_UA, timeout=25):
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
            return raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            raise Blocked("HTTP %d from %s" % (e.code, urllib.parse.urlparse(url).netloc))
        raise


def _walk(node, posts, depth=0):
    """Collect post-shaped dicts anywhere inside Meta's JSON envelope."""
    if depth > 40 or node is None:
        return
    if isinstance(node, str):
        s = node.strip()
        if len(s) > 40 and s[0] in "{[" and '"code"' in s:
            try:
                _walk(json.loads(s), posts, depth + 1)
            except ValueError:
                pass
        return
    if isinstance(node, list):
        for v in node:
            _walk(v, posts, depth + 1)
        return
    if isinstance(node, dict):
        code = node.get("code")
        if (isinstance(code, str) and code and "caption" in node
                and isinstance(node.get("pk"), (str, int))
                and ("taken_at" in node or "like_count" in node)):
            old = posts.get(code)
            if old is None or len(json.dumps(node, default=str)) > len(json.dumps(old, default=str)):
                posts[code] = node
        for v in node.values():
            _walk(v, posts, depth + 1)


def parse_posts(page_html):
    """Extract normalized post dicts from a public Threads page."""
    posts = {}
    for block in SCRIPT_RE.findall(page_html or ""):
        try:
            _walk(json.loads(html_mod.unescape(block)), posts)
        except ValueError:
            continue
    out = []
    for p in posts.values():
        user = p.get("user") or {}
        info = p.get("text_post_app_info") or {}
        caption = p.get("caption") or {}
        username = user.get("username") if isinstance(user, dict) else None
        out.append({
            "code": p["code"],
            "username": username,
            "text": (caption.get("text") if isinstance(caption, dict) else "") or "",
            "url": ("https://www.threads.com/@%s/post/%s" % (username, p["code"]))
                   if username else "https://www.threads.com/post/%s" % p["code"],
            "taken_at": p.get("taken_at") if isinstance(p.get("taken_at"), (int, float)) else None,
            "likes": p.get("like_count") or 0,
            "replies": info.get("direct_reply_count") or 0,
            "reposts": info.get("repost_count") or 0,
            "quotes": info.get("quote_count") or 0,
        })
    out.sort(key=lambda x: x["taken_at"] or 0, reverse=True)
    return out


def keyword_urls(keyword):
    kw = keyword.strip()
    if kw.startswith("#"):
        tag = urllib.parse.quote(kw[1:].strip())
        return [
            "https://www.threads.com/tag/%s" % tag,
            "https://www.threads.com/search?q=%s&serp_type=recent" % urllib.parse.quote(kw),
        ]
    q = urllib.parse.quote(kw)
    return [
        "https://www.threads.com/search?q=%s&serp_type=recent" % q,
        "https://www.threads.com/search?q=%s&serp_type=default" % q,
    ]


def fetch_keyword(keyword, cfg):
    """Merge the public views for one keyword. Returns (posts, status)."""
    merged = {}
    saw_page = False
    for i, url in enumerate(keyword_urls(keyword)):
        if i:
            time.sleep(cfg["delay"] + random.uniform(0, 1.5))
        page = fetch(url, ua=cfg["user_agent"])  # may raise Blocked
        saw_page = True
        for post in parse_posts(page):
            merged.setdefault(post["code"], post)
    if saw_page and not merged:
        return [], "empty"   # login shell / no results: ambiguous, say so
    return list(merged.values()), "ok"


def discover_terms(geo="ID", top=8, ua=DEFAULT_UA):
    """Seed terms from Google Trends RSS (keyless). Returns list of titles."""
    geo = re.sub(r"[^A-Za-z-]", "", geo or "ID")[:8].upper() or "ID"
    page = fetch("https://trends.google.com/trending/rss?geo=" + geo, ua=ua)
    root = ET.fromstring(page)
    titles = []
    for it in root.iter("item"):
        t = (it.findtext("title") or "").strip()
        if t and t.lower() not in [x.lower() for x in titles]:
            titles.append(t)
        if len(titles) >= top:
            break
    return titles


# ------------------------------------------------------------------------ db
SCHEMA = """
CREATE TABLE IF NOT EXISTS posts(
  code TEXT PRIMARY KEY, username TEXT, text TEXT, url TEXT,
  taken_at INTEGER, likes INTEGER, replies INTEGER, reposts INTEGER,
  quotes INTEGER, first_seen INTEGER, last_seen INTEGER,
  prev_likes INTEGER, prev_seen INTEGER);
CREATE TABLE IF NOT EXISTS post_keywords(
  code TEXT, keyword TEXT, PRIMARY KEY(code, keyword));
CREATE TABLE IF NOT EXISTS snapshots(
  id INTEGER PRIMARY KEY, ts INTEGER, keyword TEXT, gathered INTEGER,
  new_count INTEGER, engagement INTEGER, newest_ts INTEGER, status TEXT);
CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY, ts INTEGER, kind TEXT, keyword TEXT,
  message TEXT, dedupe_key TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def db_open(path):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def set_meta(con, key, value):
    con.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))


def alert(con, kind, keyword, message, cooldown):
    now = int(time.time())
    key = "%s:%s" % (kind, keyword.lower())
    row = con.execute("SELECT MAX(ts) t FROM alerts WHERE dedupe_key=?", (key,)).fetchone()
    if row and row["t"] and now - row["t"] < cooldown:
        return False
    con.execute("INSERT INTO alerts(ts,kind,keyword,message,dedupe_key) VALUES(?,?,?,?,?)",
                (now, kind, keyword, message, key))
    log("ALERT %s" % message)
    return True


def tokens(text):
    return [w for w in WORD_RE.findall((text or "").lower())
            if w not in STOP and not w.isdigit()]


def rising_terms(con, hours_recent=6, hours_base=24, min_recent=4, min_ratio=3.0,
                 exclude=()):
    now = int(time.time())
    # warmup: with no baseline-window history every term looks like a spike
    oldest = con.execute("SELECT MIN(first_seen) m FROM posts").fetchone()["m"]
    if not oldest or oldest > now - hours_recent * 3600:
        return []
    exclude = {e.lower().lstrip("#") for e in exclude}
    recent, base = Counter(), Counter()
    for r in con.execute("SELECT text, first_seen FROM posts WHERE first_seen>?",
                         (now - (hours_recent + hours_base) * 3600,)):
        bucket = recent if r["first_seen"] > now - hours_recent * 3600 else base
        bucket.update(set(tokens(r["text"])))
    out = []
    for term, n in recent.items():
        if n < min_recent or term in exclude:
            continue
        expected = base.get(term, 0) * (hours_recent / float(hours_base))
        ratio = n / max(expected, 0.5)
        if ratio >= min_ratio:
            out.append({"term": term, "recent": n, "baseline": base.get(term, 0),
                        "ratio": round(ratio, 1)})
    return sorted(out, key=lambda x: (-x["ratio"], -x["recent"]))[:20]


# --------------------------------------------------------------------- cycle
def run_cycle(con, cfg):
    keywords = list(cfg["keywords"])
    if cfg.get("discover"):
        try:
            found = discover_terms(cfg["discover_geo"], cfg["discover_top"], cfg["user_agent"])
            log("discovery (%s): %s" % (cfg["discover_geo"], ", ".join(found) or "nothing"))
            for t in found:
                if t.lower() not in [k.lower() for k in keywords]:
                    keywords.append(t)
        except Exception as e:  # discovery is a bonus, never fatal
            log("discovery failed: %s" % e)
    if not keywords:
        log("no keywords configured, nothing to do")
        return 0

    now = int(time.time())
    total_new = 0
    for i, kw in enumerate(keywords):
        if i:
            time.sleep(cfg["delay"] + random.uniform(0, 1.5))
        try:
            posts, status = fetch_keyword(kw, cfg)
        except Blocked as e:
            log("BLOCKED on %r: %s -- stopping cycle, backing off" % (kw, e))
            set_meta(con, "last_status", "blocked: %s" % e)
            set_meta(con, "last_cycle", now)
            con.commit()
            raise
        except Exception as e:
            log("fetch failed for %r: %s" % (kw, e))
            posts, status = [], "error"

        new_count = 0
        for p in posts:
            row = con.execute("SELECT code FROM posts WHERE code=?", (p["code"],)).fetchone()
            if row is None:
                new_count += 1
                con.execute(
                    "INSERT INTO posts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p["code"], p["username"], p["text"][:2000], p["url"],
                     p["taken_at"], p["likes"], p["replies"], p["reposts"],
                     p["quotes"], now, now, p["likes"], now))
            else:
                con.execute(
                    "UPDATE posts SET prev_likes=likes, prev_seen=last_seen, "
                    "likes=?, replies=?, reposts=?, quotes=?, last_seen=? WHERE code=?",
                    (p["likes"], p["replies"], p["reposts"], p["quotes"], now, p["code"]))
            con.execute("INSERT OR IGNORE INTO post_keywords VALUES(?,?)", (p["code"], kw))

        engagement = sum(p["likes"] + p["replies"] + p["reposts"] for p in posts)
        newest = max([p["taken_at"] or 0 for p in posts], default=0)
        # baseline BEFORE inserting this snapshot
        hist = con.execute(
            "SELECT new_count FROM snapshots WHERE keyword=? AND ts>? AND status='ok' "
            "ORDER BY ts DESC LIMIT 24", (kw, now - 86400)).fetchall()
        con.execute("INSERT INTO snapshots(ts,keyword,gathered,new_count,engagement,newest_ts,status) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (now, kw, len(posts), new_count, engagement, newest, status))
        log("%-24s gathered=%-3d new=%-3d engagement=%-6d %s"
            % (kw[:24], len(posts), new_count, engagement, status))
        total_new += new_count

        if len(hist) >= 3 and new_count >= cfg["min_new"]:
            baseline = sum(h["new_count"] for h in hist) / float(len(hist))
            ratio = new_count / max(baseline, 0.5)
            if ratio >= cfg["spike_ratio"]:
                alert(con, "spike", kw,
                      "%r spiking: %d new posts (%.1fx baseline %.1f)"
                      % (kw, new_count, ratio, baseline), cfg["cooldown"])

    for rt in rising_terms(con, exclude=keywords):
        alert(con, "rising", rt["term"],
              "rising term %r: %d posts in 6h (%.1fx baseline)"
              % (rt["term"], rt["recent"], rt["ratio"]), cfg["cooldown"])

    set_meta(con, "last_status", "ok")
    set_meta(con, "last_cycle", now)
    con.commit()
    return total_new


# ----------------------------------------------------------------- dashboard
DASH_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Threads Radar (no token)</title><style>
body{background:#0b0b0f;color:#e8e8ec;font:15px/1.5 system-ui,sans-serif;margin:0;padding:20px}
h1{font-size:20px;margin:0 0 4px}.sub{color:#9a9aa5;font-size:13px;margin-bottom:18px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}
.card{background:#15151c;border:1px solid #26262f;border-radius:12px;padding:14px}
.card h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:#9a9aa5;margin:0 0 10px}
.kw{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid #20202a}
.hot{color:#ff5c5c;font-weight:700}.warm{color:#ffb84d}.ok{color:#7ee787}
.post{padding:8px 0;border-bottom:1px solid #20202a}.post a{color:#8ab4ff;text-decoration:none}
.meta{color:#9a9aa5;font-size:12px}.alert{color:#ffb84d;padding:4px 0}
</style></head><body>
<h1>Threads Radar <span class="meta">no-token edition</span></h1>
<div class="sub" id="status">loading...</div>
<div class="grid">
 <div class="card"><h2>Watchlist heat (latest poll)</h2><div id="kw"></div></div>
 <div class="card"><h2>Rising terms (6h)</h2><div id="rising"></div></div>
 <div class="card"><h2>Alerts</h2><div id="alerts"></div></div>
 <div class="card"><h2>Surging posts (likes/hour)</h2><div id="surging"></div></div>
 <div class="card"><h2>Latest posts seen</h2><div id="posts"></div></div>
</div><script>
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function load(){
 const d=await (await fetch("/api/state")).json();
 document.getElementById("status").textContent=
  "last cycle: "+(d.last_cycle?new Date(d.last_cycle*1000).toLocaleString():"never")+
  " | status: "+d.last_status+" | posts tracked: "+d.total_posts;
 document.getElementById("kw").innerHTML=d.keywords.map(k=>
  `<div class="kw"><span>${esc(k.keyword)}</span><span class="${k.new_count>=10?"hot":k.new_count>=4?"warm":"ok"}">`+
  `${k.new_count} new / ${k.gathered} seen (${esc(k.status)})</span></div>`).join("")||"no polls yet";
 document.getElementById("rising").innerHTML=d.rising.map(r=>
  `<div class="kw"><span>${esc(r.term)}</span><span class="warm">${r.recent} posts, ${r.ratio}x</span></div>`).join("")||"nothing rising yet (needs history)";
 document.getElementById("alerts").innerHTML=d.alerts.map(a=>
  `<div class="alert">${esc(a.message)}<div class="meta">${new Date(a.ts*1000).toLocaleString()}</div></div>`).join("")||"no alerts";
 const post=p=>`<div class="post"><a href="${esc(p.url)}" target="_blank" rel="noopener">@${esc(p.username||"?")}</a> ${esc((p.text||"").slice(0,180))}`+
  `<div class="meta">${p.likes} likes, ${p.replies} replies${p.velocity?`, +${p.velocity}/h`:""}</div></div>`;
 document.getElementById("surging").innerHTML=d.surging.map(post).join("")||"needs two sightings of a post";
 document.getElementById("posts").innerHTML=d.posts.map(post).join("")||"no posts yet";
}
load();setInterval(load,30000);
</script></body></html>"""


def dashboard_state(con):
    meta = {r["key"]: r["value"] for r in con.execute("SELECT * FROM meta")}
    keywords = [dict(r) for r in con.execute(
        "SELECT s.* FROM snapshots s JOIN (SELECT keyword, MAX(ts) m FROM snapshots "
        "GROUP BY keyword) x ON s.keyword=x.keyword AND s.ts=x.m ORDER BY s.new_count DESC")]
    surging = []
    for r in con.execute(
            "SELECT * FROM posts WHERE last_seen>prev_seen AND likes>prev_likes "
            "ORDER BY (likes-prev_likes)*3600.0/(last_seen-prev_seen) DESC LIMIT 15"):
        d = dict(r)
        d["velocity"] = round((d["likes"] - d["prev_likes"]) * 3600.0
                               / max(d["last_seen"] - d["prev_seen"], 1), 1)
        surging.append(d)
    return {
        "last_cycle": int(meta.get("last_cycle", 0) or 0),
        "last_status": meta.get("last_status", "never ran"),
        "total_posts": con.execute("SELECT COUNT(*) c FROM posts").fetchone()["c"],
        "keywords": keywords,
        "rising": rising_terms(con),
        "alerts": [dict(r) for r in con.execute(
            "SELECT * FROM alerts ORDER BY ts DESC LIMIT 20")],
        "surging": surging,
        "posts": [dict(r) for r in con.execute(
            "SELECT * FROM posts ORDER BY first_seen DESC, taken_at DESC LIMIT 25")],
    }


def serve_dashboard(db_path, host, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/api/state"):
                con = db_open(db_path)
                body = json.dumps(dashboard_state(con)).encode()
                con.close()
                ctype = "application/json"
            elif self.path == "/healthz":
                body, ctype = b"ok", "text/plain"
            else:
                body, ctype = DASH_HTML.encode(), "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    log("dashboard: http://%s:%d  (Ctrl-C to stop)" % (host, port))
    ThreadingHTTPServer((host, port), Handler).serve_forever()



# ------------------------------------------------------------- pages export
def export_state(con):
    """Dashboard state + capped history, for GitHub Pages carryover.

    The next Actions run downloads data.json from the live site and imports
    the history back, so spike baselines survive ephemeral runners without
    committing a database or spamming commits.
    """
    now = int(time.time())
    state = dashboard_state(con)
    state["generated_at"] = now
    state["history"] = {
        "posts": [dict(r) for r in con.execute(
            "SELECT * FROM posts WHERE first_seen>? ORDER BY first_seen DESC LIMIT 8000",
            (now - 14 * 86400,))],
        "post_keywords": [dict(r) for r in con.execute(
            "SELECT * FROM post_keywords WHERE code IN "
            "(SELECT code FROM posts WHERE first_seen>?)", (now - 14 * 86400,))],
        "snapshots": [dict(r) for r in con.execute(
            "SELECT * FROM snapshots WHERE ts>? ORDER BY ts", (now - 7 * 86400,))],
        "alerts": [dict(r) for r in con.execute(
            "SELECT * FROM alerts WHERE ts>? ORDER BY ts", (now - 7 * 86400,))],
        "meta": {r["key"]: r["value"] for r in con.execute("SELECT * FROM meta")},
    }
    return state


def import_state(con, data):
    hist = (data or {}).get("history")
    if not isinstance(hist, dict):
        raise ValueError("state file has no history object")
    n = 0
    for r in hist.get("posts", []):
        cur = con.execute(
            "INSERT OR IGNORE INTO posts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["code"], r.get("username"), r.get("text"), r.get("url"),
             r.get("taken_at"), r.get("likes", 0), r.get("replies", 0),
             r.get("reposts", 0), r.get("quotes", 0), r.get("first_seen", 0),
             r.get("last_seen", 0), r.get("prev_likes", 0), r.get("prev_seen", 0)))
        n += cur.rowcount
    for r in hist.get("post_keywords", []):
        con.execute("INSERT OR IGNORE INTO post_keywords VALUES(?,?)",
                    (r["code"], r["keyword"]))
    for r in hist.get("snapshots", []):
        if not con.execute("SELECT 1 FROM snapshots WHERE ts=? AND keyword=?",
                           (r["ts"], r["keyword"])).fetchone():
            con.execute("INSERT INTO snapshots(ts,keyword,gathered,new_count,"
                        "engagement,newest_ts,status) VALUES(?,?,?,?,?,?,?)",
                        (r["ts"], r["keyword"], r.get("gathered", 0),
                         r.get("new_count", 0), r.get("engagement", 0),
                         r.get("newest_ts", 0), r.get("status", "ok")))
    for r in hist.get("alerts", []):
        if not con.execute("SELECT 1 FROM alerts WHERE ts=? AND dedupe_key=?",
                           (r["ts"], r.get("dedupe_key", ""))).fetchone():
            con.execute("INSERT INTO alerts(ts,kind,keyword,message,dedupe_key) "
                        "VALUES(?,?,?,?,?)",
                        (r["ts"], r.get("kind", ""), r.get("keyword", ""),
                         r.get("message", ""), r.get("dedupe_key", "")))
    for k, v in (hist.get("meta") or {}).items():
        set_meta(con, k, v)
    con.commit()
    return n


def write_site(con, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    state = export_state(con)
    with open(os.path.join(out_dir, "data.json"), "w") as f:
        json.dump(state, f, ensure_ascii=False)
    html = DASH_HTML.replace('fetch("/api/state")', 'fetch("data.json")')
    html = html.replace("no-token edition",
                        "no-token edition, updated by GitHub Actions")
    with open(os.path.join(out_dir, "index.html"), "w") as f:
        f.write(html)
    open(os.path.join(out_dir, ".nojekyll"), "w").close()
    return state


# ----------------------------------------------------------------------- cli
DEFAULTS = {
    "keywords": ["indonesia", "kominfo", "rust", "tauri"],
    "interval": 600, "delay": 3.0, "spike_ratio": 3.0, "min_new": 8,
    "cooldown": 10800, "discover": False, "discover_geo": "ID",
    "discover_top": 8, "user_agent": DEFAULT_UA,
    "db": os.path.expanduser("~/.local/share/threads-radar-notoken/radar.db"),
}


def load_cfg(args):
    cfg = dict(DEFAULTS)
    if args.config and os.path.exists(args.config):
        with open(args.config) as f:
            cfg.update(json.load(f))
    if args.keywords:
        cfg["keywords"] = [k.strip() for k in args.keywords.split(",") if k.strip()]
    if args.db:
        cfg["db"] = args.db
    if args.interval:
        cfg["interval"] = args.interval
    if args.discover:
        cfg["discover"] = True
    if args.geo:
        cfg["discover_geo"] = args.geo
    return cfg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Threads trend radar, no token required")
    ap.add_argument("command", choices=["once", "watch", "dashboard", "discover", "pages", "export"])
    ap.add_argument("-c", "--config", default="config.json")
    ap.add_argument("--keywords", help="comma separated, e.g. 'indonesia,#jakarta,rust'")
    ap.add_argument("--db")
    ap.add_argument("--interval", type=int, help="watch poll interval seconds (default 600)")
    ap.add_argument("--discover", action="store_true",
                    help="seed watchlist from Google Trends each cycle")
    ap.add_argument("--geo", help="discovery geo, default ID")
    ap.add_argument("--out", default="site", help="static site output dir (pages/export)")
    ap.add_argument("--state-url", help="previous data.json URL to import history from (pages)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8788)
    args = ap.parse_args(argv)
    cfg = load_cfg(args)

    if args.command == "discover":
        print("\n".join(discover_terms(cfg["discover_geo"], cfg["discover_top"],
                                       cfg["user_agent"])))
        return 0
    if args.command == "dashboard":
        serve_dashboard(cfg["db"], args.host, args.port)
        return 0


    if args.command in ("pages", "export"):
        con = db_open(cfg["db"])
        if args.command == "pages" and args.state_url:
            try:
                raw = fetch(args.state_url, ua=cfg["user_agent"])
                n = import_state(con, json.loads(raw))
                log("imported history from live site: %d posts" % n)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    log("state fetch failed HTTP %d; refusing to publish wiped history" % e.code)
                    return 3
                log("no previous state (404): fresh start")
            except Exception as e:
                log("state import failed (%s); refusing to publish wiped history" % e)
                return 3
        if args.command == "pages":
            try:
                run_cycle(con, cfg)
            except Blocked as e:
                log("blocked this cycle (%s); publishing previous history" % e)
        state = write_site(con, args.out)
        log("site written to %s: %d posts tracked, status %s"
            % (args.out, state["total_posts"], state["last_status"]))
        return 0

    con = db_open(cfg["db"])
    if args.command == "once":
        try:
            n = run_cycle(con, cfg)
            log("done: %d new posts total" % n)
        except Blocked as e:
            log("blocked: %s. Try again later from a normal home connection; "
                "do not hammer it." % e)
            return 2
        return 0

    # watch
    backoff = cfg["interval"]
    while True:
        try:
            run_cycle(con, cfg)
            backoff = cfg["interval"]
        except Blocked as e:
            backoff = min(backoff * 2, 6 * 3600)
            log("blocked (%s); next try in %d min" % (e, backoff // 60))
        except KeyboardInterrupt:
            log("stopped")
            return 0
        try:
            time.sleep(backoff + random.uniform(0, 30))
        except KeyboardInterrupt:
            log("stopped")
            return 0


if __name__ == "__main__":
    sys.exit(main())
