#!/usr/bin/env python3
"""Offline check of the watcher's engine runner: it runs a (fake) engine in its own worktree,
commits the engine's data and pushes it, even when another job pushed in the meantime."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp())
remote, work, other = tmp / "remote.git", tmp / "work", tmp / "other"


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, capture_output=True, text=True, check=True).stdout


run("git", "init", "-q", "--bare", "-b", "main", str(remote))
run("git", "clone", "-q", str(remote), str(work))
(work / "scripts").mkdir()
(work / "data").mkdir()
shutil.copy(SRC / "scripts" / "watch.py", work / "scripts" / "watch.py")
(work / "scripts" / "inrtia.py").write_text(
    "import os, json, datetime as dt\n"
    "ET = dt.timezone(dt.timedelta(hours=-5))\nNOW = None\n"
    "def log(*a): print(*a)\n"
    "if __name__ == '__main__':\n"
    "    assert os.environ.get('WATCHER_ACTIVE') == '1'\n"
    "    json.dump({'generated': 'fresh'}, open('data/signals.json', 'w'))\n")
(work / "scripts" / "notify.py").write_text("")
(work / "data" / "forward.json").write_text("{}")
for c in (["config", "user.name", "t"], ["config", "user.email", "t@t"], ["add", "."], ["commit", "-q", "-m", "init"], ["push", "-q", "origin", "main"]):
    run("git", *c, cwd=work)

# another job pushes while the engine is running
run("git", "clone", "-q", str(remote), str(other))
(other / "data" / "bluesky.json").write_text("{}")
for c in (["config", "user.name", "t"], ["config", "user.email", "t@t"], ["add", "."], ["commit", "-q", "-m", "bluesky"], ["push", "-q", "origin", "main"]):
    run("git", *c, cwd=other)

os.chdir(work)
sys.path.insert(0, str(work / "scripts"))
os.environ["TMPDIR"] = str(tmp)
import importlib  # noqa: E402
tempfile.tempdir = str(tmp)
w = importlib.import_module("watch")
w.ENGINE_DIR = tmp / "engine"
run("git", "fetch", "-q", "origin", cwd=work)
e = w.Engine()
e.start()
assert e.poll(wait=True) is False
log = run("git", "--git-dir", str(remote), "log", "--format=%s", "main")
assert log.splitlines()[0].startswith("data "), log
assert "bluesky" in log, log
assert run("git", "--git-dir", str(remote), "show", "main:data/signals.json").strip() == '{"generated": "fresh"}'
# second run reuses the worktree and has nothing new to push
e.start()
assert e.poll(wait=True) is False
print("ALL ENGINE CHECKS PASSED")
shutil.rmtree(tmp, ignore_errors=True)
