#!/usr/bin/env python3
"""Offline check of the signal accuracy scoreboard: logged once, scored at the session close and the next close."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inrtia as m  # noqa: E402

m.DATA, m.TOKEN = tempfile.mkdtemp(), "test"
PX = {"GM": [("2026-12-18", 0, 0, 0, 84.0, 0), ("2026-12-21", 0, 0, 0, 91.0, 0), ("2026-12-22", 0, 0, 0, 92.0, 0)],
      "SOFI": [("2026-12-21", 0, 0, 0, 31.0, 0), ("2026-12-22", 0, 0, 0, 30.0, 0)]}
m.history = lambda t, start: PX.get(t, [])
gm = {"t": "GM", "dir": 1, "setup": "FOMO", "status": "prep", "close": 84.0, "phase": "Acceleration"}
sofi = {"t": "SOFI", "dir": -1, "setup": "FEAR CASCADE", "status": "wait", "close": 30.5}
mixed = {"t": "MSTR", "dir": 0, "setup": None, "ambig": True, "status": "skip", "close": 100}
d21, d22 = dt.date(2026, 12, 21), dt.date(2026, 12, 22)

m.NOW = dt.datetime(2026, 12, 20, 21, 0, tzinfo=m.ET)        # Sunday night: signals for Monday
a = m.accuracy([gm, mixed], d21)
assert a["all"]["n"] == 0 and a["pending"] == 1                # logged, MSTR (no direction) skipped
m.NOW = dt.datetime(2026, 12, 21, 10, 0, tzinfo=m.ET)        # Monday: same signals again, SOFI new
a = m.accuracy([{**gm, "close": 88.0}, sofi], d21)
assert a["pending"] == 2 and a["all"]["n"] == 0                # GM not logged twice; Monday not over yet
m.NOW = dt.datetime(2026, 12, 22, 9, 0, tzinfo=m.ET)         # Tuesday: Monday's close is in
a = m.accuracy([], d22)
assert a["all"]["n"] == 2 and a["all"]["right"] == 1, a        # GM call right (+8.3%); SOFI put wrong by the close (+1.6%)
assert a["calls"]["right"] == 1 and a["puts"]["right"] == 0
assert a["all"]["n_next"] == 2 and a["all"]["right_next"] == 2 and a["recent"][0]["t"] in ("GM", "SOFI")
g = next(r for r in a["recent"] if r["t"] == "GM")
assert abs(g["day"] - (91 / 84 - 1)) < 1e-3, g                  # measured from the price when the signal first appeared
print("ALL ACCURACY CHECKS PASSED")
