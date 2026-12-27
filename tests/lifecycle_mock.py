#!/usr/bin/env python3
"""Offline check of the crowd lifecycle curve: logs every clear-mood stock once per session after the close, scores it
against SPY 1/2/5/10/20 sessions later in the mood's direction, groups by stage, chatter, strength, lean and fund vs
stock, and never runs during market hours or on closed days."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inrtia as m  # noqa: E402

m.DATA, m.TOKEN = tempfile.mkdtemp(), "test"
days = []
d = dt.date(2027, 1, 4)
while len(days) < 30:
    if d.weekday() < 5:
        days.append(d)
    d += dt.timedelta(days=1)
m.OPEN_DAYS = {m.d2s(x): "open" for x in days}
# SPY +1% a day; UP beats it (+3%/day), DOWN lags it (-1%/day), FLAT matches the market
growth = {"SPY": 1.01, "UP": 1.03, "DOWN": 0.99, "QQQ": 1.01}
calls = []


def fake_tradier(path, symbol=None, start=None, end=None, **q):
    calls.append(symbol)
    px, rows = 100.0, []
    for x in days:
        if m.d2s(x) > end:
            break
        rows.append({"date": m.d2s(x), "close": round(px, 4), "open": px})
        px *= growth[symbol]
    return {"history": {"day": [r for r in rows if r["date"] >= start]}}


m.tradier = fake_tradier
items = [{"t": "UP", "s": 0.6, "comments": 30, "ratio": 2.0, "phase": "Emergence", "setup": "FOMO", "status": "prep", "score": 70},
         {"t": "DOWN", "s": -0.4, "comments": 12, "ratio": 1.5, "phase": "Euphoria", "setup": None, "status": "skip", "score": 40},
         {"t": "QQQ", "s": 0.2, "comments": 5, "phase": "Acceleration", "setup": None, "status": "skip", "score": 30},
         {"t": "MEH", "s": 0.05, "comments": 40, "phase": "Emergence"},          # no clear lean: not logged
         {"t": "TINY", "s": 0.9, "comments": 2, "phase": "Emergence"}]           # too little chatter: not logged


def at(day, h, mi):
    m.NOW = dt.datetime.combine(day, dt.time(h, mi), tzinfo=m.ET)


at(days[0], 11, 0)
assert m.lifecycle(items, "open") is None                                 # never during the session
at(days[0], 17, 10)
s = m.lifecycle(items, "postmarket")
book = m.load("lifecycle.json", {})
assert sorted(e["t"] for e in book["log"]) == ["DOWN", "QQQ", "UP"], book["log"]
assert next(e for e in book["log"] if e["t"] == "QQQ")["fund"] is True
at(days[0], 18, 10)
m.lifecycle(items, "postmarket")
assert len(m.load("lifecycle.json", {})["log"]) == 3                      # once per session, not every hourly run
at(dt.date(2027, 1, 9), 12, 0)                                            # a Saturday: nothing logged
m.lifecycle(items, "closed")
assert len(m.load("lifecycle.json", {})["log"]) == 3

# 20 sessions later every horizon is scored, market-adjusted, in the mood's direction
for k in range(1, 21):
    at(days[k], 17, 10)
    s = m.lifecycle([], "postmarket")
e = {x["t"]: x for x in m.load("lifecycle.json", {})["log"]}
assert all(f"x{h}" in e["UP"] for h in m.LIFE_HORIZONS)
assert e["UP"]["x1"] > 0.019 and e["UP"]["x20"] > 0.5                    # bullish and beat SPY: a hit
assert e["DOWN"]["x1"] > 0.019 and e["DOWN"]["x5"] > 0                   # bearish and lagged SPY: also a hit
assert abs(e["QQQ"]["x5"]) < 1e-6                                       # moved with the market: no credit either way
st = {r["k"]: r["h"] for r in s["stage"]}
assert st["Emergence"]["1"]["hit"] == 1.0 and st["Euphoria"]["20"]["n"] == 1 and st["Dormancy"]["1"]["n"] == 0
assert {r["k"]: r["h"] for r in s["kind"]}["Fund"]["5"]["n"] == 1
assert {r["k"]: r["h"] for r in s["chatter"]}["25–49"]["1"]["n"] == 1
assert {r["k"]: r["h"] for r in s["strength"]}["Strong"]["1"]["n"] == 1
assert s["all"]["10"]["n"] == 3 and s["days"] == 1

# scoring fetches prices once per session, not on every hourly run
n = len(calls)
at(days[20], 18, 10)
m.lifecycle([], "postmarket")
assert len(calls) == n, "re-fetched prices on a second run the same evening"
print("ALL LIFECYCLE CHECKS PASSED")
