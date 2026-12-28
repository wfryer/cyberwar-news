"""Tests for scripts/fetch_feeds.py. Run with: python -m unittest discover -s tests -v

The fixtures below are small hand-written samples shaped like the real feeds and
pages. They are not live data.
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_feeds as ff  # noqa: E402

NOW = datetime(2026, 11, 2, 22, 0, tzinfo=timezone.utc)

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>Sample</title>
<item>
  <title>Election Eve: what to expect</title>
  <link>https://example.org/p/election-eve</link>
  <pubDate>Mon, 02 Nov 2026 18:30:00 GMT</pubDate>
  <description><![CDATA[<p>Rumors about <b>ballot</b> counting &amp; delays.</p>]]></description>
</item>
<item>
  <title>School bus route changes</title>
  <link>https://example.org/p/buses</link>
  <pubDate>Sun, 01 Nov 2026 12:00:00 GMT</pubDate>
  <description>Routes change next week.</description>
  <category>Education</category>
</item>
<item>
  <title>Bad link item</title>
  <link>javascript:alert(1)</link>
  <pubDate>Sun, 01 Nov 2026 12:00:00 GMT</pubDate>
</item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Early voting totals</title>
    <link rel="self" href="https://example.org/self"/>
    <link rel="alternate" href="https://example.org/early-voting"/>
    <updated>2026-11-01T10:00:00-04:00</updated>
    <summary>More than 3 million ballots cast.</summary>
  </entry>
</feed>"""

NCSBE_HTML = """
<html><body>
<h3>Recent Press Releases</h3>
<div>Nov 2, 2026</div>
<a href="https://www.ncsbe.gov/news/press-releases/2026/11/02/state-election-officials-host-two-press-conferences-election-day">State Election Officials to Host Two Press Conferences on Election Day</a>
<div>Oct 30, 2026</div>
<a href="/news/press-releases/2026/10/30/10-tips-election-day-voters-2026-general-election">10 Tips for Election Day Voters: 2026 General Election</a>
<a href="/news/press-releases/2026/10/30/10-tips-election-day-voters-2026-general-election">Read More</a>
<a href="https://www.ncsbe.gov/news/recent-press-releases">View all press releases</a>
<a href="https://www.ncsbe.gov/voting/voter-id">Voter Photo ID</a>
</body></html>
"""

COMMON_CAUSE_HTML = """
<a href="https://www.commoncause.org/north-carolina/articles/wild_summer_in_nc_politics/">Read More</a>
<a href="https://www.commoncause.org/north-carolina/articles/wild_summer_in_nc_politics/">5 things to know about a wild summer in North Carolina politics</a>
<a href="https://www.commoncause.org/north-carolina/articles/speak-up-for-early-voting-in-north-carolina/">Speak up for early voting in North Carolina</a>
<a href="https://www.commoncause.org/north-carolina/updates/?&pg=2">Load More</a>
"""

ARTICLE_HTML = """
<meta property="article:modified_time" content="2026-10-30T10:00:00+00:00" />
<script type="application/ld+json">{"@type":"Article","datePublished":"2026-10-28T21:18:45+00:00"}</script>
"""


class ParsingTests(unittest.TestCase):
    def test_rss_fields_and_html_stripping(self):
        entries = ff.parse_feed(RSS)
        self.assertEqual(len(entries), 3)
        first = entries[0]
        self.assertEqual(first["title"], "Election Eve: what to expect")
        self.assertEqual(first["url"], "https://example.org/p/election-eve")
        self.assertEqual(first["summary"], "Rumors about ballot counting & delays.")
        self.assertEqual(first["published"], datetime(2026, 11, 2, 18, 30, tzinfo=timezone.utc))
        self.assertEqual(entries[1]["categories"], ["Education"])

    def test_atom_prefers_alternate_link_and_converts_timezone(self):
        entry = ff.parse_feed(ATOM)[0]
        self.assertEqual(entry["url"], "https://example.org/early-voting")
        self.assertEqual(entry["published"], datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc))

    def test_xml_with_entity_declarations_is_refused(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel/></rss>'
        with self.assertRaises(ValueError):
            ff.parse_feed(evil)


    def test_links_without_dates_and_generic_titles(self):
        entries = ff.parse_links(COMMON_CAUSE_HTML, "https://www.commoncause.org/north-carolina/updates/",
                                 r"/north-carolina/articles/[^/?#]+/?$")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["title"], "5 things to know about a wild summer in North Carolina politics")
        self.assertIsNone(entries[0]["published"])

    def test_page_date_from_json_ld_or_meta(self):
        self.assertEqual(ff.page_date(ARTICLE_HTML), datetime(2026, 10, 28, 21, 18, 45, tzinfo=timezone.utc))
        meta = '<meta property="article:published_time" content="2026-10-29T08:00:00-04:00" />'
        self.assertEqual(ff.page_date(meta), datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc))
        self.assertIsNone(ff.page_date("<html>no dates here</html>"))


class BuildTests(unittest.TestCase):
    def config(self, **extra):
        src = {"id": "s", "name": "S", "kind": "stream",
               "fetch": [{"type": "rss", "url": "https://example.org/feed"}]}
        src.update(extra)
        return {"settings": {"maxAgeDays": 45, "maxPerSource": 40}, "sources": [src]}

    def test_unsafe_urls_are_dropped(self):
        feed = ff.build_feed(self.config(), {}, lambda u: RSS, NOW)
        urls = [i["url"] for i in feed["items"]]
        self.assertNotIn("javascript:alert(1)", urls)
        self.assertEqual(len(urls), 2)

    def test_keyword_filter(self):
        cfg = self.config(keyword_regex=r"\b(?:election\w*|ballots?|vot(?:e|es|ers))\b")
        feed = ff.build_feed(cfg, {}, lambda u: RSS, NOW)
        self.assertEqual([i["title"] for i in feed["items"]], ["Election Eve: what to expect"])
        self.assertEqual(feed["sources"][0]["status"]["state"], "ok")


    def test_url_regex_filters_other_sections(self):
        cfg = self.config(url_regex="/p/election")
        feed = ff.build_feed(cfg, {}, lambda u: RSS, NOW)
        self.assertEqual(len(feed["items"]), 1)


    def test_saved_items_that_fail_url_regex_are_removed(self):
        old = {"items": [
            {"id": "a", "source": "s", "title": "Kept", "url": "https://example.org/p/election-old",
             "published": "2026-11-01T00:00:00Z", "summary": ""},
            {"id": "b", "source": "s", "title": "Dropped", "url": "https://example.org/repub/national",
             "published": "2026-11-01T00:00:00Z", "summary": ""}]}
        cfg = self.config(url_regex="^(?!.*/repub/)")

        def boom(url):
            raise RuntimeError("timeout")
        feed = ff.build_feed(cfg, old, boom, NOW)
        self.assertEqual([i["title"] for i in feed["items"]], ["Kept"])

    def test_failed_source_keeps_previous_items_and_reports_error(self):
        first = ff.build_feed(self.config(), {}, lambda u: RSS, NOW)

        def boom(url):
            raise RuntimeError("timeout")
        second = ff.build_feed(self.config(), first, boom, NOW)
        self.assertEqual(len(second["items"]), 2)
        self.assertEqual(second["sources"][0]["status"]["state"], "error")
        self.assertIn("timeout", second["sources"][0]["status"]["error"])

    def test_fallback_strategy_used_when_first_fails(self):
        cfg = self.config(fetch=[
            {"type": "rss", "url": "https://example.org/feed"},
            {"type": "links", "url": "https://example.org/list", "link_regex": "/north-carolina/articles/"}])

        def fetcher(url):
            if url.endswith("/feed"):
                raise RuntimeError("404")
            return COMMON_CAUSE_HTML.encode()
        feed = ff.build_feed(cfg, {}, fetcher, NOW)
        self.assertEqual(len(feed["items"]), 2)
        self.assertTrue(all(i.get("dateApprox") for i in feed["items"]))

    def test_first_seen_time_is_remembered_for_undated_links(self):
        cfg = self.config(fetch=[{"type": "links", "url": "https://example.org/list",
                                  "link_regex": "/north-carolina/articles/"}])
        fetcher = lambda u: COMMON_CAUSE_HTML.encode()  # noqa: E731
        first = ff.build_feed(cfg, {}, fetcher, NOW)
        later = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)
        second = ff.build_feed(cfg, first, fetcher, later)
        self.assertEqual({i["published"] for i in second["items"]}, {"2026-11-02T22:00:00Z"})

    def page_dates_config(self):
        return self.config(fetch=[{"type": "links", "url": "https://example.org/list",
                                   "link_regex": "/north-carolina/articles/", "page_dates": True}])

    def test_page_dates_are_read_once_and_remembered(self):
        calls = []

        def fetcher(url):
            calls.append(url)
            return (COMMON_CAUSE_HTML if url.endswith("/list") else ARTICLE_HTML).encode()
        first = ff.build_feed(self.page_dates_config(), {}, fetcher, NOW)
        self.assertEqual({i["published"] for i in first["items"]}, {"2026-10-28T21:18:45Z"})
        self.assertFalse(any(i.get("dateApprox") for i in first["items"]))
        self.assertEqual(len(calls), 3)
        calls.clear()
        ff.build_feed(self.page_dates_config(), first, fetcher, NOW)
        self.assertEqual(calls, ["https://example.org/list"])

    def test_page_date_failure_falls_back_and_stops_lookups(self):
        calls = []

        def fetcher(url):
            calls.append(url)
            if url.endswith("/list"):
                return COMMON_CAUSE_HTML.encode()
            raise RuntimeError("timeout")
        feed = ff.build_feed(self.page_dates_config(), {}, fetcher, NOW)
        self.assertEqual(len(feed["items"]), 2)
        self.assertTrue(all(i.get("dateApprox") for i in feed["items"]))
        self.assertEqual(len(calls), 2)
        self.assertEqual(feed["sources"][0]["status"]["state"], "ok")

    def test_same_article_is_kept_once_and_the_first_source_wins(self):
        def rss(*items):
            return ("<rss><channel>" + "".join(
                f"<item><title>{t}</title><link>{u}</link>"
                f"<pubDate>Fri, 06 Nov 2026 10:00:00 GMT</pubDate></item>"
                for t, u in items) + "</channel></rss>").encode()
        pages = {
            "https://a.org/feed": rss(("Lock Your Phone Today Please", "https://www.a.org/lock/")),
            "https://f.org/feed": rss(
                ("Lock Your Phone Today Please - A", "https://a.org/lock?utm_source=flipboard&amp;utm_content=x%2Fy"),
                ("New Story About Something Else", "https://www.b.org/new?id=7&amp;utm_source=flipboard"),
                ("New Story About Something Else", "https://b.org/other-address")),
        }
        calls = []

        def fetcher(url):
            calls.append(url)
            if url in pages:
                return pages[url]
            if url.startswith("https://www.b.org/new"):
                return b'<script>{"datePublished": "2026-11-02T09:00:00Z"}</script>'
            raise RuntimeError("blocked")
        cfg = {"topics": {"do": "phone"}, "sources": [
            {"id": "a", "name": "A", "fetch": [{"type": "rss", "url": "https://a.org/feed"}]},
            {"id": "f", "name": "F", "fallbackTopic": "deep", "showSite": True,
             "siteNames": {"b.org": "The B"},
             "fetch": [{"type": "rss", "url": "https://f.org/feed", "shared_dates": True}]}]}
        first = ff.build_feed(cfg, {}, fetcher, NOW)
        by = {i["source"]: i for i in first["items"]}
        self.assertEqual(len(first["items"]), 2)
        self.assertEqual(by["a"]["url"], "https://www.a.org/lock/")
        self.assertNotIn("https://a.org/lock", calls)
        flip = [i for i in first["items"] if i["source"] == "f"][0]
        self.assertEqual((flip["site"], flip["topics"]), ("The B", ["deep"]))
        self.assertNotIn("utm_", flip["url"])
        self.assertEqual(first["sources"][1]["status"]["itemCount"], 1)
        second = ff.build_feed(cfg, first, fetcher, NOW)
        self.assertEqual(len(second["items"]), 2)

    def test_shared_date_is_replaced_by_the_article_date_once(self):
        feed = (b"<rss><channel><item><title>Good story</title><link>https://b.org/x?utm_source=f</link>"
                b"<pubDate>Sun, 01 Nov 2026 10:00:00 GMT</pubDate></item></channel></rss>")
        for page, want, flag in ((b'"datePublished":"2026-10-30T09:00:00Z"', "2026-10-30T09:00:00Z", None),
                                 (b"nothing here", "2026-11-01T10:00:00Z", True)):
            calls = []

            def fetcher(url):
                calls.append(url)
                return feed if url.endswith("feed") else page
            cfg = self.config(fetch=[{"type": "rss", "url": "https://f.org/feed", "shared_dates": True}])
            first = ff.build_feed(cfg, {}, fetcher, NOW)
            item = first["items"][0]
            self.assertEqual((item["published"], item.get("dateShared"), item["url"]),
                             (want, flag, "https://b.org/x"))
            calls.clear()
            second = ff.build_feed(cfg, first, fetcher, NOW)
            self.assertEqual(calls, ["https://f.org/feed"])
            self.assertEqual(second["items"], first["items"])

    def test_groups_combine_sources_and_survive_a_second_run(self):
        now = ff.datetime(2026, 12, 27, tzinfo=ff.timezone.utc)
        def pick(n):
            return {"type": "picks", "items": [{"title": f"Story number {n}", "date": "2026-12-20",
                                                "url": f"https://{n}.example/a"}]}
        rss = (b"<rss><channel><item><title>Saved story</title><link>https://c.example/x</link>"
               b"<pubDate>Sun, 20 Dec 2026 12:00:00 GMT</pubDate></item></channel></rss>")
        cfg = {"groups": [{"id": "g", "name": "Group", "short": "G", "members": {"a": "A site", "c": None}}],
               "sources": [{"id": "a", "name": "A", "fetch": [pick("a")]},
                           {"id": "b", "name": "B", "fetch": [pick("b")]},
                           {"id": "c", "name": "C", "fetch": [{"type": "rss", "url": "https://c.example/f"}]}]}
        first = ff.build_feed(cfg, {}, lambda u: rss, now)
        self.assertEqual([s["id"] for s in first["sources"]], ["b", "g"])
        self.assertEqual(first["sources"][1]["status"]["itemCount"], 2)
        self.assertEqual({i["title"]: (i["source"], i.get("site")) for i in first["items"]},
                         {"Story number a": ("g", "A site"), "Story number b": ("b", None),
                          "Saved story": ("g", None)})
        def down(url):
            raise RuntimeError("down")
        second = ff.build_feed(cfg, first, down, now)
        self.assertEqual(first["items"], second["items"])
        self.assertEqual(second["sources"][1]["status"]["state"], "error")

    def test_images_come_from_video_feed_or_page_and_pages_are_read_once(self):
        rss = (b'<rss xmlns:media="http://search.yahoo.com/mrss/"><channel><item><title>Has one</title>'
               b'<link>https://a.example/1</link><media:thumbnail url="http://a.example/t.jpg?a=1&amp;b=2"/>'
               b'</item></channel></rss>')
        self.assertEqual(ff.parse_feed(rss)[0]["image"], "https://a.example/t.jpg?a=1&b=2")
        post = (b"<rss><channel><item><title>T</title><link>https://a.example/2</link><description><![CDATA["
                b'<img src="https://c.example/count.gif" width="1"/><p>Hi</p><img src="https://a.example/in.png">'
                b"]]></description></item></channel></rss>")
        self.assertEqual(ff.parse_feed(post)[0]["image"], "https://a.example/in.png")
        page = b'<meta content="/pic.png" property="og:image">'
        calls = []
        def fetcher(url):
            calls.append(url)
            if "bad" in url:
                raise RuntimeError("no")
            return page
        def feed():
            return {"items": [{"url": u} for u in ("https://youtu.be/abc12345678", "https://a.example/x",
                                                   "https://bad.example/x")]}
        first, second = feed(), feed()
        ff.add_images(first, {}, fetcher)
        ff.add_images(second, first, fetcher)
        self.assertEqual([i["image"] for i in first["items"]],
                         ["https://i.ytimg.com/vi/abc12345678/mqdefault.jpg", "https://a.example/pic.png", ""])
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 2)

    def test_share_order_uses_the_date_an_article_was_shared(self):
        now = ff.datetime(2026, 12, 28, tzinfo=ff.timezone.utc)
        rss = (b"<rss><channel><item><title>An older article</title><link>https://a.example/old</link>"
               b"<pubDate>Sun, 27 Dec 2026 15:28:25 GMT</pubDate></item></channel></rss>")
        cfg = {"sources": [{"id": "f", "name": "F", "fetch": [
            {"type": "rss", "url": "https://f.example/rss", "shared_dates": True, "share_order": True}]}]}
        old = {"items": [{"id": "x", "source": "f", "title": "An older article", "url": "https://a.example/old",
                          "published": "2026-12-03T22:33:00Z", "summary": ""}]}
        item = ff.build_feed(cfg, old, lambda u: rss, now)["items"][0]
        self.assertEqual((item["published"], item["dateShared"]), ("2026-12-27T15:28:25Z", True))

    def test_article_key_matches_variants_but_not_other_articles(self):
        k = ff.article_key
        self.assertEqual(k("https://www.x.org/a/?utm_medium=e"), k("http://x.org/a#top"))
        self.assertEqual(k("https://youtu.be/abc?si=1"), k("https://www.youtube.com/watch?v=abc&list=PL1"))
        self.assertNotEqual(k("https://x.org/?p=1"), k("https://x.org/?p=2"))
        plain = "https://x.org/a?b=1&c=%2F"
        self.assertEqual(ff.clean_url(plain), plain)

    def test_page_titles_replace_generic_link_text_and_are_remembered(self):
        cfg = self.config(fetch=[{"type": "links", "url": "https://example.org/list",
                                  "link_regex": "/articles/", "page_titles": True}])
        calls = []

        def fetcher(url):
            calls.append(url)
            if url.endswith("/list"):
                return b'<a href="/articles/a"><b>Read</b><b>Read</b></a><a href="/articles/b">Read</a>'
            if url.endswith("/b"):
                raise RuntimeError("timeout")
            return b"<title>x</title><h1><span>Lock Your Phone</span></h1><p>Oct 30, 2026</p>"
        first = ff.build_feed(cfg, {}, fetcher, NOW)
        self.assertEqual([i["title"] for i in first["items"]], ["Lock Your Phone"])
        self.assertEqual(first["items"][0]["published"], "2026-10-30T12:00:00Z")
        calls.clear()
        second = ff.build_feed(cfg, first, fetcher, NOW)
        self.assertEqual(calls, ["https://example.org/list", "https://example.org/articles/b"])
        self.assertEqual(second["items"][0]["title"], "Lock Your Phone")

    def test_page_heading_finds_a_date_above_the_heading(self):
        html = "<div>Privacy</div><div><span>Dec 16, 2026</span> | 4 Min Read</div><h1>Manage Settings</h1><p>x</p>"
        title, shown = ff.page_heading(html)
        self.assertEqual((title, ff.iso(shown)), ("Manage Settings", "2026-12-16T12:00:00Z"))

    def test_old_items_expire_and_future_dates_are_clamped(self):
        old = {"items": [{"id": "x", "source": "s", "title": "Old", "url": "https://example.org/old",
                          "published": "2026-08-01T00:00:00Z", "summary": ""}]}
        rss = (b'<rss><channel><item><title>Future</title><link>https://example.org/f</link>'
               b'<pubDate>Fri, 01 Jan 2027 00:00:00 GMT</pubDate></item></channel></rss>')
        feed = ff.build_feed(self.config(), old, lambda u: rss, NOW)
        self.assertEqual([i["title"] for i in feed["items"]], ["Future"])
        self.assertEqual(feed["items"][0]["published"], "2026-11-02T22:00:00Z")

    def test_tools_have_no_status_and_no_items(self):
        cfg = {"sources": [{"id": "t", "name": "T", "kind": "tool", "homepage": "https://example.org"}]}
        feed = ff.build_feed(cfg, {}, lambda u: self.fail("tools must not be fetched"), NOW)
        self.assertIsNone(feed["sources"][0]["status"])
        self.assertEqual(feed["items"], [])

    def test_no_fetch_mode_marks_empty_sources_pending(self):
        feed = ff.build_feed(self.config(), {}, lambda u: self.fail("must not fetch"), NOW, no_fetch=True)
        self.assertEqual(feed["sources"][0]["status"]["state"], "pending")



class CyberwarTests(unittest.TestCase):
    def cfg(self):
        return json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))

    def test_config_is_valid(self):
        ids = [s["id"] for s in self.cfg()["sources"]]
        self.assertEqual(len(ids), len(set(ids)))
        for s in self.cfg()["sources"]:
            self.assertTrue(s["homepage"].startswith("https://"))
            self.assertTrue(s["fetch"])

    def test_ftc_date_format_is_read_as_eastern_time(self):
        self.assertEqual(ff.iso(ff.parse_date("December 21, 2026 | 11:19AM")),
                         "2026-12-21T16:19:00Z")

    def test_picks_need_no_fetch_never_expire_and_can_be_removed(self):
        def boom(url):
            raise AssertionError("picks must not fetch")
        src = {"id": "p", "name": "P", "kind": "stream", "fetch": [{"type": "picks", "items": [
            {"title": "Old interview", "url": "https://example.org/a", "date": "2020-01-01"}]}]}
        feed = ff.build_feed({"sources": [src]}, {}, boom, NOW)
        self.assertEqual(feed["items"][0]["published"], "2020-01-01T12:00:00Z")
        src["fetch"][0]["items"] = [{"title": "New one", "url": "https://example.org/b", "date": "2026-10-01"}]
        feed = ff.build_feed({"sources": [src]}, feed, boom, NOW)
        self.assertEqual([i["title"] for i in feed["items"]], ["New one"])

    def test_max_age_can_be_set_per_source(self):
        rss = (b"<rss><channel><item><title>Episode six</title><link>https://example.org/6</link>"
               b"<pubDate>Tue, 14 Jul 2026 09:00:00 GMT</pubDate></item></channel></rss>")
        src = {"id": "s", "name": "S", "kind": "stream", "fetch": [{"type": "rss", "url": "https://example.org/f"}]}
        self.assertEqual(ff.build_feed({"sources": [src]}, {}, lambda u: rss, NOW)["items"], [])
        src["maxAgeDays"] = 400
        self.assertEqual(len(ff.build_feed({"sources": [src]}, {}, lambda u: rss, NOW)["items"]), 1)

    def run_one(self, sid, *titles):
        cfg = self.cfg()
        src = [s for s in cfg["sources"] if s["id"] == sid][0]
        base = "https://wfryer.substack.com/p/" if sid == "wes" else "https://www.ic3.gov/PSA/"
        items = "".join(f"<item><title>{t}</title><link>{base}{i}</link>"
                        "<pubDate>Sun, 01 Nov 2026 12:00:00 GMT</pubDate></item>"
                        for i, t in enumerate(titles))
        rss = f"<rss><channel>{items}</channel></rss>".encode()
        feed = ff.build_feed({"topics": cfg["topics"], "sources": [src]}, {}, lambda u: rss, NOW)
        return {i["title"]: i["topics"] for i in feed["items"]}

    def test_ftc_keeps_scams_and_drops_other_consumer_news(self):
        got = self.run_one("ftc", "Take a pass on scammy passport websites",
                           "FTC alleges Klarna made misleading claims about buyer protection",
                           "Hidden fees, fuel cards, and $100 million: the FTC settlement with FleetCor",
                           "Scammers are still pretending to be Chairman Andrew Ferguson")
        self.assertEqual(sorted(got), ["Scammers are still pretending to be Chairman Andrew Ferguson",
                                       "Take a pass on scammy passport websites"])
        self.assertTrue(all("do" in v for v in got.values()))

    def test_newsletter_keeps_only_posts_that_fit_a_topic(self):
        got = self.run_one("wes", "Speed Dating Feedback for Scratch Projects",
                           "Password Manager Tips", "Ready for power outages")
        self.assertEqual(got, {"Password Manager Tips": ["do"], "Ready for power outages": ["prepare"]})

    def test_max_items_can_be_set_per_source(self):
        items = "".join(f"<item><title>Episode {n}</title><link>https://example.org/{n}</link>"
                        f"<pubDate>Sun, 0{n} Oct 2026 12:00:00 GMT</pubDate></item>" for n in range(1, 6))
        src = {"id": "s", "name": "S", "kind": "stream", "maxPerSource": 2,
               "fetch": [{"type": "rss", "url": "https://example.org/f"}]}
        rss = f"<rss><channel>{items}</channel></rss>".encode()
        self.assertEqual(len(ff.build_feed({"sources": [src]}, {}, lambda u: rss, NOW)["items"]), 2)

    def test_podcasts_stay_in_go_deeper(self):
        self.assertEqual(self.run_one("sn", "Major ransomware breach explained"),
                         {"Major ransomware breach explained": ["deep"]})

    def test_source_defaults_and_exclusions(self):
        self.assertEqual(self.run_one("hibp", "Nestle - 1,048,287 breached accounts"),
                         {"Nestle - 1,048,287 breached accounts": ["breach"]})
        self.assertEqual(self.run_one("itrc", "Non-Discrimination Policy", "2026 Report Webinar"), {})


class MainTests(unittest.TestCase):
    def test_second_run_with_same_data_does_not_rewrite_file(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path, out = Path(d, "sources.json"), Path(d, "feed.json")
            cfg_path.write_text(json.dumps({"sources": [
                {"id": "s", "name": "S", "kind": "stream",
                 "fetch": [{"type": "rss", "url": "https://example.org/feed"}]}]}))
            original = ff.fetch_url
            ff.fetch_url = lambda url: RSS
            try:
                ff.main(["--config", str(cfg_path), "--out", str(out)])
                first_text = out.read_text()
                ff.main(["--config", str(cfg_path), "--out", str(out)])
                self.assertEqual(out.read_text(), first_text)
            finally:
                ff.fetch_url = original


if __name__ == "__main__":
    unittest.main()
