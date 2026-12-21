"""Offline test for scripts/youtube_reader.py with a fake YouTube API (no network, no key).

Usage: python3 tests/youtube_mock.py
Runs the reader three times in a scratch copy in /tmp and checks the counts.
"""
import importlib.util, json, os, shutil, sys
from datetime import datetime, timedelta, timezone

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = "/tmp/inrtia-youtube-mock"
shutil.rmtree(WORK, ignore_errors=True)
shutil.copytree(SRC, WORK, ignore=shutil.ignore_patterns(".git", "youtube"))
os.environ["YOUTUBE_API_KEY"] = "mock"
spec = importlib.util.spec_from_file_location("yt", os.path.join(WORK, "scripts", "youtube_reader.py"))
yt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(yt)
yt.time.sleep = lambda s: None

NOW = {"t": datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)}
VIDEOS = {  # id: (published offset hours before first run, title, views)
    "v1": (-1, "NVIDIA STOCK IS ABOUT TO EXPLODE (NVDA earnings)", 90000),
    "v2": (-2, "Is Micron a buy after earnings? $MU", 40000),
    "v3": (-3, "Stock market today: IT IS NOW OR NEVER", 70000),     # common words only, no tickers
    "v4": (-30, "Old video about Tesla", 10),                          # too old for the first run's search window
    "v5": (1, "Palantir and SOFI are ripping", 5000),                 # appears before the second run
}
COMMENTS = {"v1": [(-0.5, "loading NVDA calls"), (-0.2, "nvidia to the moon"), (1.5, "sold my $NVDA"), (-10, "too old")],
            "v2": [(-1, "micron undervalued"), (1.2, "MU and AMD both")],
            "v3": [(-1, "IT IS WHAT IT IS"), (1.1, "watching TSLA and $PLTR")],
            "v5": [(1.5, "PLTR forever")]}
BASE = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
at = lambda h: (BASE + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")


def fake_api(method, **p):
    now = NOW["t"]
    yt.units_used["searches" if method == "search" else "units"] += 1
    if method == "search":
        after = yt.parse(p["publishedAfter"])
        items = [{"id": {"videoId": v}, "snippet": {"publishedAt": at(h), "title": t, "description": ""}}
                 for v, (h, t, _) in VIDEOS.items() if after < BASE + timedelta(hours=h) <= now]
        return {"items": items}
    if method == "videos":
        return {"items": [{"id": v, "statistics": {"viewCount": str(VIDEOS[v][2])}} for v in p["id"].split(",")]}
    if method == "commentThreads":
        cs = [c for c in COMMENTS.get(p["videoId"], []) if BASE + timedelta(hours=c[0]) <= now]
        return {"items": [{"snippet": {"topLevelComment": {"snippet": {"textDisplay": txt, "publishedAt": at(h)}}}}
                          for h, txt in sorted(cs, reverse=True)]}
    raise RuntimeError(method)


yt.api = fake_api

# fake AI reader: checks what it is sent, returns scores in the real reply format
SENT = []
def fake_claude(prompt):
    SENT.append(prompt)
    tickers = [line.split()[1] for line in prompt.splitlines() if line.startswith("### ")]
    body = {t: {"n": 3, "mood": 0.6 if t != "MU" else -0.4, "calls": 0.5, "puts": 0.1 if t != "MU" else 0.6,
                "fear": 0.2, "excitement": 0.7, "lean": "calls" if t != "MU" else "puts", "story": "earnings"} for t in tickers}
    return {"content": [{"type": "text", "text": "Here you go: " + json.dumps(body)}], "usage": {"input_tokens": 900, "output_tokens": 120}}
yt.crowd_reader.KEY = "mock"
yt.crowd_reader._call = fake_claude
real_now = yt.datetime


class FakeDT(real_now):
    @classmethod
    def now(cls, tz=None):
        return NOW["t"]


yt.datetime = FakeDT
for hours in (0, 2):
    NOW["t"] = BASE + timedelta(hours=hours)
    yt.units_used.update(units=0, searches=0)
    yt.main()
latest = json.load(open(f"{WORK}/data/youtube/latest.json"))
t = latest["tickers"]
print({k: (v["videos_24h"], v["comments_24h"]) for k, v in t.items()})
assert t["NVDA"]["videos_24h"] == 1 and t["NVDA"]["comments_24h"] == 3, t["NVDA"]   # caps, name, and $ forms; "too old" skipped
assert t["MU"]["videos_24h"] == 1 and t["MU"]["comments_24h"] == 2
assert "TSLA" not in t or t["TSLA"]["videos_24h"] == 0                                # v4 was too old to be found
assert t["PLTR"]["videos_24h"] == 1 and t["PLTR"]["comments_24h"] == 2
assert "IT" not in t and "NOW" not in t                                              # common words ignored
rd = latest["reading"]
print("reading:", rd)
assert SENT and "### NVDA" in SENT[0] and "loading NVDA calls" in SENT[0]
assert rd["NVDA"]["lean"] == "calls" and rd["NVDA"]["story"] == "earnings"
assert "MU" not in rd   # only 2 posts per run: below the 3-post minimum, so not read
assert "title" not in json.dumps(json.load(open(f"{WORK}/data/youtube/state.json")))   # titles never saved
import glob as _g
saved = open(_g.glob(f"{WORK}/data/youtube/reading/*.csv")[0]).read()
assert "loading" not in saved and "nvidia" not in saved.lower()                          # no post text saved
state = json.load(open(f"{WORK}/data/youtube/state.json"))
assert set(state["videos"]) == {"v1", "v2", "v3", "v5"}
# quota error is handled: saves and exits cleanly
def quota(method, **p):
    raise yt.QuotaOut(method)
yt.api = quota
NOW["t"] = BASE + timedelta(hours=4)
yt.main()
assert json.load(open(f"{WORK}/data/youtube/state.json"))["last_run"] == at(2)   # window kept for a retry
print("ALL YOUTUBE CHECKS PASSED")
