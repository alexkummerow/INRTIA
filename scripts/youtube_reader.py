#!/usr/bin/env python3
"""
INRTIA - YouTube chatter reader.

Every run (every 2 hours) it uses the official YouTube Data API (free key, stored as the
YOUTUBE_API_KEY secret) to:
  1. find finance videos published since the last run (a few searches),
  2. read the newest comments on the most-watched finance videos of the last 2 days,
  3. count which tickers they mention: $NVDA, NVDA in capitals, or a company name like "Nvidia".

Only counts are saved - no comment text, no channel or user names.
Files in data/youtube/:
  state.json           where the last run stopped and which videos are being followed (do not edit)
  windows.csv          one row per run: videos and comments scanned, quota used
  history/YYYY-MM.csv  one row per ticker per run
  latest.json          1h / 24h / 7-day rollup that the INRTIA page reads

Quota: about 400 of the free 10,000 daily units, plus 48 of the 100 daily searches.
"""
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "youtube"
HIST = OUT / "history"
API = "https://www.googleapis.com/youtube/v3/"
KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()

SEARCHES = ["stock market today", "stocks to buy now", "options trading stocks", "earnings stock news"]
FOLLOW_HOURS = 48          # keep reading comments on videos up to this old
COMMENT_VIDEOS = 30        # read comments on this many of the most-watched followed videos per run
FIRST_RUN_LOOKBACK_H = 6

# Company names people say on YouTube instead of tickers. Whole words, any case.
NAMES = {"nvidia": "NVDA", "tesla": "TSLA", "apple": "AAPL", "microsoft": "MSFT", "amazon": "AMZN", "alphabet": "GOOGL",
         "google": "GOOGL", "palantir": "PLTR", "micron": "MU", "broadcom": "AVGO", "netflix": "NFLX", "coinbase": "COIN",
         "microstrategy": "MSTR", "sofi": "SOFI", "rivian": "RIVN", "intel": "INTC", "oracle": "ORCL", "robinhood": "HOOD",
         "shopify": "SHOP", "snowflake": "SNOW", "crowdstrike": "CRWD", "tsmc": "TSM", "cloudflare": "NET", "roblox": "RBLX",
         "datadog": "DDOG", "supermicro": "SMCI", "super micro": "SMCI", "gamestop": "GME", "reddit": "RDDT", "nike": "NKE",
         "disney": "DIS", "boeing": "BA", "lucid": "LCID", "salesforce": "CRM", "adobe": "ADBE", "qualcomm": "QCOM",
         "walmart": "WMT", "costco": "COST", "berkshire": "BRK.B", "jpmorgan": "JPM", "paypal": "PYPL", "uber": "UBER"}
NAME_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, NAMES), key=len, reverse=True)) + r")\b", re.I)
# Words that are also tickers but are usually just words in titles and comments.
COMMON = {"A", "AI", "ALL", "AM", "ARE", "BE", "BIG", "BY", "CAN", "CEO", "DD", "EV", "FOR", "GO", "GOOD", "HAS", "HE",
          "IT", "LOW", "NEW", "NOW", "ON", "ONE", "OPEN", "OUT", "REAL", "SO", "SEE", "TV", "UP", "US", "USA", "WELL",
          "YOU", "ANY", "ARM", "DAY", "FAST", "FUN", "LIFE", "LOVE", "MAN", "NICE", "PLAY", "RUN", "TRUE", "WAY", "ATH",
          "IPO", "ETF", "GDP", "CPI", "FED", "SEC", "FOMC", "EPS", "PE", "USD", "EU", "UK", "OK", "LOL", "BUY", "SELL"}
CASHTAG = re.compile(r"(?<![\w$])\$([A-Za-z]{1,5}(?:\.[A-Za-z])?)(?![\w.])")
CAPS = re.compile(r"(?<![\w$])([A-Z]{2,5})(?![\w])")

units_used = {"units": 0, "searches": 0}

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crowd_reader  # noqa: E402  (AI reading of what people say; optional)
SAMPLER = crowd_reader.Sampler()


class QuotaOut(Exception):
    pass


def api(method, **params):
    """One YouTube Data API call. Raises QuotaOut when the daily quota is used up."""
    params["key"] = KEY
    url = API + method + "?" + urllib.parse.urlencode(params)
    units_used["searches" if method == "search" else "units"] += 1
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=25) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="ignore")
            if e.code == 403 and "quota" in body.lower():
                raise QuotaOut(method)
            if e.code in (400, 403, 404):
                print(f"youtube {method}: HTTP {e.code}: {body[:200]}")
                return None
        except Exception as e:  # network hiccup
            print(f"youtube {method}: {type(e).__name__}")
        time.sleep(2 * (attempt + 1))
    return None


def known_tickers():
    """Real tickers INRTIA already tracks: its core list, Tradestie's recent top 50s, earnings and signals files."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from inrtia import CORE
    except Exception:
        CORE = []
    out = set(CORE) | set(NAMES.values())
    for f in sorted((DATA / "mood").glob("*.json"))[-2:]:
        try:
            days = json.loads(f.read_text())
            for d in sorted(days)[-30:]:
                out |= set(days[d])
        except Exception:
            pass
    for name, pick in (("earnings.json", lambda j: j.get("dates", {}).keys()), ("signals.json", lambda j: [i["t"] for i in j.get("items", [])])):
        try:
            out |= set(pick(json.loads((DATA / name).read_text())))
        except Exception:
            pass
    return {t.upper() for t in out if t}


def tickers_in(text, known):
    found = set()
    for m in CASHTAG.finditer(text):
        t = m.group(1).upper()
        if t in known:
            found.add(t)
    for m in CAPS.finditer(text):
        t = m.group(1)
        if t in known and t not in COMMON:
            found.add(t)
    for m in NAME_RE.finditer(text):
        found.add(NAMES[m.group(1).lower()])
    return found if len(found) <= 6 else set()   # long ticker lists are usually spam or watchlists


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s):
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def find_new_videos(since, known):
    found = {}
    for q in SEARCHES:
        r = api("search", part="snippet", q=q, type="video", order="date", maxResults=50, publishedAfter=iso(since),
                relevanceLanguage="en", regionCode="US",
                fields="items(id/videoId,snippet(publishedAt,title,description))")
        for it in (r or {}).get("items", []):
            vid = (it.get("id") or {}).get("videoId")
            sn = it.get("snippet") or {}
            if vid and vid not in found:
                text = f"{sn.get('title', '')} {sn.get('description', '')}"
                found[vid] = {"published": sn.get("publishedAt", ""), "tickers": sorted(tickers_in(text, known)),
                              "title": sn.get("title", "")[:200]}
    return found


def views_of(ids):
    out = {}
    for i in range(0, len(ids), 50):
        r = api("videos", part="statistics", id=",".join(ids[i:i + 50]), fields="items(id,statistics/viewCount)")
        for it in (r or {}).get("items", []):
            out[it["id"]] = int((it.get("statistics") or {}).get("viewCount", 0))
    return out


def new_comments(vid, since, known, counts):
    """Counts tickers in comments on one video posted after `since`. Returns how many comments were new."""
    r = api("commentThreads", part="snippet", videoId=vid, order="time", maxResults=100, textFormat="plainText",
            fields="items(snippet/topLevelComment/snippet(textDisplay,publishedAt))")
    n = 0
    for it in (r or {}).get("items", []):
        c = ((it.get("snippet") or {}).get("topLevelComment") or {}).get("snippet") or {}
        if not c.get("publishedAt") or parse(c["publishedAt"]) <= since:
            continue
        n += 1
        for t in tickers_in(c.get("textDisplay", ""), known):
            counts[t]["comments"] += 1
            SAMPLER.add(t, c.get("textDisplay", ""))
    return n


def save_window(start, end, stats, counts):
    HIST.mkdir(parents=True, exist_ok=True)
    w = OUT / "windows.csv"
    new = not w.exists()
    with w.open("a", newline="") as f:
        wr = csv.writer(f)
        if new:
            wr.writerow(["start", "end", "new_videos", "videos_followed", "comments_scanned", "tickers", "units", "searches"])
        wr.writerow([iso(start), iso(end), stats["new_videos"], stats["followed"], stats["comments"], len(counts),
                     units_used["units"], units_used["searches"]])
    if not counts:
        return
    h = HIST / (iso(end)[:7] + ".csv")
    new = not h.exists()
    with h.open("a", newline="") as f:
        wr = csv.writer(f)
        if new:
            wr.writerow(["end", "ticker", "videos", "comments"])
        for t, c in sorted(counts.items(), key=lambda kv: -(kv[1]["videos"] + kv[1]["comments"])):
            wr.writerow([iso(end), t, c["videos"], c["comments"]])


def rollup(now):
    since = now - timedelta(days=8)
    rows = []
    for m in {since.strftime("%Y-%m"), now.strftime("%Y-%m")}:
        p = HIST / f"{m}.csv"
        if p.exists():
            with p.open() as f:
                rows += [(parse(r["end"]), r) for r in csv.DictReader(f) if parse(r["end"]) >= since]
    first = min((e for e, _ in rows), default=now)
    days = max((now - first).total_seconds() / 86400, 0)
    agg = defaultdict(lambda: defaultdict(int))
    for end, r in rows:
        age, a = now - end, agg[r["ticker"]]
        v, c = int(r["videos"]), int(r["comments"])
        if age <= timedelta(hours=24):
            a["v24h"] += v
            a["c24h"] += c
        elif age <= timedelta(days=8):
            a["prior7d"] += v + c
    prior_days = min(max(days - 1, 0), 7)
    out = {}
    for t, a in agg.items():
        m24 = a["v24h"] + a["c24h"]
        if not m24:
            continue
        base = a["prior7d"] / prior_days if prior_days >= 1 else None
        out[t] = {"m24h": m24, "videos_24h": a["v24h"], "comments_24h": a["c24h"],
                  "base_daily": round(base, 2) if base is not None else None,
                  "ratio": round((m24 + 1) / (base + 1), 2) if base is not None else None,   # +1 so 0 -> 5 still ranks
                  "new": base is not None and a["prior7d"] == 0}
    return {"generated": iso(now), "days_of_history": round(days, 2),
            "tickers": dict(sorted(out.items(), key=lambda kv: -kv[1]["m24h"]))}


def main():
    if not KEY:
        raise SystemExit("YOUTUBE_API_KEY secret is missing: add it under Settings -> Secrets and variables -> Actions.")
    OUT.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    sf = OUT / "state.json"
    state = json.loads(sf.read_text()) if sf.exists() else {}
    since = parse(state["last_run"]) if state.get("last_run") else now - timedelta(hours=FIRST_RUN_LOOKBACK_H)
    SAMPLER.__init__()   # fresh sample of post text each run (memory only)
    known = known_tickers()
    follow = {v: d for v, d in state.get("videos", {}).items() if parse(d["published"]) > now - timedelta(hours=FOLLOW_HOURS)}
    counts = defaultdict(lambda: {"videos": 0, "comments": 0})
    stats = {"new_videos": 0, "followed": 0, "comments": 0}
    searched = False
    try:
        fresh = find_new_videos(since, known)
        searched = True
        for vid, d in fresh.items():
            if vid not in follow:
                stats["new_videos"] += 1
                for t in d["tickers"]:
                    counts[t]["videos"] += 1
                    SAMPLER.add(t, "[video title] " + d.get("title", ""))
                d.pop("title", None)   # titles are only read, never saved
                follow[vid] = d
        stats["followed"] = len(follow)
        views = views_of(list(follow))
        for vid in sorted(follow, key=lambda v: -views.get(v, 0))[:COMMENT_VIDEOS]:
            stats["comments"] += new_comments(vid, since, known, counts)
    except QuotaOut as e:
        print(f"YouTube daily quota used up during {e}; saving what was read. It resets at midnight Pacific.")
    save_window(since, now, stats, counts)
    # if the searches didn't finish (quota), keep the old start so the next run covers this window again
    sf.write_text(json.dumps({"last_run": iso(now if searched else since), "videos": follow}, indent=1))
    crowd_reader.read(SAMPLER, OUT, now, min_posts=3)
    latest = rollup(now)
    latest["reading"] = crowd_reader.rollup(OUT, now)
    (OUT / "latest.json").write_text(json.dumps(latest, separators=(",", ":")))
    top = ", ".join(f"{t} {v['m24h']}" for t, v in list(latest["tickers"].items())[:10])
    print(f"{stats['new_videos']} new videos, {stats['followed']} followed, {stats['comments']} new comments, "
          f"{len(counts)} tickers; quota {units_used['units']} units + {units_used['searches']} searches. 24h top: {top}")


if __name__ == "__main__":
    main()
