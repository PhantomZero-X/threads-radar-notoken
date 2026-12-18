# threads-radar-notoken

Threads trend tracking with **zero Meta token, zero login, zero API key**.
Python 3.9+ stdlib only. No pip install bullshit.

## How

Polls the **public** Threads search pages (`serp_type=recent` + `default`)
and public topic-tag pages for your watchlist, parses the post JSON embedded
in those pages, dedupes by post code into SQLite, and computes:

- **Keyword spikes** — new-post rate vs the keyword's own 24h baseline
- **Rising terms** — words exploding in the last 6h vs the prior 24h
  (English + Indonesian stopwords built in)
- **Surging posts** — likes/hour velocity between sightings
- **Discovery mode** — seeds the watchlist from Google Trends RSS
  (geo `ID` by default), so it tracks what Indonesia is searching and
  checks whether Threads is actually talking about it

## Run it

```sh
cp config.example.json config.json   # edit keywords
python3 threads_radar.py once                 # one poll cycle
python3 threads_radar.py watch                # poll every 10 min forever
python3 threads_radar.py dashboard            # http://127.0.0.1:8788
python3 threads_radar.py discover --geo ID    # just print today's seed terms

# no config file needed:
python3 threads_radar.py once --keywords "indonesia,#jakarta,rust" --discover
```

Run `watch` and `dashboard` in two terminals, or as systemd user services.
State lives in `~/.local/share/threads-radar-notoken/radar.db` by default
(`--db` to change).

## The honest limits

- Public pages expose a **bounded sample** — a few dozen posts per view,
  no cursor, no archive, no private accounts. This is a radar, not a
  firehose. Busy keywords rotate slices between polls.
- Meta server-renders public post JSON for **link-preview crawlers**; a
  plain browser user-agent usually gets an empty app shell (verified live:
  0 posts vs 24 for the same keyword). The default `user_agent` therefore
  identifies as Meta's preview crawler — that's your call to keep or change
  in config, and your responsibility under Meta's terms.
- Meta may still serve a **login gate, empty shell, or 403** depending on
  your IP. The tool reports `empty`/`blocked`, backs off exponentially, and
  stops the cycle. It does **not** rotate proxies, solve CAPTCHAs, or
  borrow anyone's account — if your IP is gated, run it from a normal
  home connection or use the official-API version (`threads-trend-radar`).
- Keep the rate modest (defaults: 10 min interval, 3s+ between pages).
  Meta's terms restrict automated collection; this is for your own
  research at a sane pace, not a scraping farm.
- Spike/rising detection needs history: first cycles are warmup.

## Tests

```sh
python3 -m unittest -v
```

## GitHub Pages edition (Actions-powered)

Live dashboard: https://phantomzero-x.github.io/threads-radar-notoken/

Pages only serves static files, so `.github/workflows/pages.yml` does the
work: every 30 minutes (GitHub cron is best-effort, expect delays) Actions
imports the previous `data.json` history from the live site, polls Threads
with `pages.config.json` (watchlist + Google Trends ID discovery), and
publishes a fresh static dashboard snapshot. A 404 state file means fresh
start; any other state-fetch failure fails the build instead of wiping
history. A blocked/empty poll republishes the previous history with the
status shown. The dashboard and its data are public.

## SSR frontend (Vercel)

`web/` is a Next.js app that server-renders the dashboard per request
(`force-dynamic`), fetching the poller's published `data.json` server-side
(history stripped before it reaches the browser). SEO: dynamic metadata,
canonical/OG/Twitter, JSON-LD, `sitemap.xml`, `robots.txt`, OG image.
Deploy on Vercel with root directory `web`; set `NEXT_PUBLIC_SITE_URL` to the
assigned production domain. The GitHub Actions poller + Pages data feed stay
as the data layer.
