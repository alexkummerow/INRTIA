#!/usr/bin/env python3
"""Offline check of the Bluesky reading pool: posts wait across runs until a stock has 3, are read once,
expire after 3 hours, never include non-stocks, and replies in odd shapes still parse."""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
tmp = Path(tempfile.mkdtemp())
import crowd_reader as c  # noqa: E402
c.KEY = "test"
import bluesky_reader as b  # noqa: E402
b.PENDING = tmp / ".cache" / "pending.json"
known = {"NVDA", "MU"}
asked = []


def fake(prompt):
    ts = [l.split()[1] for l in prompt.splitlines() if l.startswith("### ")]
    asked.append(ts)
    body = ",".join(f'"${t}": {{"n": 3, "mood": 0.5, "calls": 0.6, "puts": 0.1, "fear": 0.1, "excitement": 0.7, '
                    f'"lean": "calls", "story": "test"}}' for t in ts)
    return {"content": [{"type": "text", "text": "```json\n{" + body + "}\n```"}], "usage": {"input_tokens": 10, "output_tokens": 5},
            "stop_reason": "end_turn"}


def run(end, posts):
    w = b.Window()
    for t, text in posts:
        w.sampler.add(t, text)
    s, pool = b.pending_sampler(w, end, known)
    sent = []
    out = c.read(s, tmp, end, min_posts=3, call=fake, only=known, sent=sent)
    b.save_pending(pool, sent)
    return out, json.loads(b.PENDING.read_text())


t0 = datetime(2027, 1, 4, 15, tzinfo=timezone.utc)
out, pool = run(t0, [("NVDA", "buying calls"), ("NVDA", "calls"), ("ANT", "x"), ("ANT", "y"), ("ANT", "z")])
assert not out and len(pool["NVDA"]) == 2 and "ANT" not in pool, pool      # 2 posts: waits; ANT isn't a stock
out, pool = run(t0 + timedelta(minutes=15), [("NVDA", "loaded more calls"), ("MU", "puts")])
assert list(out) == ["NVDA"] and "NVDA" not in pool and len(pool["MU"]) == 1, (out, pool)   # 3 across runs: read once
out, pool = run(t0 + timedelta(hours=4), [("MU", "a")])
assert len(pool["MU"]) == 1 and not out, pool                                 # MU's old post expired after 3 hours
assert asked == [["NVDA"]]
print("ALL BLUESKY POOL CHECKS PASSED")
