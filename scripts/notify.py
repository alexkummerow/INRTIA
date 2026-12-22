"""
INRTIA - phone alerts through ntfy (https://ntfy.sh), free, no account.

Setup: install the ntfy app, subscribe to a hard-to-guess topic name, and save that name as the
GitHub secret NTFY_TOPIC. Anyone who knows the topic name can read the alerts, so treat it like a password.
Without the secret, nothing is sent and everything else works as normal.

Alerts: morning briefing, paper trade opened, paper trade closed, daily recap, and job failures
(those are sent straight from the workflow files).
"""
import json
import os
import urllib.request
from pathlib import Path

TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
ROOT = Path(__file__).resolve().parent.parent


def page_url():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return ""


def send(title, message, priority=3, tags="", view="today"):
    """Sends one alert. Never raises: a failed alert must not stop trading or data collection."""
    if not TOPIC:
        return False
    headers = {"Title": title.encode("utf-8").decode("latin-1", "ignore"), "Priority": str(priority)}
    if tags:
        headers["Tags"] = tags
    url = page_url()
    if url:
        headers["Click"] = url + "#" + view
    try:
        req = urllib.request.Request(f"{SERVER}/{TOPIC}", data=message.encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15):
            return True
    except Exception as e:
        print(f"notify: could not send ({type(e).__name__})")
        return False


def crowd(t):
    """What people are saying about ticker t (AI reading from Bluesky + YouTube, last 24h), or ''."""
    rs = []
    for src in ("bluesky", "youtube"):
        try:
            r = json.loads((ROOT / "data" / src / "latest.json").read_text()).get("reading", {}).get(t)
            if r:
                rs.append(r)
        except Exception:
            pass
    if not rs:
        return ""
    n = sum(r["n"] for r in rs)
    c = sum((r.get("calls") or 0) * r["n"] for r in rs) / n
    p = sum((r.get("puts") or 0) * r["n"] for r in rs) / n
    lean = "calls" if c >= p + 0.1 else "puts" if p >= c + 0.1 else "neither way"
    story = next((r.get("story") for r in rs if r.get("story")), "")
    return f"Crowd leaning {lean} ({n} posts read)" + (f", {story}" if story else "")


def _pct(x):
    return f"{'+' if x >= 0 else '-'}{abs(x) * 100:.1f}%"


def _usd(x):
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def nice(s):
    return "FOMO" if s == "FOMO" else " ".join(w.capitalize() for w in str(s or "").split())


def trade_events(before, after, seen=None):
    """Sends 'opened' and 'closed' alerts for changes between two forward.json states.
    seen: a set that remembers what was already sent (so a recomputed minute doesn't alert twice)."""
    seen = seen if seen is not None else set()
    was_open = {p["t"] + p["opened"][:10] for p in before.get("open", [])}
    was_closed = {p["symbol"] + p["opened"] for p in before.get("closed", [])}
    for p in after.get("open", []):
        k = "open:" + p["t"] + p["opened"][:10]
        if p["t"] + p["opened"][:10] in was_open or k in seen:
            continue
        seen.add(k)
        kind = "Call" if p["type"] == "call" else "Put"
        hold = f"Hold until {p['exit_by']} (before earnings)" if p.get("exit_by") else "Same-day trade"
        cr = crowd(p["t"])
        send(f"Bought {p['t']} {kind}", f"{p['n']}x {p['t']} ${p['strike']:g} {kind} exp {p['exp']} at ${p['entry']:.2f}\n"
             f"{nice(p.get('setup'))} · {p.get('phase', '')}\n{hold}" + (f"\n{cr}" if cr else ""),
             priority=4, tags="chart_with_upwards_trend" if p["dir"] > 0 else "chart_with_downwards_trend", view="positions")
    for p in after.get("closed", []):
        k = "close:" + p["symbol"] + p["opened"]
        if p["symbol"] + p["opened"] in was_closed or k in seen:
            continue
        seen.add(k)
        r = p.get("ret", 0)
        send(f"Closed {p['t']} {_pct(r)} ({_usd(p.get('pnl', 0))})", f"{p['t']} ${p['strike']:g} {'Call' if p['type'] == 'call' else 'Put'}: "
             f"${p['entry']:.2f} -> ${p['exit']:.2f} ({p.get('reason', '')})",
             priority=4 if abs(r) >= 0.15 else 3, tags="white_check_mark" if r > 0 else "x", view="positions")
    return seen


def _whisper_line(whispers):
    if not whispers:
        return ""
    return "\nWhispers: " + ", ".join(f"{w['t']} ({w['comments']}, was {w['prev']})" for w in whispers[:4])


def briefing(items, session, whispers=None):
    watch = [i for i in items if i.get("status") in ("go", "prep")]
    if not watch:
        return send(f"INRTIA {session}: nothing to watch", "No setups passed the checks for today's session." +
                    _whisper_line(whispers), priority=2, tags="sleeping")
    lines = []
    for i in watch[:8]:
        kind = "Call" if i["dir"] > 0 else "Put"
        cr = crowd(i["t"])
        lines.append(f"{i['t']} {kind} · {nice(i.get('setup'))} · score {i.get('score')}" + (f"\n   {cr}" if cr else ""))
    more = f"\n+{len(watch) - 8} more" if len(watch) > 8 else ""
    return send(f"INRTIA {session}: {len(watch)} to watch", "\n".join(lines) + more + _whisper_line(whispers),
                priority=3, tags="sunrise")


def prepared(items, session):
    """A stock just turned Prepare (passes every check that can be done before the open)."""
    lines = []
    for i in items[:5]:
        kind = "Call" if i["dir"] > 0 else "Put"
        c = i.get("contract") or {}
        order = f"\n   ${c['strike']:g} {kind.lower()} exp {c['exp'][5:]} ~${c['ask']:.2f}" if c.get("strike") else ""
        lines.append(f"{i['t']} {kind} · {nice(i.get('setup'))} · score {i.get('score')}{order}")
    title = (f"{items[0]['t']} {'Call' if items[0]['dir'] > 0 else 'Put'}: Prepare for {session}" if len(items) == 1
             else f"{len(items)} to Prepare for {session}")
    return send(title, "\n".join(lines) + "\nBuys after the open if the opening move agrees.",
                priority=4, tags="bell", view="today")


def graduated(e, need):
    """A whisper reached the comment minimum: it's a conversation now, and INRTIA reads it for real."""
    days = e.get("days", 0)
    since = "today" if not days else f"{days} day{'s' if days != 1 else ''} ago"
    if e.get("setup"):
        kind = "Call" if (e.get("dir") or 0) > 0 else "Put"
        state = {"go": "ready to buy", "prep": "set for the open", "wait": "waiting on its checks"}.get(e.get("status"), "")
        what = f"Setup: {nice(e['setup'])} {kind}" + (f", {state}" if state else "")
    else:
        what = "No trade setup yet. Keep watching."
    return send(f"{e['t']}: whisper became a conversation",
                f"{e.get('comments', need)} comments (minimum {need}). First whispered {since}.\n{what}",
                priority=3, tags="loudspeaker", view="today")


def recap(closed_today, still_open):
    if not closed_today and not still_open:
        return False
    n = len(closed_today)
    if n:
        won = sum(1 for p in closed_today if p.get("pnl", 0) > 0)
        avg = sum(p.get("ret", 0) for p in closed_today) / n
        best = max(closed_today, key=lambda p: p.get("ret", 0))
        worst = min(closed_today, key=lambda p: p.get("ret", 0))
        body = (f"{n} trade{'s' if n != 1 else ''} closed, {won} won\nAverage {_pct(avg)} · Total {_usd(sum(p.get('pnl', 0) for p in closed_today))}\n"
                f"Best {best['t']} {_pct(best.get('ret', 0))} · Worst {worst['t']} {_pct(worst.get('ret', 0))}")
    else:
        body = "No trades closed today."
    if still_open:
        body += f"\nHolding overnight: {', '.join(p['t'] for p in still_open)}"
    return send("INRTIA daily recap", body, priority=3, tags="bar_chart", view="positions")
