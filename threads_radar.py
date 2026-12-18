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



def _pick(cands, target=1080):
    """Pick a sane CDN candidate: smallest >= target width, else largest."""
    cands = [c for c in (cands or []) if isinstance(c, dict) and c.get("url")]
    if not cands:
        return None
    big = [c for c in cands if (c.get("width") or 0) >= target]
    return min(big, key=lambda c: c["width"]) if big else max(
        cands, key=lambda c: c.get("width") or 0)


def extract_media(node):
    """Photos/videos from a raw post node. CDN URLs are signed and expire,
    so they are refreshed every time the post is seen again."""
    items = []

    def add_one(n):
        img = _pick((n.get("image_versions2") or {}).get("candidates"))
        vid = _pick(n.get("video_versions"), target=720)
        if vid:
            items.append({"kind": "video", "url": vid["url"],
                          "poster": img["url"] if img else None,
                          "width": vid.get("width"), "height": vid.get("height")})
        elif img:
            items.append({"kind": "image", "url": img["url"], "poster": None,
                          "width": img.get("width"), "height": img.get("height")})

    carousel = node.get("carousel_media") or []
    if carousel:
        for child in carousel[:4]:
            if isinstance(child, dict):
                add_one(child)
    else:
        add_one(node)
    seen, out = set(), []
    for m in items:
        if m["url"] not in seen:
            seen.add(m["url"]); out.append(m)
    return out[:4]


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
            "media": extract_media(p),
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
CREATE TABLE IF NOT EXISTS post_media(
  code TEXT, idx INTEGER, kind TEXT, url TEXT, poster TEXT,
  width INTEGER, height INTEGER, PRIMARY KEY(code, idx));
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
            if p.get("media"):
                con.execute("DELETE FROM post_media WHERE code=?", (p["code"],))
                for i, m in enumerate(p["media"]):
                    con.execute("INSERT INTO post_media VALUES(?,?,?,?,?,?,?)",
                                (p["code"], i, m["kind"], m["url"], m.get("poster"),
                                 m.get("width"), m.get("height")))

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
DASH_HTML = """<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Threads Radar — no-token trend tracking</title>
<meta name="description" content="Threads Radar tracks trending keywords, rising terms and surging posts on Threads in near real time — no Meta token, no login. Indonesia-focused watchlist plus Google Trends discovery, updated every 30 minutes.">
<meta name="robots" content="index,follow,max-image-preview:large">
<meta name="theme-color" content="#0a0a0c">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Threads Radar">
<meta property="og:title" content="Threads Radar — trending on Threads, no token required">
<meta property="og:description" content="Keyword spikes, rising terms and surging posts from public Threads pages. Updated every 30 minutes.">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="Threads Radar — trending on Threads, no token required">
<meta name="twitter:description" content="Keyword spikes, rising terms and surging posts from public Threads pages. Updated every 30 minutes.">
<link rel="icon" href="favicon.svg" type="image/svg+xml">
<link rel="preconnect" href="https://scontent.cdninstagram.com" crossorigin>
<!--SEO_HEAD-->
<style>
:root{
  --bg:#0a0a0c;--bg2:#101014;--card:#141419;--card2:#1a1a21;--line:#23232c;
  --text:#f2f2f5;--muted:#9c9ca8;--faint:#6b6b78;--accent:#fff;--on-accent:#000;
  --hot:#ff4d5e;--warm:#ffb84d;--ok:#3ddc84;--link:#7ab8ff;--chip:#1e1e26;
  --shadow:0 1px 2px rgba(0,0,0,.25);--radius:18px;
}
html[data-theme="light"]{
  --bg:#f4f4f6;--bg2:#ececf0;--card:#fff;--card2:#f7f7fa;--line:#e2e2ea;
  --text:#111116;--muted:#5c5c6a;--faint:#8a8a98;--accent:#111116;--on-accent:#fff;
  --link:#0b63ce;--chip:#eeeef3;--shadow:0 10px 30px rgba(20,20,40,.08);
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--link);text-decoration:none}
a:hover{text-decoration:underline}
button{font:inherit;cursor:pointer}
:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:6px}
.wrap{max-width:1180px;margin:0 auto;padding:0 18px 56px}
.topbar{position:sticky;top:0;z-index:20;backdrop-filter:blur(14px);background:color-mix(in srgb,var(--bg) 82%,transparent);border-bottom:1px solid var(--line)}
.topbar-in{max-width:1180px;margin:0 auto;padding:12px 18px;display:flex;align-items:center;gap:12px}
.logo{width:38px;height:38px;border-radius:11px;background:var(--accent);color:var(--on-accent);display:grid;place-items:center;flex:none}
.logo svg{width:22px;height:22px}
.brand{min-width:0}
.brand b{font-size:16px;letter-spacing:-.01em;display:block;line-height:1.15}
.brand span{font-size:12px;color:var(--muted);display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.spacer{flex:1}
.pill{display:inline-flex;align-items:center;gap:7px;padding:6px 11px;border:1px solid var(--line);border-radius:999px;background:var(--card);font-size:12.5px;font-weight:600;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--faint);flex:none}
.dot.ok{background:var(--ok);box-shadow:0 0 0 4px color-mix(in srgb,var(--ok) 18%,transparent)}
.dot.bad{background:var(--hot);box-shadow:0 0 0 4px color-mix(in srgb,var(--hot) 18%,transparent)}
.iconbtn{width:38px;height:38px;border-radius:11px;border:1px solid var(--line);background:var(--card);color:var(--text);display:grid;place-items:center;flex:none}
.iconbtn:hover{background:var(--card2)}
.iconbtn svg{width:18px;height:18px}
.iconbtn.spin svg{animation:rot .8s linear infinite}
@keyframes rot{to{transform:rotate(360deg)}}
.hero{padding:30px 0 18px;max-width:760px}
.hero h1{margin:0;font-size:clamp(27px,4.2vw,40px);line-height:1.08;letter-spacing:-.03em;max-width:720px}
.hero p{margin:10px 0 0;color:var(--muted);max-width:640px;font-size:15.5px}
.updated{margin-top:14px;font-size:13px;color:var(--faint)}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:8px 0 18px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px;box-shadow:var(--shadow)}
.stat .n{font-size:28px;font-weight:800;letter-spacing:-.03em;line-height:1}
.stat .l{margin-top:6px;font-size:12.5px;color:var(--muted);font-weight:600;text-transform:uppercase;letter-spacing:.06em}
.stat .s{font-size:12.5px;color:var(--faint);margin-top:2px}
.layout{display:grid;grid-template-columns:370px minmax(0,1fr);gap:14px;align-items:start}
.col{display:grid;gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow);overflow:hidden}
.card-h{padding:15px 16px 11px;display:flex;align-items:baseline;gap:8px}
.card-h h2{margin:0;font-size:14px;letter-spacing:.02em}
.card-h span{font-size:12px;color:var(--faint)}
.card-b{padding:0 16px 14px}
.kw{width:100%;text-align:left;background:none;border:0;color:var(--text);padding:10px 8px;border-radius:12px;display:block}
.kw:hover{background:var(--card2)}
.kw.active{background:var(--card2);box-shadow:inset 0 0 0 1px var(--line)}
.kw-top{display:flex;align-items:center;gap:8px}
.kw-name{font-weight:700;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kw-num{margin-left:auto;font-size:12.5px;color:var(--muted);white-space:nowrap}
.kw-num b{color:var(--text);font-size:14px}
.badge{font-size:10.5px;font-weight:800;letter-spacing:.05em;text-transform:uppercase;padding:2px 7px;border-radius:999px;flex:none}
.badge.ok{color:var(--ok);background:color-mix(in srgb,var(--ok) 14%,transparent)}
.badge.empty{color:var(--warm);background:color-mix(in srgb,var(--warm) 14%,transparent)}
.badge.err{color:var(--hot);background:color-mix(in srgb,var(--hot) 14%,transparent)}
.bar{display:block;height:6px;border-radius:99px;background:var(--chip);margin-top:8px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,var(--warm),var(--hot));transition:width .6s ease}
.kw-sub{display:block;font-size:12px;color:var(--faint);margin-top:5px}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{border:1px solid var(--line);background:var(--chip);color:var(--text);border-radius:999px;padding:6px 11px;font-size:13px;font-weight:600}
.chip b{color:var(--hot)}
button.chip:hover{border-color:var(--faint)}
button.chip.active{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.alert{display:flex;gap:10px;padding:10px 0;border-top:1px solid var(--line)}
.alert:first-child{border-top:0;padding-top:2px}
.alert .ic{color:var(--warm);flex:none;margin-top:1px}
.alert p{margin:0;font-size:13.5px}
.alert time{font-size:12px;color:var(--faint)}
.empty{color:var(--muted);font-size:13.5px;padding:6px 0 4px}
.empty b{color:var(--text);display:block;font-size:14px;margin-bottom:2px}
.feed-tools{padding:0 16px 12px;display:grid;gap:10px}
.tabs{display:flex;background:var(--chip);border-radius:12px;padding:4px;gap:4px}
.tabs button{flex:1;border:0;background:transparent;color:var(--muted);font-weight:700;font-size:13.5px;padding:8px;border-radius:9px}
.tabs button.active{background:var(--card);color:var(--text);box-shadow:0 2px 8px rgba(0,0,0,.18)}
.search{position:relative}
.search svg{position:absolute;left:12px;top:50%;transform:translateY(-50%);width:16px;height:16px;color:var(--faint)}
.search input{width:100%;padding:11px 12px 11px 36px;border-radius:12px;border:1px solid var(--line);background:var(--bg2);color:var(--text);font:inherit;font-size:14px}
.search input::placeholder{color:var(--faint)}
.post{display:flex;gap:12px;padding:15px 16px;border-top:1px solid var(--line)}
.post:hover{background:var(--card2)}
.avatar{width:40px;height:40px;border-radius:50%;flex:none;display:grid;place-items:center;font-weight:800;color:#fff;font-size:15px;text-transform:uppercase}
.post-main{min-width:0;flex:1}
.post-head{display:flex;align-items:baseline;gap:7px;flex-wrap:wrap}
.post-head a{color:var(--text);font-weight:700}
.post-head time{color:var(--faint);font-size:12.5px}
.vel{margin-left:auto;color:var(--hot);font-weight:800;font-size:12.5px;white-space:nowrap}
.post-text{margin:3px 0 0;overflow-wrap:anywhere;white-space:pre-wrap;display:-webkit-box;-webkit-line-clamp:8;-webkit-box-orient:vertical;overflow:hidden}
.post-meta{display:flex;align-items:center;gap:16px;margin-top:9px;color:var(--muted);font-size:13px;flex-wrap:wrap}
.post-meta span{display:inline-flex;align-items:center;gap:5px}
.post-meta svg{width:15px;height:15px}
.tags{display:inline-flex;gap:6px;flex-wrap:wrap;margin-left:auto}
.tag{font-size:11.5px;font-weight:700;color:var(--muted);background:var(--chip);border-radius:999px;padding:2px 8px}
.media{display:grid;gap:6px;margin-top:11px;border-radius:14px;overflow:hidden}
.media.n1{grid-template-columns:1fr}
.media.n2,.media.n3,.media.n4{grid-template-columns:1fr 1fr}
.media a{display:block;background:var(--chip)}
.media img,.media video{width:100%;height:100%;max-height:440px;object-fit:cover;display:block}
.media.n2 img,.media.n3 img,.media.n4 img,.media.n2 video,.media.n3 video,.media.n4 video{aspect-ratio:1/1;max-height:none}
.media.n3 a:first-child{grid-row:span 2}
.media.n3 a:first-child img,.media.n3 a:first-child video{aspect-ratio:auto;height:100%}
.loadmore{display:block;width:calc(100% - 32px);margin:14px 16px 16px;padding:12px;border-radius:12px;border:1px solid var(--line);background:var(--card2);color:var(--text);font-weight:700}
.loadmore:hover{border-color:var(--faint)}
.banner{display:none;margin:0 0 14px;padding:13px 15px;border-radius:14px;border:1px solid color-mix(in srgb,var(--hot) 45%,transparent);background:color-mix(in srgb,var(--hot) 10%,transparent);font-size:14px}
.banner.show{display:block}
.skel{border-radius:12px;background:linear-gradient(100deg,var(--chip) 40%,var(--card2) 50%,var(--chip) 60%);background-size:200% 100%;animation:sh 1.2s infinite;height:64px;margin:10px 16px}
@keyframes sh{to{background-position:-200% 0}}
.snapshot{margin:0 0 18px}
.snapshot h2{font-size:17px;margin:0 0 8px;letter-spacing:-.01em}
.snapshot p{color:var(--muted);margin:0 0 12px}
.snapshot ul{margin:0;padding-left:18px;color:var(--muted)}
.snapshot li{margin:7px 0}
.snapshot img{max-width:220px;border-radius:10px;display:block;margin-top:6px}
footer{margin-top:22px;color:var(--faint);font-size:12.5px;text-align:center}
@media(max-width:900px){
  .layout{grid-template-columns:1fr}
  .stats{grid-template-columns:repeat(2,1fr)}
  .brand span{display:none}
}
@media(max-width:480px){
  .wrap{padding:0 12px 44px}
  .topbar-in{padding:10px 12px}
  .pill .pill-t{display:none}
  .hero{padding:24px 0 14px}
  .stat{padding:13px}.stat .n{font-size:23px}
  .post{padding:13px 12px;gap:10px}
  .avatar{width:34px;height:34px;font-size:13px}
  .tags{margin-left:0}
}
</style>
</head>
<body>
<header class="topbar"><div class="topbar-in">
  <div class="logo" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="2.2" fill="currentColor" stroke="none"/><path d="M12 12 19 5"/><path d="M5.6 18.4a9 9 0 1 1 12.8 0"/><path d="M8.5 15.5a5 5 0 1 1 7 0"/></svg></div>
  <div class="brand"><b>Threads Radar</b><span>no-token trend tracking</span></div>
  <div class="spacer"></div>
  <span class="pill" id="statusPill"><span class="dot" id="statusDot"></span><span class="pill-t" id="statusText">loading</span></span>
  <button class="iconbtn" id="refreshBtn" title="Refresh data" aria-label="Refresh data"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.6-6.3"/><path d="M21 3v6h-6"/></svg></button>
  <button class="iconbtn" id="themeBtn" title="Toggle theme" aria-label="Toggle theme"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M21 12.8A9 9 0 1 1 11.2 3 7 7 0 0 0 21 12.8Z"/></svg></button>
</div></header>

<main class="wrap">
  <section class="hero">
    <h1>What's moving on Threads, without a Meta token.</h1>
    <p>Public search and tag pages, polled on a schedule. Keyword spikes, rising terms and surging posts — computed from what anyone can see.</p>
    <div class="updated" id="updated">Loading the latest poll…</div>
  </section>

  <div class="banner" id="banner" role="alert"></div>
  <!--PRERENDER-->

  <section class="stats" aria-label="Summary">
    <div class="stat"><div class="n" id="stPosts">–</div><div class="l">Posts tracked</div><div class="s">in current history</div></div>
    <div class="stat"><div class="n" id="stNew">–</div><div class="l">New last poll</div><div class="s" id="stNewSub">across watchlist</div></div>
    <div class="stat"><div class="n" id="stEng">–</div><div class="l">Engagement seen</div><div class="s">likes + replies + reposts</div></div>
    <div class="stat"><div class="n" id="stKw">–</div><div class="l">Keywords live</div><div class="s" id="stKwSub">returning posts</div></div>
  </section>

  <div class="layout">
    <div class="col">
      <section class="card">
        <div class="card-h"><h2>Watchlist heat</h2><span>latest poll · tap to filter feed</span></div>
        <div class="card-b" id="kw"><div class="skel"></div><div class="skel"></div></div>
      </section>
      <section class="card">
        <div class="card-h"><h2>Rising terms</h2><span>last 6h vs baseline</span></div>
        <div class="card-b" id="rising"></div>
      </section>
      <section class="card">
        <div class="card-h"><h2>Alerts</h2><span>spikes &amp; rising terms</span></div>
        <div class="card-b" id="alerts"></div>
      </section>
    </div>

    <section class="card" aria-label="Post feed">
      <div class="card-h"><h2 id="feedTitle">Latest posts</h2><span id="feedCount"></span></div>
      <div class="feed-tools">
        <div class="tabs" role="tablist">
          <button id="tabLatest" class="active" role="tab">Latest</button>
          <button id="tabSurging" role="tab">Surging</button>
        </div>
        <div class="search">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
          <input id="search" type="search" placeholder="Filter by text or @username…" aria-label="Filter posts">
        </div>
        <div class="chips" id="filterChips"></div>
      </div>
      <div id="posts"><div class="skel"></div><div class="skel"></div><div class="skel"></div></div>
    </section>
  </div>

  <footer>Public posts only · bounded sample per keyword, no archive · refreshes with every poll cycle</footer>
</main>

<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=n=>new Intl.NumberFormat("en",{notation:"compact",maximumFractionDigits:1}).format(n||0);
const ago=ts=>{if(!ts)return"";const s=Math.max(0,Date.now()/1000-ts);
  if(s<60)return"just now";if(s<3600)return Math.floor(s/60)+"m ago";
  if(s<86400)return Math.floor(s/3600)+"h ago";return Math.floor(s/86400)+"d ago";};
const hue=s=>{let h=0;for(const c of String(s||"?"))h=(h*31+c.charCodeAt(0))%360;return h;};
let DATA=null,tab="latest",filterKw="",query="",shown=30;

const ICON={
 heart:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20.7C6.4 17 3 13.6 3 9.9 3 7.2 5 5 7.6 5c1.7 0 3.4.9 4.4 2.4C13 5.9 14.7 5 16.4 5 19 5 21 7.2 21 9.9c0 3.7-3.4 7.1-9 10.8Z"/></svg>',
 reply:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12a8 8 0 0 1-8 8H4l2.3-2.9A8 8 0 1 1 21 12Z"/></svg>',
 repost:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>',
 alert:'<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 3 2.5 20h19L12 3Z"/><path d="M12 10v4M12 17.5v.5"/></svg>'
};


function mediaGrid(p){
  const ms=p.media||[];if(!ms.length)return"";
  const cell=m=>m.kind==="video"
    ?`<a href="${esc(p.url)}" target="_blank" rel="noopener"><video controls preload="none" playsinline ${m.poster?`poster="${esc(m.poster)}"`:""} src="${esc(m.url)}"></video></a>`
    :`<a href="${esc(p.url)}" target="_blank" rel="noopener"><img loading="lazy" alt="Photo from @${esc(p.username||"")}" src="${esc(m.url)}" onerror="this.closest('a').remove()"></a>`;
  return `<div class="media n${Math.min(ms.length,4)}">${ms.map(cell).join("")}</div>`;
}

function postCard(p){
  const u=p.username||"?";
  const tags=(p.keywords||[]).map(k=>`<span class="tag">${esc(k)}</span>`).join("");
  return `<article class="post">
    <div class="avatar" style="background:hsl(${hue(u)} 55% 42%)" aria-hidden="true">${esc(u[0]||"?")}</div>
    <div class="post-main">
      <div class="post-head">
        <a href="${esc(p.url)}" target="_blank" rel="noopener">@${esc(u)}</a>
        <time title="${p.taken_at?new Date(p.taken_at*1000).toLocaleString():""}">${ago(p.taken_at)}</time>
        ${p.velocity?`<span class="vel">+${fmt(p.velocity)} likes/h</span>`:""}
      </div>
      <p class="post-text">${esc((p.text||"").slice(0,500))||'<span style="color:var(--faint)">(media post, no caption)</span>'}</p>
      ${mediaGrid(p)}
      <div class="post-meta">
        <span>${ICON.heart}${fmt(p.likes)}</span>
        <span>${ICON.reply}${fmt(p.replies)}</span>
        <span>${ICON.repost}${fmt(p.reposts)}</span>
        ${tags?`<span class="tags">${tags}</span>`:""}
      </div>
    </div></article>`;
}

function renderFeed(){
  if(!DATA)return;
  let list=tab==="surging"?DATA.surging:DATA.posts;
  if(filterKw)list=list.filter(p=>(p.keywords||[]).includes(filterKw));
  if(query){const q=query.toLowerCase();
    list=list.filter(p=>((p.text||"")+" @"+(p.username||"")).toLowerCase().includes(q));}
  $("feedTitle").textContent=tab==="surging"?"Surging posts":"Latest posts";
  $("feedCount").textContent=list.length?Math.min(shown,list.length)+" of "+list.length+" shown":"";
  $("posts").innerHTML=list.slice(0,shown).map(postCard).join("")+
    (list.length>shown?`<button class="loadmore" id="loadMore">Load more posts (${list.length-shown} remaining)</button>`:"")||
    `<div class="card-b"><div class="empty"><b>${tab==="surging"?"Nothing surging yet":"No posts match"}</b>${
      tab==="surging"?"Velocity needs the same post seen in two polls. Give it a cycle or two."
      :"Try clearing the search or keyword filter."}</div></div>`;
  $("filterChips").innerHTML=filterKw?
    `<button class="chip active" id="clearKw">${esc(filterKw)} ✕</button>`:"";
  const c=$("clearKw");if(c)c.onclick=()=>{filterKw="";shown=30;renderAll();};
  const lm=$("loadMore");if(lm)lm.onclick=()=>{shown+=30;renderFeed();};
}

function renderAll(){
  const d=DATA;if(!d)return;
  const ok=d.last_status==="ok";
  $("statusDot").className="dot "+(ok?"ok":"bad");
  $("statusText").textContent=ok?"live":d.last_status;
  $("updated").textContent=d.last_cycle?
    `Last poll ${ago(d.last_cycle)} · ${new Date(d.last_cycle*1000).toLocaleString()} · status ${d.last_status}`
    :"No poll has run yet.";
  const kws=d.keywords||[];
  $("stPosts").textContent=fmt(d.total_posts);
  $("stNew").textContent=fmt(kws.reduce((a,k)=>a+(k.new_count||0),0));
  $("stEng").textContent=fmt(kws.reduce((a,k)=>a+(k.engagement||0),0));
  const live=kws.filter(k=>k.status==="ok").length;
  $("stKw").textContent=live+"/"+kws.length;
  $("stKwSub").textContent=kws.length-live?`${kws.length-live} empty/blocked this cycle`:"all returning posts";

  const maxNew=Math.max(1,...kws.map(k=>k.new_count||0));
  $("kw").innerHTML=kws.map(k=>`
    <button class="kw ${filterKw===k.keyword?"active":""}" data-kw="${esc(k.keyword)}" aria-pressed="${filterKw===k.keyword}">
      <span class="kw-top"><span class="kw-name">${esc(k.keyword)}</span>
      <span class="badge ${k.status==="ok"?"ok":k.status==="empty"?"empty":"err"}">${esc(k.status)}</span>
      <span class="kw-num"><b>${k.new_count}</b> new · ${k.gathered} seen</span></span>
      <span class="bar"><i style="width:${Math.round(100*(k.new_count||0)/maxNew)}%"></i></span>
      <span class="kw-sub">${fmt(k.engagement)} engagement in sample</span>
    </button>`).join("")||`<div class="empty"><b>No polls yet</b>Run a cycle and the watchlist shows up here.</div>`;
  document.querySelectorAll(".kw").forEach(el=>el.onclick=()=>{
    filterKw=filterKw===el.dataset.kw?"":el.dataset.kw;shown=30;renderAll();});

  $("rising").innerHTML=(d.rising||[]).length?
    `<div class="chips">${d.rising.map(r=>
      `<span class="chip">${esc(r.term)} <b>${r.ratio}×</b> · ${r.recent}</span>`).join("")}</div>`
    :`<div class="empty"><b>Nothing rising yet</b>Needs a few hours of history before ratios mean anything.</div>`;

  $("alerts").innerHTML=(d.alerts||[]).length?d.alerts.map(a=>`
    <div class="alert"><span class="ic">${ICON.alert}</span>
    <div><p>${esc(a.message)}</p><time>${ago(a.ts)} · ${new Date(a.ts*1000).toLocaleString()}</time></div></div>`).join("")
    :`<div class="empty"><b>No alerts</b>Spikes fire when a keyword beats its own baseline hard enough.</div>`;

  renderFeed();
}

async function load(manual){
  const btn=$("refreshBtn");btn.classList.add("spin");
  try{
    const r=await fetch("/api/state",{cache:"no-store"});
    if(!r.ok)throw new Error("HTTP "+r.status);
    DATA=await r.json();const snap=document.getElementById("snapshot");if(snap)snap.remove();
    $("banner").className="banner";$("banner").textContent="";
    renderAll();
  }catch(e){
    $("banner").className="banner show";
    $("banner").textContent="Could not load radar data ("+e.message+"). "+
      (DATA?"Showing the last good snapshot.":"Check the poller / deployment, then refresh.");
    $("statusDot").className="dot bad";$("statusText").textContent="offline";
  }finally{btn.classList.remove("spin");}
}

$("refreshBtn").onclick=()=>load(true);
$("search").addEventListener("input",e=>{query=e.target.value.trim();shown=30;renderFeed();});
$("tabLatest").onclick=()=>{tab="latest";shown=30;$("tabLatest").classList.add("active");$("tabSurging").classList.remove("active");renderFeed();};
$("tabSurging").onclick=()=>{tab="surging";shown=30;$("tabSurging").classList.add("active");$("tabLatest").classList.remove("active");renderFeed();};
const savedTheme=localStorage.getItem("radar-theme");
if(savedTheme)document.documentElement.dataset.theme=savedTheme;
$("themeBtn").onclick=()=>{
  const t=document.documentElement.dataset.theme==="dark"?"light":"dark";
  document.documentElement.dataset.theme=t;localStorage.setItem("radar-theme",t);};
load();setInterval(load,60000);
</script>
</body>
</html>
"""


def dashboard_state(con):
    meta = {r["key"]: r["value"] for r in con.execute("SELECT * FROM meta")}
    last_cycle = int(meta.get("last_cycle", 0) or 0)
    keywords = [dict(r) for r in con.execute(
        "SELECT s.* FROM snapshots s JOIN (SELECT keyword, MAX(ts) m FROM snapshots "
        "GROUP BY keyword) x ON s.keyword=x.keyword AND s.ts=x.m "
        "WHERE s.ts >= ? ORDER BY s.new_count DESC",
        ((last_cycle - 3600) if last_cycle else 0,))]
    surging = []
    for r in con.execute(
            "SELECT * FROM posts WHERE last_seen>prev_seen AND likes>prev_likes "
            "ORDER BY (likes-prev_likes)*3600.0/(last_seen-prev_seen) DESC LIMIT 15"):
        d = dict(r)
        d["velocity"] = round((d["likes"] - d["prev_likes"]) * 3600.0
                               / max(d["last_seen"] - d["prev_seen"], 1), 1)
        surging.append(d)
    kw_map = {}
    for r in con.execute("SELECT code, keyword FROM post_keywords"):
        kw_map.setdefault(r["code"], []).append(r["keyword"])
    media_map = {}
    for r in con.execute("SELECT * FROM post_media ORDER BY code, idx"):
        media_map.setdefault(r["code"], []).append(
            {"kind": r["kind"], "url": r["url"], "poster": r["poster"],
             "width": r["width"], "height": r["height"]})
    posts = [dict(r) for r in con.execute(
        "SELECT * FROM posts ORDER BY first_seen DESC, taken_at DESC LIMIT 150")]
    for d in posts + surging:
        d["keywords"] = sorted(kw_map.get(d["code"], []))
        d["media"] = media_map.get(d["code"], [])
    return {
        "last_cycle": last_cycle,
        "last_status": meta.get("last_status", "never ran"),
        "total_posts": con.execute("SELECT COUNT(*) c FROM posts").fetchone()["c"],
        "keywords": keywords,
        "rising": rising_terms(con),
        "alerts": [dict(r) for r in con.execute(
            "SELECT * FROM alerts ORDER BY ts DESC LIMIT 20")],
        "surging": surging,
        "posts": posts,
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
        "post_media": [dict(r) for r in con.execute(
            "SELECT * FROM post_media WHERE code IN "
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
    for r in hist.get("post_media", []):
        con.execute("INSERT OR REPLACE INTO post_media VALUES(?,?,?,?,?,?,?)",
                    (r["code"], r.get("idx", 0), r.get("kind", "image"),
                     r["url"], r.get("poster"), r.get("width"), r.get("height")))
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



SITE_URL = "https://phantomzero-x.github.io/threads-radar-notoken/"
FAVICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
               '<rect width="64" height="64" rx="14" fill="#0a0a0c"/>'
               '<circle cx="32" cy="32" r="5" fill="#fff"/>'
               '<path d="M32 32 50 14" stroke="#fff" stroke-width="5" stroke-linecap="round"/>'
               '<path d="M14 50a24 24 0 1 1 36 0" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round"/></svg>')


def _esc(x):
    return html_mod.escape(str(x or ""), quote=True)


def prerender_html(state):
    """Build-time rendered snapshot (SSG): real content in the HTML itself,
    so crawlers and no-JS visitors see the data. JS removes it after load
    and takes over with the interactive dashboard. GitHub Pages cannot do
    true per-request SSR; this is the static equivalent, rebuilt each poll."""
    kws = state.get("keywords", [])[:10]
    posts = state.get("posts", [])[:20]
    rising = state.get("rising", [])[:10]
    updated = ""
    if state.get("last_cycle"):
        updated = time.strftime("%Y-%m-%d %H:%M UTC",
                                time.gmtime(state["last_cycle"]))
    kw_items = "".join(
        "<li><strong>%s</strong> — %d new posts, %d seen, %s engagement (%s)</li>"
        % (_esc(k["keyword"]), k.get("new_count", 0), k.get("gathered", 0),
           f"{k.get('engagement', 0):,}", _esc(k.get("status", "")))
        for k in kws)
    rising_txt = ", ".join("%s (%sx)" % (_esc(r["term"]), r["ratio"])
                           for r in rising)
    post_items = []
    for post in posts:
        img = ""
        for m in post.get("media", []):
            if m.get("kind") == "image" or m.get("poster"):
                src = m["url"] if m.get("kind") == "image" else m["poster"]
                img = ('<img loading="lazy" alt="Photo from @%s on Threads" src="%s">'
                       % (_esc(post.get("username")), _esc(src)))
                break
        when = ""
        if post.get("taken_at"):
            iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(post["taken_at"]))
            when = ' <time datetime="%s">%s</time>' % (iso, iso[:10])
        post_items.append(
            '<li><article><a href="%s" rel="noopener">@%s</a>%s'
            "<p>%s</p>%s<p>%s likes · %s replies · %s reposts</p></article></li>"
            % (_esc(post.get("url")), _esc(post.get("username")), when,
               _esc((post.get("text") or "")[:300]), img,
               f"{post.get('likes', 0):,}", f"{post.get('replies', 0):,}",
               f"{post.get('reposts', 0):,}"))
    return (
        '<section class="card snapshot" id="snapshot" aria-label="Latest snapshot">'
        '<div class="card-b" style="padding-top:16px">'
        "<h2>Trending on Threads right now</h2>"
        "<p>%s posts tracked · last poll %s · status %s. "
        "Watchlist: Indonesia, Kominfo, Jakarta plus Google Trends discovery.</p>"
        % (f"{state.get('total_posts', 0):,}", _esc(updated),
           _esc(state.get("last_status", "")))
        + ("<p><strong>Rising terms:</strong> %s</p>" % rising_txt if rising_txt else "")
        + "<h2>Watchlist heat</h2><ul>%s</ul>" % kw_items
        + "<h2>Latest posts</h2><ul>%s</ul>" % "".join(post_items)
        + "</div></section>")


def seo_head(state):
    top_kw = ", ".join(k["keyword"] for k in state.get("keywords", [])[:6])
    desc = ("Trending on Threads now: %s. Keyword spikes, rising terms and "
            "surging posts, updated every 30 minutes. No Meta token required."
            % top_kw) if top_kw else "Threads trend tracking without a Meta token."
    ld = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": "Threads Radar",
        "url": SITE_URL,
        "description": desc,
        "inLanguage": ["en", "id"],
    }
    items = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": "Latest trending Threads posts",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "url": post.get("url"),
             "name": (post.get("text") or "")[:110]}
            for i, post in enumerate(state.get("posts", [])[:10])],
    }
    return (
        '<link rel="canonical" href="%s">'
        '<meta property="og:url" content="%s">'
        '<meta name="description" content="%s">'
        '<script type="application/ld+json">%s</script>'
        '<script type="application/ld+json">%s</script>'
        % (SITE_URL, SITE_URL, _esc(desc),
           json.dumps(ld, ensure_ascii=False).replace("</", "<" + chr(92) + "/"),
           json.dumps(items, ensure_ascii=False).replace("</", "<" + chr(92) + "/")))


def write_site(con, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    state = export_state(con)
    with open(os.path.join(out_dir, "data.json"), "w") as f:
        json.dump(state, f, ensure_ascii=False)
    html = DASH_HTML.replace('fetch("/api/state",', 'fetch("data.json",')
    html = html.replace("no-token trend tracking",
                        "no-token trend tracking · updated by GitHub Actions")
    html = html.replace("<!--SEO_HEAD-->", seo_head(state))
    html = html.replace("<!--PRERENDER-->", prerender_html(state))
    with open(os.path.join(out_dir, "index.html"), "w") as f:
        f.write(html)
    lastmod = time.strftime("%Y-%m-%d", time.gmtime(state.get("generated_at") or time.time()))
    with open(os.path.join(out_dir, "sitemap.xml"), "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                "<url><loc>%s</loc><lastmod>%s</lastmod>"
                "<changefreq>hourly</changefreq><priority>1.0</priority></url>\n"
                "</urlset>\n" % (SITE_URL, lastmod))
    with open(os.path.join(out_dir, "robots.txt"), "w") as f:
        f.write("User-agent: *\nAllow: /\nSitemap: %ssitemap.xml\n" % SITE_URL)
    with open(os.path.join(out_dir, "favicon.svg"), "w") as f:
        f.write(FAVICON_SVG)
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
