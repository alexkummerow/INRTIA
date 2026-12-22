#!/usr/bin/env python3
"""Offline check of the exit rules: stock stop (calls and puts), option backstop, +20% arm with an 8% trail."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inrtia as m  # noqa: E402

m.DATA, m.TOKEN = tempfile.mkdtemp(), "test"
cfg = dict(m.DEFAULT_CFG)
m.NOW = dt.datetime(2027, 1, 5, 11, 0, tzinfo=m.ET)
lvl = m.stock_stop_level(100.0, 1, 0.60, cfg)
assert abs(lvl - (100 * (1 - 0.75 * 0.60 / 252 ** 0.5))) < 0.01, lvl          # about $97.17 for a 60%-vol stock
assert m.stock_stop_level(100.0, -1, 0.60, cfg) > 100                           # a put's stop sits above


def pos(t, d, **k):
    return {"t": t, "dir": d, "symbol": t + "OPT", "n": 1, "entry": 2.00, "bid": 1.95, "opened": "2027-01-05T10:00-05:00",
            "stock_stop": m.stock_stop_level(100.0, d, 0.60, cfg), **k}


def step(p, bid, spot):
    m.quotes = lambda syms: {p["symbol"]: {"bid": bid}, p["t"]: {"last": spot}}
    m.save("forward.json", {"open": [p], "closed": []})
    fw = m.forward(cfg, [], {}, "open", m.NOW.date(), step=1)
    return fw["closed"][-1]["reason"] if fw["closed"] else None, (fw["open"] or [None])[0]


assert step(pos("A", 1), 1.75, 98.0)[0] is None                    # option -12.5%: old -10% stop would have sold; now holds
assert step(pos("B", 1), 1.70, 97.0)[0] == "Stock stop"            # stock 3% down: the thesis is wrong
assert step(pos("C", -1), 1.70, 103.0)[0] == "Stock stop"          # put: stock 3% up
assert step(pos("D", 1), 1.25, 99.0)[0] == "Stop"                  # option -37.5%: backstop
r, p = step(pos("E", 1), 2.50, 102.0); assert r is None and p["armed"]     # +25%: armed, let it run
p["peak"] = 2.60
assert step(p, 2.45, 101.0)[0] is None                             # -5.8% from the high: holds (old 3% trail sold)
assert step(p, 2.38, 100.5)[0] == "Trailing stop"                  # -8.5% from the high: sells
q = pos("F", 1, armed=True, peak=2.60)
assert step(q, 2.50, 96.0)[0] is None                              # once armed, the stock stop no longer applies
print("ALL EXIT RULE CHECKS PASSED")
