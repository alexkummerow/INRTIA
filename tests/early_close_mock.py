#!/usr/bin/env python3
"""Offline check of early-close days (Christmas Eve, 1:00 PM): the calendar's closing time is read from Tradier,
and every same-day deadline moves up with it: no new trades after 12:00, sell by 12:50, the shadow day exit and
the 'market closed' fallbacks follow the real close. Normal days are unchanged."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inrtia as m  # noqa: E402

m.DATA, m.TOKEN = tempfile.mkdtemp(), "test"
cfg = dict(m.DEFAULT_CFG)


def cal(path, **q):
    if path == "/markets/calendar":
        days = [{"date": "2026-12-23", "status": "open", "open": {"start": "09:30", "end": "16:00"}},
                {"date": "2026-12-24", "status": "open", "description": "Market is open (early close)",
                 "open": {"start": "09:30", "end": "13:00"}},
                {"date": "2026-12-25", "status": "closed", "description": "Christmas Day"}]
        return {"calendar": {"days": {"day": days}}}
    return {"clock": {}}            # no live clock: the fallback must use the calendar's close


m.tradier = cal
m.NOW = dt.datetime(2026, 12, 24, 13, 30, tzinfo=m.ET)
state, sess, _ = m.market_clock()
assert m.close_min(dt.date(2026, 12, 24)) == 780 and m.close_min(dt.date(2026, 12, 23)) == 960
assert state == "postmarket", state                               # 1:30 PM on Christmas Eve: already closed
assert sess == dt.date(2026, 12, 28), sess                         # Christmas and the weekend skipped
assert m.until_min(cfg, dt.date(2026, 12, 24)) == 12 * 60          # no new trades after 12:00
assert m.flat_min(cfg, dt.date(2026, 12, 24)) == 12 * 60 + 50      # everything sold by 12:50
assert m.flat_min(cfg, dt.date(2026, 12, 23)) == 15 * 60 + 50      # a normal day is unchanged
m.NOW = dt.datetime(2026, 12, 24, 11, 0, tzinfo=m.ET)
assert m.market_clock()[0] == "open"

PRICE = {"XC": 2.10, "X": 101.0}
m.quotes = lambda syms: {s: {"bid": PRICE[s], "last": PRICE[s]} for s in syms if s in PRICE}
trade = {"t": "X", "dir": 1, "setup": "FOMO", "symbol": "XC", "strike": 100, "type": "call", "exp": "2027-01-08", "n": 1,
         "entry": 2.00, "bid": 2.00, "opened": "2026-12-24T10:00-05:00", "stock_stop": 97.0}


def watch(h, mi, st="open"):
    m.NOW = dt.datetime(2026, 12, 24, h, mi, tzinfo=m.ET)
    fw = m.forward(cfg, [], {}, st, m.NOW.date(), step=1)
    m.save("forward.json", fw)
    return fw


m.save("forward.json", {"open": [dict(trade)], "closed": []})
assert not watch(12, 45)["closed"]                                 # 12:45: still holding
fw = watch(12, 50)
assert fw["closed"] and fw["closed"][0]["reason"] == "End of day", fw   # sold at 12:50, before the 1:00 close

# if the watcher missed it, the after-close run closes it at the last price, on the same day, not after Christmas
m.save("forward.json", {"open": [dict(trade, bid=2.05)], "closed": []})
m.NOW = dt.datetime(2026, 12, 24, 13, 10, tzinfo=m.ET)
fw = m.forward(cfg, [], {}, "postmarket", dt.date(2026, 12, 28))
assert fw["closed"] and fw["closed"][0]["reason"] == "Market closed before exit" and fw["closed"][0]["exit"] == 2.05

# the shadow same-day exit uses the early close too
m.save("forward.json", {"open": [dict(trade)], "closed": []})
m.save("shadow.json", {"trades": []})
crowd = [{"t": "X", "setup": "FOMO", "dir": 1, "ambig": False, "phase": "Emergence", "checks": {"score": True}}]
m.NOW = dt.datetime(2026, 12, 24, 12, 20, tzinfo=m.ET)
sh = m.shadow(cfg, crowd, "open", m.NOW.date())
assert sh["trades"][0]["day"]["exit"] is None
m.NOW = dt.datetime(2026, 12, 24, 12, 40, tzinfo=m.ET)
sh = m.shadow(cfg, crowd, "open", m.NOW.date())
assert sh["trades"][0]["day"]["reason"] == "End of day"
print("ALL EARLY-CLOSE CHECKS PASSED")
