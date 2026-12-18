#!/usr/bin/env python3
import json
import os
import tempfile
import time
import unittest

import threads_radar as tr

POST = {
    "code": "ABC123", "pk": "12345", "taken_at": 1700000000,
    "like_count": 42, "caption": {"text": "Jakarta hujan deras banget"},
    "user": {"username": "someone"},
    "text_post_app_info": {"direct_reply_count": 3, "repost_count": 2,
                           "quote_count": 1},
}


def page_with(posts):
    payload = {"require": [[["ScheduledServerJS", {"data": {"edges": [
        {"node": {"thread_items": [{"post": p}]}} for p in posts]}}]]]}
    return ('<html><script type="application/json">%s</script></html>'
            % json.dumps(payload))


class ParserTests(unittest.TestCase):
    def test_extracts_nested_post(self):
        out = tr.parse_posts(page_with([POST]))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["code"], "ABC123")
        self.assertEqual(out[0]["username"], "someone")
        self.assertEqual(out[0]["likes"], 42)
        self.assertEqual(out[0]["replies"], 3)
        self.assertTrue(out[0]["url"].endswith("/@someone/post/ABC123"))

    def test_extracts_media(self):
        post = dict(POST, media_type=8, carousel_media=[
            {"image_versions2": {"candidates": [
                {"url": "https://cdn/small.jpg", "width": 320, "height": 320},
                {"url": "https://cdn/big.jpg", "width": 1440, "height": 1440}]}},
            {"image_versions2": {"candidates": [
                {"url": "https://cdn/poster.jpg", "width": 640, "height": 640}]},
             "video_versions": [{"url": "https://cdn/v.mp4", "width": 720, "height": 720}]},
        ])
        out = tr.parse_posts(page_with([post]))
        media = out[0]["media"]
        self.assertEqual([m["kind"] for m in media], ["image", "video"])
        self.assertEqual(media[0]["url"], "https://cdn/big.jpg")
        self.assertEqual(media[1]["poster"], "https://cdn/poster.jpg")

    def test_empty_shell_gives_nothing(self):
        self.assertEqual(tr.parse_posts("<html>Log in</html>"), [])

    def test_keyword_urls(self):
        self.assertIn("serp_type=recent", tr.keyword_urls("rust")[0])
        self.assertIn("/tag/jakarta", tr.keyword_urls("#jakarta")[0])

    def test_tokens_drop_stopwords(self):
        self.assertEqual(tr.tokens("Yang hujan di Jakarta dan banjir"),
                         ["hujan", "jakarta", "banjir"])


class CycleTests(unittest.TestCase):
    def test_cycle_stores_and_dedupes(self):
        with tempfile.TemporaryDirectory() as d:
            con = tr.db_open(os.path.join(d, "t.db"))
            cfg = dict(tr.DEFAULTS, keywords=["jakarta"], delay=0,
                       discover=False, db=os.path.join(d, "t.db"))
            orig = tr.fetch_keyword
            tr.fetch_keyword = lambda kw, c: (tr.parse_posts(page_with([POST])), "ok")
            try:
                self.assertEqual(tr.run_cycle(con, cfg), 1)   # first sighting
                self.assertEqual(tr.run_cycle(con, cfg), 0)   # deduped
            finally:
                tr.fetch_keyword = orig
            state = tr.dashboard_state(con)
            self.assertEqual(state["total_posts"], 1)
            self.assertEqual(state["keywords"][0]["keyword"], "jakarta")

    def test_rising_terms(self):
        with tempfile.TemporaryDirectory() as d:
            con = tr.db_open(os.path.join(d, "t.db"))
            now = int(time.time())
            con.execute("INSERT INTO posts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("OLD", "u", "berita kemarin biasa saja", "u", now - 43200,
                         1, 0, 0, 0, now - 43200, now - 43200, 1, now - 43200))
            for i in range(6):
                con.execute("INSERT INTO posts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            ("C%d" % i, "u", "gempa terasa kuat", "u", now,
                             1, 0, 0, 0, now - 60, now - 60, 1, now - 60))
            con.commit()
            terms = {r["term"] for r in tr.rising_terms(con)}
            self.assertIn("gempa", terms)


class PagesTests(unittest.TestCase):
    def test_state_roundtrip_and_site(self):
        with tempfile.TemporaryDirectory() as d:
            con = tr.db_open(os.path.join(d, "a.db"))
            now = int(time.time())
            con.execute("INSERT INTO posts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("XYZ", "u", "jakarta banjir lagi", "https://x", now,
                         5, 1, 0, 0, now, now, 5, now))
            con.execute("INSERT INTO post_keywords VALUES('XYZ','jakarta')")
            con.execute("INSERT INTO snapshots(ts,keyword,gathered,new_count,"
                        "engagement,newest_ts,status) VALUES(?,?,?,?,?,?,?)",
                        (now, "jakarta", 10, 3, 50, now, "ok"))
            con.commit()
            out = os.path.join(d, "site")
            state = tr.write_site(con, out)
            self.assertEqual(state["total_posts"], 1)
            self.assertTrue(os.path.exists(os.path.join(out, "index.html")))
            page = open(os.path.join(out, "index.html")).read()
            self.assertIn('fetch("data.json",', page)
            # SEO + prerender: real content baked into HTML, canonical, JSON-LD
            self.assertIn("jakarta banjir lagi", page)
            self.assertIn('rel="canonical"', page)
            self.assertIn("application/ld+json", page)
            self.assertIn('id="snapshot"', page)
            for name in ("sitemap.xml", "robots.txt", "favicon.svg"):
                self.assertTrue(os.path.exists(os.path.join(out, name)), name)
            self.assertIn("threads-radar-notoken/sitemap.xml",
                          open(os.path.join(out, "robots.txt")).read())
            con2 = tr.db_open(os.path.join(d, "b.db"))
            data = json.load(open(os.path.join(out, "data.json")))
            self.assertEqual(tr.import_state(con2, data), 1)
            self.assertEqual(tr.import_state(con2, data), 0)  # idempotent
            self.assertEqual(tr.dashboard_state(con2)["total_posts"], 1)


if __name__ == "__main__":
    unittest.main()
