"""Offline test for scripts/watch.py: runs the fake market from tests/mock_run.py, then the 1-minute watcher
against a scratch git remote, with a fake clock.

Usage: python3 tests/watch_mock.py   (takes a couple of minutes: it runs mock_run.py first)
"""
import datetime as dt, importlib.util, io, contextlib, json, os, runpy, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    g = runpy.run_path(os.path.join(HERE, "mock_run.py"))
m, NOW_HOLDER, ET, WORK = g["m"], g["NOW_HOLDER"], g["ET"], g["WORK"]
os.chdir(WORK)
REMOTE = "/tmp/inrtia-watch-remote.git"
sh = lambda *a: subprocess.run(a, check=True, capture_output=True, text=True).stdout
subprocess.run(["rm", "-rf", REMOTE, ".git"])
sh("git", "init", "-q", "--bare", "-b", "main", REMOTE)
sh("git", "init", "-q", "-b", "main"); sh("git", "config", "user.email", "t@t"); sh("git", "config", "user.name", "t")
sh("git", "remote", "add", "origin", REMOTE)

CLOCK = {"t": dt.datetime(2026, 12, 17, 10, 0, tzinfo=ET)}
def set_clock(t):
    CLOCK["t"] = t; NOW_HOLDER["now"] = t; m.NOW = t

# 1) main job at 10:00 builds signals; the watcher is "running", so main must not trade
set_clock(CLOCK["t"])
os.environ["WATCHER_ACTIVE"] = "1"
os.environ["INRTIA_ENGINE"] = "0"   # the engine itself is tested in engine_mock.py
m.save("forward.json", {"open": [], "closed": []})
with contextlib.redirect_stdout(buf):
    m.main()
assert m.load("forward.json", {})["open"] == [], "main job traded while the watcher was running"
sig = m.load("signals.json", {})
cand = [i for i in sig["items"] if i.get("contract") and i.get("plan")]
assert cand, "no item with a contract in the fake market"
for i in sig["items"]:
    i["status"] = "skip"
cand[0]["status"] = "go"          # force one Buy so the watcher has something to open
m.save("signals.json", sig)
sh("git", "add", "-A"); sh("git", "commit", "-q", "-m", "start"); sh("git", "push", "-q", "origin", "main")

# capture phone alerts instead of sending them
import notify
SENT = []
notify.TOPIC = "test-topic"
notify.send = lambda title, message, priority=3, tags="", view="today": SENT.append((title, message)) or True

# 2) the watcher, with a fake clock that moves one minute per sleep
sys.modules["inrtia"] = m
spec = importlib.util.spec_from_file_location("watch", os.path.join(WORK, "scripts", "watch.py"))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
class FakeDT(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return CLOCK["t"]
class FakeDTmod:
    datetime, timedelta = FakeDT, dt.timedelta
w.dt = FakeDTmod
w.time.sleep = lambda s: set_clock(CLOCK["t"] + dt.timedelta(seconds=s))
w.MAX_RUN = dt.timedelta(minutes=25)
set_clock(dt.datetime(2026, 12, 17, 10, 1, tzinfo=ET))
with contextlib.redirect_stdout(buf):
    w.main()
sh("git", "fetch", "-q", "origin"); sh("git", "reset", "-q", "--hard", "origin/main")
fw = m.load("forward.json", {})
trades = fw["open"] + fw["closed"]
print("after 25 minutes:", [(p["t"], p["entry"], p.get("peak"), p.get("reason")) for p in trades])
assert len(trades) == 1 and trades[0]["t"] == cand[0]["t"], trades
bought = [t for t, _ in SENT if t.startswith("Bought")]
print("alerts so far:", [t for t, _ in SENT])
assert len(bought) == 1, SENT                       # one alert per trade, not one per minute
log = sh("git", "log", "--format=%s", "origin/main").splitlines()
print("commits pushed by the watcher:", len([l for l in log if l.startswith("paper trades")]))
assert any(l.startswith("paper trades") for l in log)

# 3) end of day: an open intraday trade must close on the 15:50 check, a multi-day one must stay open
fw = m.load("forward.json", {})
if fw["closed"]:                      # make sure there is an open intraday trade
    p = dict(fw["closed"][-1]); [p.pop(k, None) for k in ("exit", "closed", "reason", "pnl", "ret")]
    fw = {"open": [p], "closed": []}
base = fw["open"][0]
for k in ("armed", "peak", "heat", "exit_by"):
    base.pop(k, None)
intraday = dict(base, opened="2026-12-17T14:00-05:00", setup="FOMO")
multi = dict(base, opened="2026-12-17T10:30-05:00", exit_by="2026-12-22", setup="EARNINGS RUN-UP")
fw = {"open": [intraday, multi], "closed": []}
c = m.load("config.json", {}); c.update(sl=0.99, tp=50, hold_minutes=999)   # only the clock can close them
m.save("config.json", c)
m.save("forward.json", fw); sh("git", "add", "-A"); sh("git", "commit", "-qm", "eod setup"); sh("git", "push", "-q", "origin", "main")
m.save("signals.json", dict(sig, items=[]))
sh("git", "commit", "-qam", "no new signals"); sh("git", "push", "-q", "origin", "main")
set_clock(dt.datetime(2026, 12, 17, 15, 44, tzinfo=ET))
w.MAX_RUN = dt.timedelta(minutes=12)
cfg = w.config(); cfg_sl = m.CFG
with contextlib.redirect_stdout(buf):
    w.main()
sh("git", "fetch", "-q", "origin"); sh("git", "reset", "-q", "--hard", "origin/main")
fw = m.load("forward.json", {})
eod = [p for p in fw["closed"] if p.get("reason") == "End of day"]
print("end of day:", [(p["t"], p["closed"][11:16], p["reason"]) for p in fw["closed"]], "| still open:", [p.get("setup") for p in fw["open"]])
assert eod and eod[0]["closed"][11:16] == "15:50", fw["closed"]
assert [p["setup"] for p in fw["open"]] == ["EARNINGS RUN-UP"]
closed = [t for t, _ in SENT if t.startswith("Closed")]
assert closed, SENT
print("closed alert:", closed[-1])

# 4) morning briefing once (premarket, from 8:00 ET) and daily recap once (after 4:05 PM ET)
SENT.clear()
m.save("notify.json", {})
set_clock(dt.datetime(2026, 12, 18, 7, 45, tzinfo=ET)); m.alerts("premarket", dt.date(2026, 12, 18), sig["items"])
assert not SENT                                      # too early
set_clock(dt.datetime(2026, 12, 18, 8, 15, tzinfo=ET)); m.alerts("premarket", dt.date(2026, 12, 18), sig["items"])
set_clock(dt.datetime(2026, 12, 18, 8, 30, tzinfo=ET)); m.alerts("premarket", dt.date(2026, 12, 18), sig["items"])
assert len(SENT) == 1 and "INRTIA" in SENT[0][0], SENT
print("briefing:", SENT[0][0])
fw = m.load("forward.json", {})
for p in fw["closed"]:
    p["closed"] = "2026-12-18T15:50-05:00"
m.save("forward.json", fw)
set_clock(dt.datetime(2026, 12, 18, 16, 15, tzinfo=ET)); m.alerts("postmarket", dt.date(2026, 12, 21), [])
set_clock(dt.datetime(2026, 12, 18, 16, 30, tzinfo=ET)); m.alerts("postmarket", dt.date(2026, 12, 21), [])
recaps = [x for x in SENT if x[0] == "INRTIA daily recap"]
assert len(recaps) == 1, SENT
print("recap:", recaps[0][1].replace(chr(10), " | "))
print("ALL WATCHER CHECKS PASSED")
