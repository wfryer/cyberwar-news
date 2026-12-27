# Cyberwar News: trusted voices feed

The feed behind [cyberwar.wesfryer.com/news](https://cyberwar.wesfryer.com/news/), part of the AI Cyberwar and You project by Wes Fryer. Based on [interactiveballot-news](https://github.com/wfryer/interactiveballot-news).

## How it works

1. `sources.json` lists every source, who is behind it, and how to fetch it.
2. `scripts/fetch_feeds.py` (Python standard library only) reads each source and writes `feed.json`.
3. `.github/workflows/update-feed.yml` runs the script whenever the server timer asks (every 15 minutes, set up with `server/setup-timer.sh`), and whenever the source list or script changes. GitHub's own schedule is a backup, because it often runs hours late. It commits `feed.json` only when something changed.
4. The News page on the website reads `feed.json` from this repository.

## What belongs in this feed

An item is included only if it fits at least one topic. The word lists are in `sources.json` under `topics`.

1. **What you can do** (`do`, shown first): scams, passwords, identity theft, and steps people can take
2. **Breaches and hacks** (`breach`): data breaches, ransomware, and other attacks
3. **Be prepared** (`prepare`): outages, backups, and emergency readiness
4. **Go deeper** (`deep`): podcasts, interviews, and analysis from trusted voices

Left out: general consumer finance, product news, politics, and technical bulletins for security staff.

## Add a source

Edit `sources.json`. Useful settings for a source:

- `topics`: topics every item from this source belongs to, such as `["breach"]`
- `topicsOnly`: use only the `topics` listed, and ignore the word lists
- `exclude_regex`: drop items whose title matches
- `maxAgeDays`: keep older items from sources that post rarely
- `disclosure`: what the source sells or invests in

- A feed: `{"type": "rss", "url": "..."}`
- A page without a feed: `{"type": "links", "url": "...", "link_regex": "..."}`

## Add an interview by hand

To show several sources as one button on the News page, list them under `groups` in `sources.json`. Each story still shows the name given for its own source.

Find the source called `picks` in `sources.json` and add an entry with `title`, `url`, `date` (YYYY-MM-DD), and `summary`.

## Test

```
python3 -m unittest discover -s tests
python3 scripts/fetch_feeds.py
```

## Pictures

Each story shows a small preview picture, linked from the publisher. It comes from YouTube, the feed, or the article's own sharing picture, in that order. To choose one by hand, add the article's address and the picture's address under `images` in `sources.json`. Parts of this were adapted from [news-with-wes](https://github.com/wfryer/news-with-wes).
