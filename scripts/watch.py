#!/usr/bin/env python3
"""
INRTIA - 1-minute paper-trading watcher.

Runs as one long GitHub Actions job during market hours (GitHub caps a job at 6 hours, so a second
watcher takes over for the rest of the day). Every minute it:
  1. pulls the latest data (the main job still rebuilds signals every 15 minutes),
  2. checks every open paper trade against live quotes: stop, target, trailing stop, time limit, end of day,
  3. opens new paper trades for setups that just turned into "Buy", at the live ask.
It saves forward.json and pushes only when a trade opens or closes, plus a price refresh every 15 minutes.
While it runs, the main job leaves paper trading to it, so they never write the same file.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / "scripts"))
import inrtia as m  # noqa: E402
import notify  # noqa: E402  (phone alerts; does nothing without the NTFY_TOPIC secret)

MAX_RUN = dt.timedelta(hours=5, minutes=40)   # GitHub's limit is 6 hours per job
STOP_AT = 16 * 60 + 5                          # 4:05 PM ET


def git(*args, check=False):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=check)


def sync():
    """Make the working copy exactly match the latest pushed data (our unpushed changes are recomputed anyway)."""
    git("fetch", "-q", "origin", "main")
    git("reset", "-q", "--hard", "origin/main")


def push(msg):
    git("add", "data/forward.json")
    if git("diff", "--cached", "--quiet").returncode == 0:
        return True
    git("commit", "-q", "-m", msg)
    r = git("push", "-q", "origin", "HEAD:main")
    if r.returncode != 0:
        m.log("watcher: push rejected (another job pushed first); recomputing next minute")
        return False
    return True


def config():
    cfg = dict(m.DEFAULT_CFG)
    cfg.update({k: v for k, v in (m.load("config.json", {}) or {}).items() if k in m.DEFAULT_CFG})
    m.CFG.update(cfg)
    return cfg


def remember(fw, mem):
    """Keep each open trade's running high, trail state and buzz peak between minutes (not every minute is pushed)."""
    for p in fw["open"]:
        mem[p["symbol"] + p["opened"]] = {"peak": p.get("peak"), "armed": p.get("armed"), "heat": p.get("heat")}


def restore(fw, mem):
    for p in fw["open"]:
        r = mem.get(p["symbol"] + p["opened"])
        if not r:
            continue
        if r["peak"] is not None:
            p["peak"] = max(p.get("peak") or 0, r["peak"])
        if r["armed"]:
            p["armed"] = True
        if r["heat"] is not None:
            p["heat"] = max(p.get("heat") or 0, r["heat"])


def fingerprint(fw):
    return json.dumps([sorted(p["symbol"] + p["opened"] for p in fw["open"]), len(fw["closed"])])


def main():
    git("config", "user.name", "inrtia-bot")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    started = dt.datetime.now(m.ET)
    m.NOW = started
    state, sess, _ = m.market_clock()
    mins = started.hour * 60 + started.minute
    if sess != started.date() or mins >= STOP_AT:
        m.log(f"watcher: no session today ({state}, next {sess}); nothing to do")
        return
    deadline = min(started + MAX_RUN, started.replace(hour=STOP_AT // 60, minute=STOP_AT % 60, second=0, microsecond=0))
    m.log(f"watcher: running until {deadline:%H:%M} ET")
    ape, ape_at, clock_at, refresh_at, mem, seen = {}, None, started, None, {}, set()
    while True:
        now = dt.datetime.now(m.ET)
        if now >= deadline:
            break
        m.NOW = now
        try:
            sync()
            cfg = config()
            if (now - clock_at).total_seconds() >= 300:
                state, sess, _ = m.market_clock()
                clock_at = now
            if ape_at is None or (now - ape_at).total_seconds() >= 600:
                ape = m.collect_apewisdom() or ape
                ape_at = now
            sig = m.load("signals.json", {})
            items = sig.get("items", []) if sig.get("session") == m.d2s(sess) else []
            before = m.load("forward.json", {"open": [], "closed": []})
            restore(before, mem)
            m.save("forward.json", before)          # forward() reads the file, so give it the restored state
            fw = m.forward(cfg, items, ape, state, sess, step=1)
            remember(fw, mem)
            changed = fingerprint(fw) != fingerprint(before)
            if changed:
                notify.trade_events(before, fw, seen)
            due = fw["open"] and (refresh_at is None or (now - refresh_at).total_seconds() >= 900)
            if changed or due:
                m.save("forward.json", fw)
                if push(f"paper trades {now:%Y-%m-%d %H:%M} ET"):
                    refresh_at = now
        except Exception as e:   # never let one bad minute stop the watcher
            m.log(f"watcher: {type(e).__name__}: {e}")
        time.sleep(max(1, 60 - dt.datetime.now(m.ET).second))
    m.log("watcher: done")


if __name__ == "__main__":
    main()
