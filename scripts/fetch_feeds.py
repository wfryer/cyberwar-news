#!/usr/bin/env python3
"""Collect cybersecurity news items from the sources in sources.json and write feed.json.

Standard library only, so it runs on any GitHub Actions runner without installs.

Each source lists one or more fetch strategies, tried in order until one returns
entries:
  rss    parse an RSS 2.0, RSS 1.0 or Atom feed
  links  read an HTML page and collect links that match a regular expression
         (used when a site has no feed). If the link contains a date, such as
         /2026/11/02/, that date is used. With "page_titles": true, each new
         article is opened once to read its heading and date, and "max_links"
         limits how many links are followed. With "page_dates": true, each new
         link's own page is read once for its publish time. Otherwise the first
         time we saw the link is used and the item is marked as approximate.

         With "shared_dates": true, the feed's dates show when someone shared
         an article, so the real date is read once from the article's page. If
         it is not found, the item is marked as shared on the feed's date.
        Add "share_order": true to always use the date it was shared.

  picks  use the items typed into sources.json (hand-picked interviews and
         videos). Nothing is fetched and picks never expire.

Each article is kept once. Links are compared after removing tracking codes, and
the source listed first in sources.json keeps the article.

One source failing never stops the others. A failed source keeps the items it
had last time.
"""
import argparse
import hashlib
import html
import json
import re
import sys
import time
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen

USER_AGENT = "CyberwarNewsBot/1.0 (+https://cyberwar.wesfryer.com/news/)"
META_KEYS = ("id", "name", "short", "kind", "type", "scope", "description",
             "homepage", "about", "aboutLabel", "cta", "disclosure")
GENERIC_TITLES = {"read more", "learn more", "continue reading", "view all",
                  "view embed", "more", "click here"}


# ---------------------------------------------------------------- fetching

def fetch_url(url, timeout=25, retries=2):
    """Return the response body as bytes, retrying a couple of times."""
    last = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/rss+xml, application/atom+xml, "
                          "application/xml, text/html;q=0.8, */*;q=0.5",
            })
            with urlopen(req, timeout=timeout) as resp:
                return resp.read(5_000_000)
        except Exception as exc:  # network errors are reported, not raised
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{type(last).__name__}: {last}")


# ----------------------------------------------------------------- parsing

def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _text(el):
    return "".join(el.itertext()).strip() if el is not None else ""


def strip_html(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = re.sub(r"&(?:nbsp|#160);", " ", value)
    parser = HTMLParser(convert_charrefs=True)
    out = []
    parser.handle_data = out.append
    try:
        parser.feed(value)
        parser.close()
        value = "".join(out)
    except Exception:
        pass
    return " ".join(value.split())


def truncate(value, limit):
    if len(value) <= limit:
        return value
    cut = value[:limit].rsplit(" ", 1)[0].rstrip(",;:.")
    return cut + "…"


def parse_date(value):
    """Parse an RSS or ISO 8601 date string into an aware UTC datetime, or None."""
    if not value:
        return None
    value = value.strip()
    # The FTC consumer feed writes dates like "December 21, 2026 | 11:19AM",
    # which are Eastern time.
    try:
        ftc = datetime.strptime(value, "%B %d, %Y | %I:%M%p")
        return ftc.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def image_url(value, base=None):
    """A picture's address, ready to use on a secure page, or an empty string."""
    url = html.unescape((value or "").strip())
    if url.startswith("//"):
        url = "https:" + url
    elif base and url:
        url = urljoin(base, url)
    url = re.sub(r"^http://", "https://", url)
    return url if re.match(r"https://[^\s\"'<>]+$", url) else ""


def feed_image(entry):
    """The picture a feed gives for one entry, or an empty string.

    Falls back to the first picture inside the post, an idea borrowed from
    https://github.com/wfryer/news-with-wes
    """
    for el in entry.iter():
        name, kind = _local(el.tag), el.get("type") or ""
        url = el.get("url") or el.get("href")
        if not url:
            continue
        if (name == "thumbnail" or (name == "image" and el.get("href"))
                or (name in ("content", "enclosure")
                    and (kind.startswith("image/") or el.get("medium") == "image"
                         or not kind and re.search(r"\.(?:jpe?g|png|webp|gif)\b", url, re.I)))):
            return image_url(url)
    for el in entry:
        if _local(el.tag) in ("encoded", "description", "content", "summary"):
            for tag in re.findall(r"<img\b[^>]*>", html.unescape(_text(el)) if "&lt;img" in _text(el) else _text(el), re.I):
                m = re.search(r"""\bsrc=["']([^"']+)["']""", tag)
                # Skip invisible counters, which are one pixel wide.
                if m and not re.search(r"""\b(?:width|height)=["']?1\b|pixel|feedburner|/stats?""", tag, re.I):
                    return image_url(m.group(1))
    return ""


def page_image(page, base):
    """The preview picture an article's page offers for sharing, or an empty string."""
    for tag in re.findall(r"<meta\b[^>]*>", page, re.I):
        if re.search(r"""(?:property|name)=["']?(?:og:image(?::secure_url|:url)?|twitter:image(?::src)?)["'\s]""", tag, re.I):
            m = re.search(r"""content=(?:"([^"]*)"|'([^']*)')""", tag, re.I)
            found = image_url(m.group(1) or m.group(2), base) if m else ""
            if found:
                return found
    return ""


def add_images(feed, previous, fetcher, chosen=None, max_pages=40, max_seconds=100):
    """Give each story a picture: YouTube's, the feed's own, or the article page's.

    `chosen` holds pictures picked by hand, by article address. Each page is opened once. An empty "image" means we looked and found none.
    """
    known = {i["url"]: i["image"] for i in previous.get("items", []) if "image" in i}
    started, pages = time.monotonic(), 0
    for item in feed["items"]:
        url = item["url"]
        key = article_key(url)
        if url in (chosen or {}):
            item["image"] = chosen[url]
        elif key.startswith("youtube:"):
            item["image"] = f"https://i.ytimg.com/vi/{key[8:]}/mqdefault.jpg"
        elif known.get(url):
            item["image"] = known[url]
        elif item.get("image"):
            pass
        elif url in known:
            item["image"] = ""
        elif pages < max_pages and time.monotonic() - started < max_seconds:
            pages += 1
            try:
                item["image"] = page_image(fetcher(url).decode("utf-8", "replace"), url)
            except Exception:
                item["image"] = ""


def parse_feed(data):
    """Parse RSS or Atom bytes into a list of entry dicts."""
    if b"<!ENTITY" in data:
        raise ValueError("refusing XML that declares entities")
    root = ET.fromstring(data)
    entries = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        entry = {"title": "", "url": "", "published": None, "summary": "",
                 "categories": [], "image": feed_image(el)}
        guid = ""
        for child in el:
            name = _local(child.tag)
            if name == "title":
                entry["title"] = strip_html(_text(child))
            elif name == "link":
                href = child.get("href")
                if href:
                    if not entry["url"] or child.get("rel") in (None, "alternate"):
                        entry["url"] = href.strip()
                elif _text(child) and not entry["url"]:
                    entry["url"] = _text(child)
            elif name == "guid":
                guid = _text(child)
            elif name in ("pubDate", "published", "date", "updated"):
                dt = parse_date(_text(child))
                if dt and (entry["published"] is None or name != "updated"):
                    entry["published"] = dt
            elif name in ("description", "summary"):
                entry["summary"] = strip_html(_text(child))
            elif name == "content" and not entry["summary"]:
                entry["summary"] = strip_html(_text(child))
            elif name == "category":
                term = child.get("term") or _text(child)
                if term:
                    entry["categories"].append(term)
        if not entry["url"] and guid.startswith("http"):
            entry["url"] = guid
        entries.append(entry)
    return entries


class _Anchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self._href = None
        self._buf = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._buf = []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._buf).split())))
            self._href = None


def parse_links(html_text, base_url, link_regex, date_regex=None, any_text=False):
    """Collect matching links from an HTML page as entry dicts."""
    collector = _Anchors()
    collector.feed(html_text)
    link_re = re.compile(link_regex)
    date_re = re.compile(date_regex) if date_regex else None
    best = {}
    order = []
    for href, text in collector.links:
        url = urljoin(base_url, href).split("#")[0]
        if not link_re.search(url):
            continue
        if not any_text and (len(text) < 8 or text.lower() in GENERIC_TITLES):
            continue
        if url not in best:
            order.append(url)
            best[url] = text
        elif len(text) > len(best[url]):
            best[url] = text
    entries = []
    for url in order:
        published = None
        if date_re:
            m = date_re.search(url)
            if m:
                try:
                    published = datetime(int(m["y"]), int(m["m"]), int(m["d"]),
                                         12, 0, tzinfo=timezone.utc)
                except ValueError:
                    published = None
        entries.append({"title": best[url], "url": url, "published": published,
                        "date_only": published is not None, "summary": "",
                        "categories": []})
    return entries


PAGE_DATE_PATTERNS = (
    r'"datePublished"\s*:\s*"([^"]+)"',
    r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)',
)


def page_date(html_text):
    """Find an article's publish time in its page (JSON-LD or meta tag), or None."""
    for pattern in PAGE_DATE_PATTERNS:
        m = re.search(pattern, html_text)
        if m:
            dt = parse_date(m.group(1))
            if dt:
                return dt
    return None


def page_heading(html_text):
    """Return (title, shown date) from an article's main heading, or (None, None).

    The date is the one written like "Dec 16, 2026" just above or below the heading.
    """
    m = re.search(r"<h1\b[^>]*>(.*?)</h1>", html_text, re.I | re.S)
    title = strip_html(m.group(1)) if m else ""
    if not title:
        return None, None
    def plain(part):
        # A cut can leave half a tag at either end, so trim those first.
        part = re.sub(r"^[^<>]*>|<[^<>]*$", " ", part)
        part = re.sub(r"<(script|style|svg)\b.*?</\1>", " ", part, flags=re.I | re.S)
        return strip_html(re.sub(r"<[^>]+>", " ", part))

    date_re = (r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? "
               r"(\d{1,2}), (20\d\d)\b")
    above = list(re.finditer(date_re, plain(html_text[max(0, m.start() - 8000):m.start()])[-300:]))
    d = above[-1] if above else re.search(
        date_re, plain(html_text[m.end():m.end() + 8000])[:300])
    if not d:
        return title, None
    try:
        return title, datetime.strptime(" ".join(d.groups()), "%b %d %Y").replace(
            hour=12, tzinfo=timezone.utc)
    except ValueError:
        return title, None


# ----------------------------------------------------------------- building

def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def safe_http_url(url):
    return bool(re.match(r"https?://[^\s]+$", url or "", re.I))


TRACKING = re.compile(r"^(?:utm_\w+|fbclid|gclid|dclid|msclkid|igshid|mc_cid|mc_eid|"
                      r"cmpid|ncid|guccounter|guce_\w+)$", re.I)


def clean_url(url):
    """The same link without tracking codes. A link that has none is not changed."""
    try:
        parts = urlsplit(url or "")
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return url
    kept = [(k, v) for k, v in pairs if not TRACKING.match(k)]
    if len(kept) == len(pairs):
        return url
    return urlunsplit(parts._replace(query=urlencode(kept)))


def site_of(url):
    """The website an article is on, such as independent.co.uk."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return re.sub(r"^(?:www\d?|m|amp|mobile)\.", "", host)


def article_key(url):
    """A value that is equal for two links to the same article."""
    url = clean_url(url)
    host = site_of(url)
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    if host == "youtu.be":
        return "youtube:" + parts.path.strip("/")
    if host == "youtube.com":
        m = re.match(r"/(?:shorts|live|embed)/([\w-]+)", parts.path)
        if m or query.get("v"):
            return "youtube:" + (m.group(1) if m else query["v"])
    path = re.sub(r"/(?:amp|index\.html?)?/?$", "", parts.path)
    return host + path + ("?" + urlencode(sorted(query.items())) if query else "")


def title_key(item):
    """Site plus headline, to catch one article posted at two addresses."""
    words = re.sub(r"[^a-z0-9]+", " ", item["title"].lower()).strip()
    return site_of(item["url"]) + "|" + words if len(words) > 20 else None


def remove_duplicates(items, seen):
    """Drop items whose article is already in `seen`, and add the rest to it."""
    kept = []
    for item in items:
        keys = {article_key(item["url"]), title_key(item)} - {None}
        if keys & seen:
            continue
        seen |= keys
        kept.append(item)
    return kept


def find_topics(src, topics, text):
    """Topic ids for an item: the source's own defaults plus any that match."""
    found = list(src.get("topics", []))
    if src.get("topicsOnly"):
        return found
    for name, pattern in topics.items():
        if name not in found and re.search(pattern, text, re.I):
            found.append(name)
    if not found and src.get("fallbackTopic"):
        found.append(src["fallbackTopic"])
    return found


def run_source(src, fetcher, now, old, summary_chars=280, topics=None, seen=frozenset()):
    """Try each strategy for a source. Returns (items, error_or_None).

    `seen` holds the keys of articles that earlier sources already have.
    """
    keyword = re.compile(src["keyword_regex"], re.I) if src.get("keyword_regex") else None
    url_re = re.compile(src["url_regex"]) if src.get("url_regex") else None
    errors = []
    for strat in src["fetch"]:
        try:
            raw = None if strat["type"] == "picks" else fetcher(strat["url"])
            if strat["type"] == "rss":
                entries = parse_feed(raw)
            elif strat["type"] == "links":
                entries = parse_links(raw.decode("utf-8", "replace"), strat["url"],
                                      strat["link_regex"], strat.get("date_regex"),
                                      any_text=bool(strat.get("page_titles")))[:strat.get("max_links")]
            elif strat["type"] == "picks":
                entries = [{"title": i["title"], "url": i["url"],
                            "published": parse_date(i["date"] + "T12:00:00Z"),
                            "date_only": True, "summary": i.get("summary", ""),
                            "categories": []} for i in strat["items"]]
            else:
                raise ValueError(f"unknown strategy type {strat['type']!r}")
        except Exception as exc:
            errors.append(f"{strat.get('url', 'picks')}: {exc}")
            continue
        if not entries:
            errors.append(f"{strat.get('url', 'picks')}: no items found")
            continue
        items = []
        # One failed page lookup stops the rest, so a slow site cannot stall the run.
        page_lookups_ok = bool(strat.get("page_dates") or strat.get("page_titles"))
        started = time.monotonic()
        for e in entries:
            e["url"] = clean_url(e["url"])
            if strat.get("shared_dates") and article_key(e["url"]) in seen:
                continue
            if strat.get("page_titles"):
                # The list page has no usable titles, so read each new article once.
                known = old.get(e["url"])
                if known and known.get("titleFromPage") and not known.get("dateApprox"):
                    e["title"], e["published"] = known["title"], parse_iso(known["published"])
                    e["date_only"] = known.get("dateOnly", False)
                    e["approx"] = known.get("dateApprox", False)
                else:
                    e["title"] = None
                    if page_lookups_ok:
                        try:
                            page = fetcher(e["url"]).decode("utf-8", "replace")
                            e["title"], shown = page_heading(page)
                            e["published"] = page_date(page) or shown
                            e["date_only"] = e["published"] is not None
                        except Exception:
                            page_lookups_ok = False
            url, title = e["url"], e["title"]
            if not title or not safe_http_url(url):
                continue
            if url_re and not url_re.search(url):
                continue
            haystack = " ".join([title, e["summary"], " ".join(e["categories"])])
            if keyword and not keyword.search(haystack):
                continue
            if src.get("exclude_regex") and re.search(src["exclude_regex"], title, re.I):
                continue
            # With topics set up, an item that fits none of them is left out.
            item_topics = find_topics(src, topics or {}, haystack)
            if topics and not item_topics:
                continue
            published = e["published"]
            approx = e.get("approx", False)
            prior = old.get(url)
            shared = False
            if strat.get("share_order") and published:
                # Newly shared articles go to the top, however old they are.
                shared = True
            elif strat.get("shared_dates"):
                # The feed's date is when the article was shared, so look for the
                # real one on its page, once. Stop looking if the run gets slow.
                if prior:
                    published = parse_iso(prior["published"])
                    shared = prior.get("dateShared", False)
                else:
                    found = None
                    if time.monotonic() - started < 45:
                        try:
                            found = page_date(fetcher(url).decode("utf-8", "replace"))
                        except Exception:
                            pass
                    shared = found is None
                    published = found or published
            if published is None and prior and not prior.get("dateApprox"):
                published = parse_iso(prior["published"])
            elif published is None and page_lookups_ok and not strat.get("page_titles"):
                try:
                    published = page_date(fetcher(url).decode("utf-8", "replace"))
                except Exception:
                    page_lookups_ok = False
            if published is None:
                published = parse_iso(prior["published"]) if prior else now
                approx = True
            if published > now:
                published = now
            item = {
                "id": hashlib.sha1(url.encode("utf-8")).hexdigest()[:12],
                "source": src["id"],
                "title": title,
                "url": url,
                "published": iso(published),
                "summary": truncate(e["summary"], summary_chars),
            }
            if e.get("image"):
                item["image"] = e["image"]
            if item_topics:
                item["topics"] = item_topics
            if e.get("date_only"):
                item["dateOnly"] = True
            if approx:
                item["dateApprox"] = True
            if shared:
                item["dateShared"] = True
            if src.get("showSite"):
                site = site_of(url)
                item["site"] = src.get("siteNames", {}).get(site, site)
            if strat.get("page_titles"):
                item["titleFromPage"] = True
            items.append(item)
        return items, None
    return [], "; ".join(errors)


def apply_groups(groups, sources, items):
    """Show several sources as one. Each story keeps the name of where it came from.

    A group takes the place of its last member. "from" remembers the real source,
    so the next run can still match saved stories to it.
    """
    for group in groups:
        members = group["members"]
        found = [s for s in sources if s["id"] in members]
        if not found:
            continue
        stats = [s["status"] for s in found if s.get("status")]
        errors = [f"{s['id']}: {s['status']['error']}" for s in found
                  if s.get("status") and s["status"].get("error")]
        status = {"state": "error" if errors else
                  "ok" if any(t["state"] == "ok" for t in stats) else "pending",
                  "itemCount": sum(t["itemCount"] for t in stats),
                  "newest": max((t["newest"] for t in stats if t["newest"]), default=None)}
        if errors:
            status["error"] = "; ".join(errors)[:400]
        meta = {k: group[k] for k in META_KEYS if k in group}
        spot = sources.index(found[-1])
        sources[spot] = {**meta, "status": status}
        sources[:] = [s for s in sources if s not in found]
        for item in items:
            if item["source"] in members and "from" not in item:
                label = members[item["source"]]
                item["from"] = item["source"]
                item["source"] = group["id"]
                if label and "site" not in item:
                    item["site"] = label


def ungroup(item):
    """Undo apply_groups on a saved story."""
    item = dict(item)
    if "from" in item:
        item["source"] = item.pop("from")
        item.pop("site", None)
    return item


def build_feed(config, previous, fetcher, now, no_fetch=False):
    settings = config.get("settings", {})
    max_age = timedelta(days=settings.get("maxAgeDays", 45))
    per_source = settings.get("maxPerSource", 40)
    summary_chars = settings.get("summaryChars", 280)

    prev_by_source = {}
    for item in previous.get("items", []):
        item = {**ungroup(item), "url": clean_url(item.get("url"))}
        prev_by_source.setdefault(item.get("source"), {})[item.get("url")] = item

    all_items, sources, seen = [], [], set()
    for src in config["sources"]:
        meta = {k: src[k] for k in META_KEYS if k in src}
        if src.get("kind") == "tool" or not src.get("fetch"):
            sources.append({**meta, "status": None})
            continue
        old = prev_by_source.get(src["id"], {})
        # Saved items also pass the address filter, so a filter change takes
        # effect right away instead of waiting for old items to age out.
        if src.get("url_regex"):
            url_re = re.compile(src["url_regex"])
            old = {u: i for u, i in old.items() if url_re.search(u or "")}
        if any(f.get("page_titles") for f in src["fetch"]):
            old = {u: i for u, i in old.items() if i.get("titleFromPage")}
        fresh, error = ([], None)
        if not no_fetch or any(s["type"] == "picks" for s in src["fetch"]):
            fresh, error = run_source(src, fetcher, now, old, summary_chars,
                                      config.get("topics"), seen)
        picks = any(s["type"] == "picks" for s in src["fetch"])
        if src.get("showSite"):
            for url, item in old.items():
                item["site"] = src.get("siteNames", {}).get(site_of(url), site_of(url))
        merged = {} if picks else dict(old)
        for item in fresh:
            merged[item["url"]] = item
        age = timedelta(days=src["maxAgeDays"]) if "maxAgeDays" in src else max_age
        kept = [i for i in merged.values() if picks or parse_iso(i["published"]) >= now - age]
        kept.sort(key=lambda i: (i["published"], i["id"]), reverse=True)
        kept = remove_duplicates(kept, seen)[:src.get("maxPerSource", per_source)]
        if no_fetch:
            state = "ok" if kept else "pending"
        else:
            state = "error" if error else "ok"
        status = {"state": state, "itemCount": len(kept),
                  "newest": kept[0]["published"] if kept else None}
        if error:
            status["error"] = error[:400]
        sources.append({**meta, "status": status})
        all_items.extend(kept)

    all_items.sort(key=lambda i: (i["published"], i["id"]), reverse=True)
    apply_groups(config.get("groups", []), sources, all_items)
    return {"generatedAt": iso(now), "sources": sources, "items": all_items}


def comparable(feed):
    """The feed minus its timestamp, used to skip rewrites when nothing changed."""
    return {k: v for k, v in feed.items() if k != "generatedAt"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    root = Path(__file__).resolve().parent.parent
    ap.add_argument("--config", default=str(root / "sources.json"))
    ap.add_argument("--out", default=str(root / "feed.json"))
    ap.add_argument("--no-fetch", action="store_true",
                    help="write source details and keep existing items without fetching")
    args = ap.parse_args(argv)

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    out = Path(args.out)
    previous = {}
    if out.exists():
        try:
            previous = json.loads(out.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}

    now = datetime.now(timezone.utc).replace(microsecond=0)
    feed = build_feed(config, previous, fetch_url, now, no_fetch=args.no_fetch)

    if not args.no_fetch:
        add_images(feed, previous, lambda u: fetch_url(u, timeout=10, retries=0),
                   config.get("images"))

    if previous and comparable(previous) == comparable(feed):
        print("No changes; feed.json left as is.")
    else:
        out.write_text(json.dumps(feed, ensure_ascii=False, indent=1) + "\n",
                       encoding="utf-8")
        print(f"Wrote {out} with {len(feed['items'])} items.")

    for s in feed["sources"]:
        st = s.get("status")
        if st:
            note = f" ({st['error']})" if st.get("error") else ""
            print(f"  {s['id']}: {st['state']}, {st['itemCount']} items{note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
