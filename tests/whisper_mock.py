#!/usr/bin/env python3
"""Offline check of whispers: found, logged, graduated at the comment minimum, faded, and alerted."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import inrtia as m  # noqa: E402
import notify  # noqa: E402

m.DATA = Path(tempfile.mkdtemp())
sent = []
notify.send = lambda title, msg, **k: sent.append((title, msg)) or True
cfg = {"min_comments": 10}


def item(t, c, prev, ratio=1.3, mood=0.4, setup=None, status="skip", d=1):
    return {"t": t, "comments": c, "comments_prev": prev, "ratio": ratio, "mood_raw": mood, "phase": "Emergence",
            "setup": setup, "status": status, "dir": d}


d1, d2, d3 = dt.date(2027, 1, 4), dt.date(2027, 1, 5), dt.date(2027, 1, 15)
top, st, gr = m.whispers([item("PLTR", 6, 2), item("AMD", 2, 1), item("AAPL", 5, 6), item("CRWD", 4, 3, ratio=0.8),
                          item("SOFI", 8, 4, mood=-0.5)], d1, cfg)
assert [w["t"] for w in top] == ["PLTR", "SOFI"], top     # AMD too few, AAPL falling, CRWD below normal
assert top[1]["lean"] == "fearful" and st["tracked"] == 2 and not gr
top, st, gr = m.whispers([item("PLTR", 12, 6, setup="FOMO", status="prep"), item("SOFI", 9, 8)], d2, cfg)
assert [e["t"] for e in gr] == ["PLTR"] and gr[0]["days"] == 1 and st["graduated"] == 1 and st["became_signal"] == 1
assert [w["t"] for w in top] == ["SOFI"] and top[0]["since"] == "2027-01-04"
notify.graduated(gr[0], 10)
assert "PLTR: whisper became a conversation" == sent[-1][0] and "FOMO Call, set for the open" in sent[-1][1], sent
top, st, gr = m.whispers([], d3, cfg)     # SOFI quiet for 10 days: faded
assert st["faded"] == 1 and st["graduated"] == 1 and not top
notify.briefing([], "Mon Jan 4", [{"t": "SOFI", "comments": 8, "prev": 4}])
assert "Whispers: SOFI (8, was 4)" in sent[-1][1], sent[-1]
print("ALL WHISPER CHECKS PASSED")
