#!/usr/bin/env python3
"""Offline check of the Dec 26 rule changes: priced in is measured in the crowd's direction (a big move against the
crowd blocks riding it), and index funds are never traded (still scored elsewhere)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inrtia as m  # noqa: E402

base = {"phase": "Acceleration", "ratio": 2.0, "vel": 0.1, "s": 0.5, "move_n": 0.4, "priced": 0.4, "mom5": 0.02,
        "mom10": 0.02, "mom_prev": 0.0, "AAI": 60, "fear": 0, "ret1": 0.0, "close": 10, "low3": 9, "accel": 0.1, "age": 1,
        "earn": None}
S = lambda **k: [s for s, _ in m.setups({**base, **k})]
assert "FOMO" in S()                                                 # MSTR-like: crowd excited, price mildly up
assert "FOMO" not in S(move_n=1.6, priced=1.6)                       # already priced in the crowd's way
assert "FOMO" not in S(move_n=-1.2, priced=1.2, mom5=-0.05)          # price falling hard against the excitement
assert "FOMO" in S(move_n=-0.5, priced=0.5, mom5=-0.01)              # a small dip against the crowd is fine
fear = dict(s=-0.8, vel=-0.1)
assert "FEAR CASCADE" in S(**fear, move_n=-0.3, priced=0.3, mom5=-0.01)
assert "FEAR CASCADE" not in S(**fear, move_n=1.48, priced=1.48, mom5=0.06)   # QQQ on Dec 23: up 6% while panicking
assert "FEAR CASCADE" not in S(**fear, move_n=-1.6, priced=1.6, mom5=-0.08)   # already fallen a lot: priced in
assert "QQQ" in m.FUNDS and "SPY" in m.FUNDS and "MSTR" not in m.FUNDS
print("ALL RULE CHECKS PASSED")
