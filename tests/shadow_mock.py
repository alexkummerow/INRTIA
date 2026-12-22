#!/usr/bin/env python3
"""Offline check of the shadow exits: they hold through a price dip while the crowd backs the trade, sell when the
crowd turns, keep the backstop, sell same-day / multi-day versions at the right time, and never touch forward.json."""
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inrtia as m  # noqa: E402

m.DATA, m.TOKEN = tempfile.mkdtemp(), "test"
cfg = dict(m.DEFAULT_CFG)
PRICE = {}
m.quotes = lambda syms: {s: {"bid": PRICE[s]} for s in syms if s in PRICE}


def trade(t, entry=3.60, opened="2027-01-05T10:43-05:00", exp="2027-01-14", **k):
    return {"t": t, "dir": 1, "setup": "FOMO", "symbol": t + "C", "strike": 60, "type": "call", "exp": exp, "n": 1,
            "entry": entry, "bid": entry - 0.2, "opened": opened, **k}


def crowd(t, **k):
    return {"t": t, "setup": "FOMO", "dir": 1, "ambig": False, "phase": "Emergence", "checks": {"score": True}, **k}


def run(when, items, state="open"):
    m.NOW = dt.datetime.fromisoformat(when).replace(tzinfo=m.ET)
    return m.shadow(cfg, items, state, m.NOW.date())


def rec(sh, t):
    return next(r for r in sh["trades"] if r["t"] == t)


# today's MSTR: the real trade hit its stock stop at the low; the crowd never turned
real = trade("MSTR")
closed = dict(real, exit=2.32, closed="2027-01-05T11:48-05:00", reason="Stock stop", pnl=-129.3, ret=-0.3592)
m.save("forward.json", {"open": [], "closed": [closed]})
before = json.dumps(m.load("forward.json", {}), sort_keys=True)
PRICE["MSTRC"] = 2.50
sh = run("2027-01-05 11:50", [crowd("MSTR")])
assert rec(sh, "MSTR")["day"]["exit"] is None and rec(sh, "MSTR")["multi"]["exit"] is None   # -31%: still holding
PRICE["MSTRC"] = 2.30
sh = run("2027-01-05 12:05", [crowd("MSTR")])
assert rec(sh, "MSTR")["day"]["reason"] == "Backstop"            # -36%: the backstop still applies to shadows
assert json.dumps(m.load("forward.json", {}), sort_keys=True) == before   # never changes the real trades

# a dip the crowd shrugs off: same-day version sells at the last check before 3:50, multi-day keeps holding
m.save("shadow.json", {"trades": []})
m.save("forward.json", {"open": [], "closed": [dict(closed, symbol="AC", t="A")]})
PRICE["AC"] = 2.60
run("2027-01-05 12:00", [crowd("A")])
PRICE["AC"] = 3.45
sh = run("2027-01-05 15:20", [crowd("A")])
assert rec(sh, "A")["day"]["exit"] is None                       # 15:20 + 15 < 15:50: not the last check yet
sh = run("2027-01-05 15:40", [crowd("A")])
r = rec(sh, "A")
assert r["day"]["reason"] == "End of day" and r["day"]["exit"] == 3.45 and r["multi"]["exit"] is None
PRICE["AC"] = 4.40
sh = run("2027-01-06 10:30", [crowd("A", phase="Euphoria")])     # next day: the late crowd arrives
r = rec(sh, "A")
assert r["multi"]["reason"] == "Crowd peaked" and r["multi"]["pnl"] > 0, r["multi"]
s = sh["summary"]
assert s["actual"]["n"] == s["day"]["n"] == s["multi"]["n"] == 1 and s["multi"]["total"] > s["day"]["total"] > s["actual"]["total"]

# the crowd turning sells; a flipped, faded or cooled crowd counts too
assert m.crowd_turned(None, 1) == "Crowd faded"
assert m.crowd_turned(crowd("X", dir=-1, setup="FEAR CASCADE"), 1) == "Crowd turned"
assert m.crowd_turned(crowd("X", ambig=True), 1) == "Crowd turned"
assert m.crowd_turned(crowd("X", checks={"score": False}), 1) == "Crowd cooled"
assert m.crowd_turned(crowd("X", phase="Exhaustion"), 1) == "Crowd peaked"
assert m.crowd_turned(crowd("X", checks={"score": True, "contract": False}), 1) is None   # a wide spread isn't the crowd

# multi-day: sold at the end of the 3rd session; a missed check closes at the last price; weekends don't count
m.save("shadow.json", {"trades": []})
m.save("forward.json", {"open": [trade("B", opened="2027-01-07T10:00-05:00", exp="2027-01-29")], "closed": []})  # Thursday
PRICE["BC"] = 3.80
run("2027-01-07 10:15", [crowd("B")])
run("2027-01-08 15:40", [crowd("B")])                            # Friday, 2nd session: the multi-day version holds
sh = run("2027-01-11 15:20", [crowd("B")])                       # Monday, 3rd session, not the last check yet
assert rec(sh, "B")["multi"]["exit"] is None and rec(sh, "B")["day"]["reason"] == "Market closed before exit"
sh = run("2027-01-11 15:40", [crowd("B")])
assert rec(sh, "B")["multi"]["reason"] == "Day limit"

# near expiration, and a missed day for the same-day version once the market reopens
m.save("shadow.json", {"trades": []})
m.save("forward.json", {"open": [trade("C", opened="2027-01-05T10:00-05:00", exp="2027-01-07")], "closed": []})
PRICE["CC"] = 3.70
run("2027-01-05 10:15", [crowd("C")])
sh = run("2027-01-05 15:40", [crowd("C")])
assert rec(sh, "C")["multi"]["reason"] == "Near expiration"
m.save("shadow.json", {"trades": []})
m.save("forward.json", {"open": [trade("D", opened="2027-01-05T10:00-05:00")], "closed": []})
PRICE["DC"] = 3.30
run("2027-01-05 10:15", [crowd("D")])
PRICE["DC"] = 9.99
sh = run("2027-01-06 09:45", [crowd("D")])                       # never re-priced on a later day
assert rec(sh, "D")["day"]["exit"] == 3.30 and rec(sh, "D")["day"]["reason"] == "Market closed before exit"

# no crowd data (e.g. Tradier down): only the backstop and time rules act, never a false "crowd faded"
m.save("shadow.json", {"trades": []})
m.save("forward.json", {"open": [trade("E")], "closed": []})
PRICE["EC"] = 3.50
sh = run("2027-01-05 11:00", [])
assert rec(sh, "E")["day"]["exit"] is None
print("shadow exits: all checks passed")
