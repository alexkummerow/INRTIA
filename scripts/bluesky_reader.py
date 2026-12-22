#!/usr/bin/env python3
"""
INRTIA - Bluesky chatter reader.

Every run reads the Bluesky posts made since the last run (through Bluesky's
free Jetstream feed - no key, no account), finds stock cashtags like $NVDA,
and saves per-ticker counts to data/bluesky/.

Files it writes:
  data/bluesky/state.json            where the last run stopped (do not edit)
  data/bluesky/windows.csv           one row per run: how many posts were scanned
  data/bluesky/history/YYYY-MM.csv   one row per ticker per run
  data/bluesky/latest.json           rollup the INRTIA page reads (1h / 24h / 7-day)

Only counts are stored in the repo - no post text, no user names.

For the AI reading, a few recent post texts per stock are kept for up to 3 hours in
.cache/bluesky_pending.json, so a stock can be read once enough posts have built up across runs.
That file is never committed: the workflow keeps it in GitHub's Actions cache between runs.
"""
import asyncio
import csv
import hashlib
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

from websockets.asyncio.client import connect

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crowd_reader  # noqa: E402  (AI reading of what people say; optional)

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "bluesky"
HIST = OUT / "history"

# Bluesky's public Jetstream servers, tried in order. JETSTREAM_URL overrides (for testing).
ENDPOINTS = [os.environ["JETSTREAM_URL"]] if os.environ.get("JETSTREAM_URL") else [
    "wss://jetstream2.us-east.bsky.network/subscribe",
    "wss://jetstream1.us-east.bsky.network/subscribe",
    "wss://jetstream2.us-west.bsky.network/subscribe",
    "wss://jetstream1.us-west.bsky.network/subscribe",
]

MAX_RUN_SECONDS = int(os.environ.get("MAX_RUN_SECONDS", 8 * 60))  # stop and save before the job times out
FIRST_RUN_LOOKBACK_MIN = 15      # the very first run starts this far back
MAX_TAGS_PER_POST = 5            # posts listing more cashtags than this are usually spam/lists
PENDING = ROOT / ".cache" / "bluesky_pending.json"   # not in git (see the docstring)
PENDING_HOURS = 3                # how long a post waits to be read with others about the same stock

# $TICKER or $BRK.B, not $100, not part of a word.
CASHTAG = re.compile(r"(?<![\w$])\$([A-Za-z]{1,5}(?:\.[A-Za-z]{1,2})?)(?![\w.])")
# Currencies and words people write with a $ that aren't stock tickers.
NOT_TICKERS = {"USD", "CAD", "EUR", "GBP", "AUD", "JPY", "CNY", "MXN", "HKD", "SGD",
               "NZD", "CHF", "INR", "US", "USA"}
# Rough tone words. Not real sentiment analysis - just a cheap early hint.
BULL = re.compile(r"\b(calls?|buy(ing)?|bought|load(ed|ing)|long|moon(ing)?|squeeze|yolo|breakout|rip(ping)?)\b", re.I)
BEAR = re.compile(r"\b(puts?|sell(ing)?|sold|short(ing)?|dump(ing)?|crash(ing)?|bagholder|rug)\b", re.I)


def cashtags(record):
    """Tickers in one post: from the text (written in capitals) and from Bluesky's tag facets."""
    text = record.get("text") or ""
    found = set()
    for m in CASHTAG.finditer(text):
        t = m.group(1)
        if t == t.upper():               # "$NVDA" yes, "$lol" no
            found.add(t.upper())
    for facet in record.get("facets") or []:
        for feat in facet.get("features") or []:
            tag = feat.get("tag") or ""
            if feat.get("$type", "").endswith("#tag") and tag.startswith("$"):
                t = tag[1:].upper()
                if re.fullmatch(r"[A-Z]{1,5}(\.[A-Z]{1,2})?", t):
                    found.add(t)
    found -= NOT_TICKERS
    return found if len(found) <= MAX_TAGS_PER_POST else set()


class Window:
    """Counts for the stretch of posts read in this run."""
    def __init__(self):
        self.sampler = crowd_reader.Sampler()
        self.posts = 0
        self.tagged = 0
        self.mentions = defaultdict(int)
        self.authors = defaultdict(set)
        self.bull = defaultdict(int)
        self.bear = defaultdict(int)

    def add(self, ev):
        c = ev.get("commit") or {}
        if ev.get("kind") != "commit" or c.get("operation") != "create" or c.get("collection") != "app.bsky.feed.post":
            return
        rec = c.get("record") or {}
        self.posts += 1
        tags = cashtags(rec)
        if not tags:
            return
        self.tagged += 1
        text = rec.get("text") or ""
        bull, bear = bool(BULL.search(text)), bool(BEAR.search(text))
        # authors are kept only as a short hash, only for counting distinct people
        who = hashlib.sha1((ev.get("did") or "").encode()).hexdigest()[:12]
        for t in tags:
            self.sampler.add(t, text)
            self.mentions[t] += 1
            self.authors[t].add(who)
            self.bull[t] += bull
            self.bear[t] += bear


async def read_since(cursor_us, stop_us, deadline, win):
    """Replay posts from cursor_us up to stop_us. Returns the last event time read."""
    last = cursor_us
    fails = 0
    while last < stop_us and time.monotonic() < deadline and fails < 2 * len(ENDPOINTS):
        ep = ENDPOINTS[fails % len(ENDPOINTS)]
        url = f"{ep}?wantedCollections=app.bsky.feed.post&cursor={last}"
        try:
            async with connect(url, max_size=None, open_timeout=20, ping_interval=20) as ws:
                print(f"connected {ep}")
                while last < stop_us and time.monotonic() < deadline:
                    wait = max(1, min(30, deadline - time.monotonic()))
                    ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=wait))
                    t = ev.get("time_us")
                    if isinstance(t, int) and t > last:
                        last = t
                    win.add(ev)
            fails = 0
        except Exception as e:                       # network hiccup: try the next server from where we stopped
            fails += 1
            print(f"{ep}: {type(e).__name__}: {e}")
            await asyncio.sleep(3)
    return last


def iso(us):
    return datetime.fromtimestamp(us / 1e6, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def save_window(start_us, end_us, win):
    HIST.mkdir(parents=True, exist_ok=True)
    wfile = OUT / "windows.csv"
    new = not wfile.exists()
    with wfile.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["start", "end", "posts_scanned", "posts_with_cashtags", "tickers"])
        w.writerow([iso(start_us), iso(end_us), win.posts, win.tagged, len(win.mentions)])
    if not win.mentions:
        return
    hfile = HIST / (iso(end_us)[:7] + ".csv")
    new = not hfile.exists()
    with hfile.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["end", "ticker", "mentions", "authors", "bull_words", "bear_words"])
        for t in sorted(win.mentions, key=win.mentions.get, reverse=True):
            w.writerow([iso(end_us), t, win.mentions[t], len(win.authors[t]), win.bull[t], win.bear[t]])


def rollup(now):
    """Build latest.json from the last 8 days of history."""
    since = now - timedelta(days=8)
    rows = []
    for m in {since.strftime("%Y-%m"), now.strftime("%Y-%m")}:
        p = HIST / f"{m}.csv"
        if p.exists():
            with p.open() as f:
                for r in csv.DictReader(f):
                    end = datetime.strptime(r["end"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    if end >= since:
                        rows.append((end, r))
    first = min((e for e, _ in rows), default=now)
    days_of_history = max((now - first).total_seconds() / 86400, 0)
    agg = defaultdict(lambda: defaultdict(int))
    for end, r in rows:
        age = now - end
        a = agg[r["ticker"]]
        n = int(r["mentions"])
        if age <= timedelta(hours=1):
            a["m1h"] += n
            a["authors_1h"] += int(r["authors"])
        if age <= timedelta(hours=24):
            a["m24h"] += n
            a["authors_24h"] += int(r["authors"])
            a["bull_24h"] += int(r["bull_words"])
            a["bear_24h"] += int(r["bear_words"])
        elif age <= timedelta(days=8):
            a["m_prior7d"] += n
    prior_days = min(max(days_of_history - 1, 0), 7)
    tickers = {}
    for t, a in agg.items():
        if not a["m24h"]:
            continue
        base = a["m_prior7d"] / prior_days if prior_days >= 1 else None   # average mentions per day, the 7 days before
        tickers[t] = {
            "m1h": a["m1h"],
            "m24h": a["m24h"],
            "authors_24h": a["authors_24h"],      # approximate: summed per run, so one person posting in two runs counts twice
            "base_daily": round(base, 2) if base is not None else None,
            # buzz vs its own normal. +1 smoothing so a ticker going 0 -> 6 still ranks (that's the early signal)
            "ratio": round((a["m24h"] + 1) / (base + 1), 2) if base is not None else None,
            "new": base is not None and a["m_prior7d"] == 0,
            "bull_24h": a["bull_24h"],
            "bear_24h": a["bear_24h"],
        }
    tickers = dict(sorted(tickers.items(), key=lambda kv: -kv[1]["m24h"]))
    return {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "days_of_history": round(days_of_history, 2),
            "tickers": tickers}


def pending_sampler(win, end, known=None):
    """Adds this run's sampled posts to the 3-hour pending pool and returns a Sampler over the pool."""
    try:
        pool = json.loads(PENDING.read_text())
    except Exception:
        pool = {}
    cutoff = (end - timedelta(hours=PENDING_HOURS)).timestamp()
    stamp = end.timestamp()
    for t, posts in win.sampler.posts.items():
        if known and t not in known:   # only real stocks get read, so only they wait in the pool
            continue
        pool.setdefault(t, []).extend([stamp, p] for p in posts)
    s = crowd_reader.Sampler()
    for t in list(pool):
        keep = [x for x in pool[t] if x[0] >= cutoff][-crowd_reader.POSTS_PER_TICKER:]
        if keep:
            pool[t] = keep
            for _, p in keep:
                s.add(t, p)
        else:
            del pool[t]
    return s, pool


def save_pending(pool, sent):
    for t in sent:          # read (or tried): start that stock's pool over
        pool.pop(t, None)
    PENDING.parent.mkdir(parents=True, exist_ok=True)
    PENDING.write_text(json.dumps(pool, separators=(",", ":")))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    state_file = OUT / "state.json"
    now_us = int(time.time() * 1e6)
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    cursor = state.get("cursor_us") or now_us - FIRST_RUN_LOOKBACK_MIN * 60 * 10**6
    print(f"reading from {iso(cursor)} to {iso(now_us)}")

    win = Window()
    end = asyncio.run(read_since(cursor, now_us, time.monotonic() + MAX_RUN_SECONDS, win))
    if end <= cursor:
        raise SystemExit("No posts read - Jetstream unreachable. State left unchanged; next run retries.")

    save_window(cursor, end, win)
    state_file.write_text(json.dumps({"cursor_us": end, "updated": iso(end)}, indent=1))
    end_dt = datetime.fromtimestamp(end / 1e6, timezone.utc)
    known = crowd_reader.known_stocks(ROOT / "data")
    sampler, pool = pending_sampler(win, end_dt, known)
    sent = []
    crowd_reader.read(sampler, OUT, end_dt, min_posts=3, only=known, sent=sent)
    save_pending(pool, sent)
    latest = rollup(datetime.now(timezone.utc))
    if known:   # flag real stocks, so the page can skip words and tokens written like tickers ($ANT, $HOME)
        for t, v in latest["tickers"].items():
            v["stock"] = t in known
    latest["reading"] = crowd_reader.rollup(OUT, datetime.now(timezone.utc))
    (OUT / "latest.json").write_text(json.dumps(latest, separators=(",", ":")))
    top = ", ".join(f"${t} {v['m24h']}" for t, v in list(latest["tickers"].items())[:10])
    print(f"scanned {win.posts} posts, {win.tagged} with cashtags, {len(win.mentions)} tickers. 24h top: {top}")
    if end < now_us - 60 * 10**6:
        print(f"note: stopped at {iso(end)} (time limit); the next run continues from there")


if __name__ == "__main__":
    main()
