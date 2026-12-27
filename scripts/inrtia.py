#!/usr/bin/env python3
"""INRTIA data engine.

Runs on a schedule in GitHub Actions (see .github/workflows/inrtia.yml).
Standard library only. Each run:
  1. collects Reddit buzz (ApeWisdom) and WallStreetBets mood (Tradestie)
  2. pulls prices and option chains from Tradier (needs TRADIER_TOKEN)
  3. ranks setups for the next/current session and picks a contract
  4. updates the forward paper test with real option quotes
  5. once a day after the close, re-runs the historical study
Everything is written to data/*.json, which index.html reads.

Point-in-time rule: a signal for session D only uses mood and prices from
dates before D, plus the opening move on D itself.
"""
import json, math, os, statistics, sys, time, urllib.error, urllib.parse, urllib.request
import datetime as dt
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
ET = ZoneInfo("America/New_York")
UA = {"User-Agent": "INRTIA personal research (non-commercial)", "Accept": "application/json"}
TOKEN = os.environ.get("TRADIER_TOKEN", "").strip()
SANDBOX = os.environ.get("TRADIER_ENV", "").strip().lower() == "sandbox"
BASE = "https://sandbox.tradier.com/v1" if SANDBOX else "https://api.tradier.com/v1"
CORE = ["NVDA", "TSLA", "AMD", "MU", "AAPL", "MSFT", "META", "AMZN", "GOOGL", "PLTR", "SMCI", "COIN", "MSTR", "AVGO",
        "NFLX", "SHOP", "SNOW", "CRWD", "ARM", "HOOD", "SOFI", "RIVN", "UBER", "INTC", "ORCL", "TSM", "NET", "DDOG", "AFRM", "RBLX"]
# exits: stock_stop = sell when the STOCK moves this many normal daily moves against the signal (the thesis is wrong);
#        sl = backstop on the option itself; tp = start trailing at +20%; trail = sell on this drop from the high.
DEFAULT_CFG = {"size": 0, "tp": 0.20, "sl": 0.35, "stock_stop": 0.75, "hold_minutes": 240, "mode": "momentum", "trail": 0.08, "max_iv_rv": 1.4,
               "max_positions": 3, "max_trades_per_day": 5, "max_daily_loss": 500, "max_spread": 0.06,
               "dte_min": 7, "dte_max": 14, "delta_min": 0.45, "delta_max": 0.65, "delta_target": 0.55,
               "min_open_interest": 500, "min_score": 55, "commission_per_contract": 0.65,
               "entry_after": "09:45", "entry_until": "15:00", "flat_by": "15:50", "watchlist_extra": [],
               # chatter quality: setups need this many WSB comments; mood counts half at mood_half_at comments
               "min_comments": 6, "mood_half_at": 10, "buzz_smooth": 10,
               # earnings run-up: enter this many sessions before a report, always sell the session before it
               "runup_sessions_min": 2, "runup_sessions_max": 8}
NOW = dt.datetime.now(ET)
CFG = dict(DEFAULT_CFG)   # replaced in main(); features() reads the chatter-quality settings from here
OPEN_DAYS = {}            # market calendar from Tradier: date -> "open"/"closed"
CLOSE_AT = {}             # date -> minute of the day the session closes (960 = 4:00 PM; 780 on a 1:00 PM early close)


def close_min(d=None):
    return CLOSE_AT.get(d2s(d or NOW.date()), 960)


def early_by(d=None):
    """Minutes the session closes early (180 on Christmas Eve), so every same-day deadline moves up with it."""
    return max(0, 960 - close_min(d))


def flat_min(cfg, d=None):
    return hm(cfg["flat_by"]) - early_by(d)


def until_min(cfg, d=None):
    return hm(cfg["entry_until"]) - early_by(d)


# ---------------------------------------------------------------- helpers
def log(*a):
    print("[inrtia]", *a, flush=True)


def load(name, default):
    try:
        with open(os.path.join(DATA, name)) as f:
            return json.load(f)
    except Exception:
        return default


def save(name, obj):
    p = os.path.join(DATA, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w") as f:
        json.dump(obj, f, separators=(",", ":"), sort_keys=True)
    os.replace(p + ".tmp", p)


def num(x, d=0.0):
    try:
        v = float(x)
        return v if math.isfinite(v) else d
    except Exception:
        return d


def aslist(x):
    return [] if x is None else x if isinstance(x, list) else [x]


def get(url, headers=None, tries=3):
    h = dict(UA)
    h.update(headers or {})
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=25) as r:
                body = r.read().decode("utf-8")
                return json.loads(body) if body.strip() else None
        except urllib.error.HTTPError as e:
            log("HTTP", e.code, url.split("?")[0])
            if e.code in (400, 401, 403, 404):
                return None
        except Exception as e:
            log("ERR", type(e).__name__, url.split("?")[0])
        time.sleep(2 * (i + 1))
    return None


def tradier(path, **q):
    if not TOKEN:
        return None
    url = BASE + path + ("?" + urllib.parse.urlencode(q) if q else "")
    return get(url, {"Authorization": "Bearer " + TOKEN})


def d2s(d):
    return d.strftime("%Y-%m-%d")


def s2d(s):
    return dt.date.fromisoformat(s)


def hm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def wilson(k, n, z=1.96):
    if not n:
        return [None, None]
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(c - h, 4), round(c + h, 4)]


# ---------------------------------------------------------------- market clock
def market_clock():
    """Returns (state, session_date, gap_known). state: premarket/open/postmarket/closed."""
    today = NOW.date()
    days = {}
    for m in {(today.year, today.month), ((today + dt.timedelta(days=20)).year, (today + dt.timedelta(days=20)).month)}:
        cal = tradier("/markets/calendar", month=f"{m[1]:02d}", year=m[0])
        for d in aslist(((cal or {}).get("calendar") or {}).get("days", {}).get("day")):
            days[d.get("date")] = d.get("status")
            end = ((d.get("open") or {}).get("end") or "") if d.get("status") == "open" else ""
            if end:
                CLOSE_AT[d.get("date")] = hm(end)
    OPEN_DAYS.update(days)
    clk = (tradier("/markets/clock") or {}).get("clock") or {}
    state = clk.get("state")
    is_open = lambda d: days[d2s(d)] == "open" if d2s(d) in days else d.weekday() < 5   # a day the calendar lacks: weekdays
    mins = NOW.hour * 60 + NOW.minute
    if not state:
        if not is_open(today):
            state = "closed"
        else:
            state = "premarket" if 240 <= mins < 570 else "open" if 570 <= mins < close_min(today) else "postmarket" if close_min(today) <= mins < 1200 else "closed"
    if is_open(today) and state in ("premarket", "open") or (is_open(today) and mins < 240):
        sess = today
    else:
        sess = today + dt.timedelta(days=1)
        while not is_open(sess):
            sess += dt.timedelta(days=1)
    return state, sess, state == "open" and sess == today


def update_calendar(first_day):
    """Tradier market calendar for every month since first_day, cached in data/calendar.json."""
    cal = load("calendar.json", {})
    months, d = [], dt.date(first_day.year, first_day.month, 1)
    while d <= NOW.date() + dt.timedelta(days=40):
        months.append(d)
        d = (d + dt.timedelta(days=32)).replace(day=1)
    changed = False
    for m in months:
        key = m.strftime("%Y-%m")
        done = key in cal and (m.year, m.month) < (NOW.year, NOW.month)  # past months never change
        if done or not TOKEN:
            continue
        r = tradier("/markets/calendar", month=f"{m.month:02d}", year=m.year)
        days = aslist(((r or {}).get("calendar") or {}).get("days", {}).get("day"))
        if days:
            cal[key] = {x.get("date"): x.get("status") for x in days if x.get("date")}
            changed = True
    if changed:
        save("calendar.json", cal)
    for v in cal.values():
        for k, st in v.items():
            OPEN_DAYS.setdefault(k, st)


# ---------------------------------------------------------------- Reddit sources
def collect_apewisdom():
    out = {}
    for page in (1, 2, 3):
        url = "https://apewisdom.io/api/v1.0/filter/all-stocks" + ("" if page == 1 else f"/page/{page}")
        d = get(url)
        if not d or not d.get("results"):
            break
        for r in d["results"]:
            t = str(r.get("ticker", "")).upper().strip()
            if t and num(r.get("mentions")) >= 3:
                out[t] = [int(num(r.get("mentions"))), int(num(r.get("mentions_24h_ago"))), int(num(r.get("upvotes"))), int(num(r.get("rank")))]
        if page >= int(num(d.get("pages"), 1)):
            break
    return out


COMMUNITIES = ["wallstreetbets", "stocks", "options", "investing", "Daytrading", "WallStreetbetsELITE"]


def collect_communities():
    """How many independent communities mention each ticker now vs 24h ago (contagion)."""
    now, before = {}, {}
    for c in COMMUNITIES:
        d = get(f"https://apewisdom.io/api/v1.0/filter/{c}")
        for r in (d or {}).get("results") or []:
            t = str(r.get("ticker", "")).upper().strip()
            if num(r.get("mentions")) >= 3:
                now[t] = now.get(t, 0) + 1
            if num(r.get("mentions_24h_ago")) >= 3:
                before[t] = before.get(t, 0) + 1
    return {t: [now.get(t, 0), before.get(t, 0)] for t in set(now) | set(before)}


def tradestie(day):
    d = get("https://tradestie.com/api/v1/apps/reddit?" + urllib.parse.urlencode({"date": d2s(day)}))
    if not isinstance(d, list):
        return None
    out = {}
    for r in d:
        t = str(r.get("ticker", "")).upper().strip()
        if t:
            out[t] = [round(num(r.get("sentiment_score")), 4), int(num(r.get("no_of_comments")))]
    return out


def load_mood():
    mood = {}
    if os.path.isdir(os.path.join(DATA, "mood")):
        for f in sorted(os.listdir(os.path.join(DATA, "mood"))):
            if f.endswith(".json"):
                mood.update(load("mood/" + f, {}))
    return mood


def update_mood(mood, budget=45):
    """Stores finished days only (yesterday and earlier). Backfills up to 400 days, `budget` calls per run."""
    yesterday = NOW.date() - dt.timedelta(days=1)
    want = [yesterday - dt.timedelta(days=i) for i in range(400)]
    missing = [d for d in want if d2s(d) not in mood][:budget]
    changed = set()
    for i, d in enumerate(missing):
        r = tradestie(d)
        if r is not None:
            mood[d2s(d)] = r
            changed.add(d.year)
        if i < len(missing) - 1:
            time.sleep(3.2)  # anonymous quota is 20 requests per minute
    for y in changed:
        save(f"mood/{y}.json", {k: v for k, v in mood.items() if k.startswith(str(y))})
    if missing:
        log(f"mood: fetched {len(missing)} day(s); {len(mood)} days stored")
    return mood


def update_buzz(ape, state):
    """Keeps two snapshots per day (premarket and after close) so the repo stays small."""
    if not ape:
        return
    key = NOW.strftime("%Y-%m")
    buzz = load(f"buzz/{key}.json", {})
    day = buzz.setdefault(d2s(NOW.date()), {})
    mins = NOW.hour * 60 + NOW.minute
    slot = "pre" if (state == "premarket" or (state == "open" and mins < 600)) else "post" if state in ("postmarket", "closed") and mins >= close_min() else None
    if slot and slot not in day:
        day[slot] = ape
        day[slot + "_at"] = NOW.strftime("%H:%M")
        save(f"buzz/{key}.json", buzz)


# ---------------------------------------------------------------- prices & options
_hist = {}


def history(t, start):
    if t in _hist:
        return _hist[t]
    d = tradier("/markets/history", symbol=t, interval="daily", start=d2s(start), end=d2s(NOW.date()))
    rows = []
    for r in aslist(((d or {}).get("history") or {}).get("day")):
        if r.get("close") is not None and r.get("open") is not None:
            rows.append((r["date"], num(r["open"]), num(r["high"]), num(r["low"]), num(r["close"]), num(r.get("volume"))))
    _hist[t] = rows
    return rows


def quotes(symbols):
    out = {}
    for i in range(0, len(symbols), 100):
        d = tradier("/markets/quotes", symbols=",".join(symbols[i:i + 100]))
        for q in aslist(((d or {}).get("quotes") or {}).get("quote")):
            out[q.get("symbol")] = q
    return out


def bs_delta(S, K, T, v, call):
    if S <= 0 or K <= 0 or v <= 0 or T <= 0:
        return None
    d1 = (math.log(S / K) + 0.5 * v * v * T) / (v * math.sqrt(T))
    n = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
    return n if call else n - 1


def pick_contract(t, direction, cfg, sess, live, spot=None, rv=None, exp_after=None):
    """Best contract for the setup, plus a short note on why others were rejected.
    live=False (market closed): quotes may be blank, so use the last price with an assumed spread and mark it estimated."""
    why = {}
    note = lambda k: why.__setitem__(k, why.get(k, 0) + 1)
    exps = aslist(((tradier("/markets/options/expirations", symbol=t) or {}).get("expirations") or {}).get("date"))
    cands = [(e, (s2d(e) - sess).days) for e in exps if isinstance(e, str)]
    if exp_after:  # earnings run-up: expire after the report, so the option keeps its pre-report premium
        lo = (exp_after - sess).days + 1
        cands = [c for c in cands if lo <= c[1] <= lo + cfg["dte_max"]]
        if not cands:
            return None, "No expiry after the report date"
    else:
        cands = [c for c in cands if cfg["dte_min"] <= c[1] <= cfg["dte_max"]]
        if not cands:
            return None, f"No expiry {cfg['dte_min']}–{cfg['dte_max']} days out"
    want = "call" if direction > 0 else "put"
    best = None
    for e, dte in cands[:2]:
        ch = tradier("/markets/options/chains", symbol=t, expiration=e, greeks="true")
        opts = aslist(((ch or {}).get("options") or {}).get("option"))
        if not opts:
            note("chain unavailable")
        for o in opts:
            if o.get("option_type") != want:
                continue
            bid, ask = num(o.get("bid")), num(o.get("ask"))
            g = o.get("greeks") or {}
            iv = num(g.get("mid_iv") or g.get("smv_vol"))
            delta = num(g.get("delta"), None) if g.get("delta") is not None else None
            K = num(o.get("strike"))
            if delta is None and spot:
                delta = bs_delta(spot, K, (dte + 0.5) / 365, iv or (rv or 0.5) * 1.2, want == "call")
            if delta is None:
                note("no delta"); continue
            if not (cfg["delta_min"] <= abs(delta) <= cfg["delta_max"]):
                note("delta out of range"); continue
            oi = int(num(o.get("open_interest")))
            if oi < cfg["min_open_interest"]:
                note("open interest too low"); continue
            estimated = False
            if bid > 0 and ask > 0:
                mid = (bid + ask) / 2
                spr = (ask - bid) / mid
                if spr > cfg["max_spread"] and (live or spr > 0.5):
                    note("spread too wide"); continue
                if spr > cfg["max_spread"]:  # closed market: stale quotes, use mid with assumed spread
                    estimated, bid, ask, spr = True, mid * 0.98, mid * 1.02, 0.04
            elif live:
                note("no live quote"); continue
            else:
                px = num(o.get("last")) or num(o.get("close")) or num(o.get("prevclose"))
                if px <= 0:
                    note("no price"); continue
                estimated, bid, ask, spr = True, px * 0.98, px * 1.02, 0.04
            rank = spr * 4 + abs(abs(delta) - cfg["delta_target"])
            if best is None or rank < best[0]:
                best = (rank, {"symbol": o.get("symbol"), "strike": K, "type": want, "exp": e, "dte": dte,
                               "bid": round(bid, 2), "ask": round(ask, 2), "spread": round(spr, 4), "delta": round(delta, 3),
                               "gamma": round(num(g.get("gamma")), 4), "theta": round(num(g.get("theta")), 4),
                               "vega": round(num(g.get("vega")), 4), "iv": round(iv, 4), "oi": oi,
                               "volume": int(num(o.get("volume"))), "estimated": estimated})
    if best:
        return best[1], None
    top = sorted(why.items(), key=lambda kv: -kv[1])[:2]
    return None, "; ".join(f"{k} ({v})" for k, v in top) or "no contracts returned"


def stock_stop_level(price, direction, rv, cfg):
    """Stock price that says the crowd was wrong: stock_stop normal daily moves against the signal."""
    if not price or not rv or not cfg.get("stock_stop"):
        return None
    return round(price * (1 - direction * cfg["stock_stop"] * rv / math.sqrt(252)), 2)


def plan(c, cfg):
    entry = c["ask"]
    n = max(1, int(cfg["size"] // (entry * 100))) if entry > 0 else 0   # at least 1 contract
    cost = entry * 100 * n
    comm = cfg["commission_per_contract"] * n * 2
    return {"n": n, "entry": round(entry, 2), "cost": round(cost, 2), "tp": round(entry * (1 + cfg["tp"]), 2),
            "sl": round(entry * (1 - cfg["sl"]), 2), "win": round(cost * cfg["tp"] - comm, 2),
            "loss": round(cost * cfg["sl"] + comm, 2), "max_loss": round(cost + comm / 2, 2)}


# ---------------------------------------------------------------- earnings
def is_session(d):
    st = OPEN_DAYS.get(d2s(d))
    return st == "open" if st else d.weekday() < 5


def sessions_before(start, report):
    """Trading sessions from start (included) up to the report date (excluded)."""
    n, d = 0, start
    while d < report and n < 400:
        n += is_session(d)
        d += dt.timedelta(days=1)
    return n


def last_session_before(report):
    d = report - dt.timedelta(days=1)
    while not is_session(d):
        d -= dt.timedelta(days=1)
    return d


def update_earnings(symbols):
    """Earnings report dates (past and upcoming) from Tradier's corporate calendar (beta).
    Cached in data/earnings.json and refreshed once a day per symbol."""
    cache = load("earnings.json", {"fetched": {}, "dates": {}})
    today = d2s(NOW.date())
    todo = [t for t in dict.fromkeys(symbols) if cache["fetched"].get(t) != today]
    if TOKEN and todo:
        beta = BASE.replace("/v1", "/beta")
        got = 0
        for i in range(0, len(todo), 25):
            batch = todo[i:i + 25]
            d = get(beta + "/markets/fundamentals/calendars?" + urllib.parse.urlencode({"symbols": ",".join(batch)}),
                    {"Authorization": "Bearer " + TOKEN})
            if d is None:
                continue
            for el in aslist(d):
                t = str((el or {}).get("request", "")).upper()
                if t not in batch:
                    continue
                dates = set(cache["dates"].get(t, []))
                for r in aslist(el.get("results")):
                    for c in aslist(((r or {}).get("tables") or {}).get("corporate_calendars")):
                        ev = str(c.get("event") or "").lower()
                        if c.get("event_type") == 8 or ("earnings" in ev and "call" not in ev):
                            day = str(c.get("begin_date_time") or "")[:10]
                            if len(day) == 10:
                                dates.add(day)
                cache["dates"][t] = sorted(dates)
                cache["fetched"][t] = today
                got += 1
        save("earnings.json", cache)
        log(f"earnings: refreshed {got} of {len(todo)} tickers")
    return {t: [s2d(x) for x in v] for t, v in cache["dates"].items()}


def next_report(dates, sess):
    """First report on or after the session date, or None."""
    return next((d for d in (dates or []) if d >= sess), None)


# ---------------------------------------------------------------- features & setups
_mcache = {}


def session_on_or_before(d):
    while not is_session(d):
        d -= dt.timedelta(days=1)
    return d


def _mood_index(mood):
    """Groups stored mood days into buckets: each trading day plus the weekend/holiday days after it.
    So Friday's bucket is Fri+Sat+Sun, and Monday's signal sees all chatter since Friday's session."""
    key = id(mood), len(mood), len(OPEN_DAYS)
    if _mcache.get("key") != key:
        days = sorted(d for d in mood if mood[d])
        stats = {d: (statistics.median(v[0] for v in mood[d].values()), min(v[1] for v in mood[d].values()),
                     sum(v[1] for v in mood[d].values())) for d in days}
        members = {}
        for d in days:
            members.setdefault(d2s(session_on_or_before(s2d(d))), []).append(d)
        _mcache.update(key=key, days=days, stats=stats, buckets=sorted(members), members=members)
    return _mcache["buckets"], _mcache["members"], _mcache["stats"]


def recent_tickers(mood, sess):
    """Tickers in the top 50 on any day of the latest bucket before the session (e.g. Fri, Sat or Sun)."""
    buckets, members, _ = _mood_index(mood)
    prior = [b for b in buckets if b < d2s(sess)]
    if not prior:
        return []
    out = {}
    for d in members[prior[-1]]:
        if d < d2s(sess):
            out.update(dict.fromkeys(mood[d]))
    return list(out)


def mood_series(mood, t, before, k=30):
    """Last k buckets of (session date, relative mood, comments, in_top50, share) for ticker t, using days < before.
    A bucket adds up its days' comments; its mood is the comment-weighted average of the days it appeared.
    share = the ticker's comments / all top-50 comments in the bucket, so a Fri+Sat+Sun bucket isn't "bigger"."""
    import bisect
    buckets, members, stats = _mood_index(mood)
    i = bisect.bisect_left(buckets, before)
    out = []
    for b in buckets[max(0, i - k):i]:
        comm, wsum, msum, seen, total = 0.0, 0.0, 0.0, False, 0.0
        for d in members[b]:
            if d >= before:
                continue
            med, floor_c, day_total = stats[d]
            total += day_total
            if t in mood[d]:
                sc, c = mood[d][t]
                rel = max(-1.0, min(1.0, (sc - med) / 0.15))
                comm += c
                wsum += max(c, 1)
                msum += rel * max(c, 1)
                seen = True
            else:
                comm += floor_c * 0.5  # below the top 50: comments unknown, use half the cut-off
        out.append((b, msum / wsum if seen else None, comm, seen, comm / total if total else 0.0))
    return out


def features(t, sess, mood, prices, gap, earn=None, live=None):
    K, H = CFG["buzz_smooth"], CFG["mood_half_at"]
    ms = mood_series(mood, t, d2s(sess), 30)
    px = [r for r in prices if r[0] < d2s(sess)]
    if live and px:   # live trading: today's price so far counts as today's close (research never passes it)
        px.append((d2s(sess), live, live, live, live, px[-1][5]))
    if len(ms) < 8 or len(px) < 12 or not ms[-1][3]:
        return None
    # buzz uses each bucket's share of all chatter, scaled to a typical bucket, so weekend-heavy Friday buckets
    # and quiet holiday weeks don't distort it. Raw comments still decide how much the mood is trusted.
    typical = statistics.median(m[2] / m[4] for m in ms if m[4] > 0) if any(m[4] > 0 for m in ms) else 1
    comm = [m[4] * typical for m in ms]
    raw_last = ms[-1][2]
    base = statistics.mean(comm[-21:-1]) if len(comm) > 2 else comm[-1]
    base = max(base, 1)
    # smoothed: +K on both sides so 3 comments against a base of 1 is not "3x buzz"
    ratio, ratio_prev = min((comm[-1] + K) / (base + K), 10.0), min((comm[-2] + K) / (base + K), 10.0)
    accel = ratio - ratio_prev
    # mood from a handful of comments is noise: pull it toward neutral (half weight at H comments)
    shrink = lambda m: None if m[1] is None else m[1] * m[2] / (m[2] + H)
    s = shrink(ms[-1])
    s_prev = next((shrink(m) for m in reversed(ms[:-1]) if m[1] is not None), s)
    closes = [r[4] for r in px]
    mom5 = closes[-1] / closes[-6] - 1
    mom_prev = closes[-2] / closes[-7] - 1
    mom10 = closes[-1] / closes[-11] - 1
    ret1 = closes[-1] / closes[-2] - 1
    age = 0
    for c in reversed(comm):
        if (c + K) / (base + K) > 1.4:
            age += 1
        else:
            break
    fear = 0
    for m in reversed(ms):
        if m[1] is not None and shrink(m) < -0.3:
            fear += 1
        else:
            break
    low3 = min(closes[-4:-1])
    rets = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - 20, len(closes))]
    dsd = statistics.pstdev(rets) or 0.02
    lc = [math.log(c + K) for c in comm[-4:]]
    slope, slope_prev = lc[-1] - lc[-2], lc[-2] - lc[-3]
    move_n = mom5 / (dsd * math.sqrt(5))       # 5-day move in this stock's normal weekly moves, signed
    priced = abs(move_n)
    div = s - math.tanh(mom5 / (dsd * math.sqrt(5)))
    exh = max(0.0, min(1.0, abs(s) * min(age, 6) / 6 * (1.3 if accel < 0 else 0.6)))
    f = {"t": t, "s": round(s, 3), "vel": round(s - s_prev, 3), "ratio": round(ratio, 3), "accel": round(accel, 3),
         "comments": int(raw_last), "mom5": round(mom5, 4), "mom_prev": round(mom_prev, 4), "mom10": round(mom10, 4),
         "ret1": round(ret1, 4), "age": age, "fear": fear, "close": closes[-1], "low3": low3, "gap": gap,
         "AAI": round(50 + 50 * math.tanh(math.log(max(ratio, 0.01)) + accel)), "CSD": round(50 + 50 * math.tanh(div)),
         "PEI": round(100 * exh), "exh": exh, "avg_vol": statistics.mean(r[5] for r in px[-20:]),
         "buzz_slope": round(slope, 3), "buzz_accel": round(slope - slope_prev, 3), "priced": round(priced, 2), "move_n": round(move_n, 2),
         "rv": round(dsd * math.sqrt(252), 4), "thin": raw_last < CFG["min_comments"],
         "comments_prev": int(ms[-2][2]), "mood_raw": None if ms[-1][1] is None else round(ms[-1][1], 3)}
    rep = next_report(earn, sess)
    f["earn"] = None
    if rep and (rep - sess).days <= 45:
        f["earn"] = {"date": d2s(rep), "sessions": sessions_before(sess, rep), "exit_by": d2s(last_session_before(rep))}
    f["state"] = state_of(f)
    f["phase"] = phase_of(f)
    return f


PHASES = ["Dormancy", "Emergence", "Acceleration", "Euphoria", "Exhaustion"]


def phase_of(f):
    """FOMO cycle phase from buzz level, buzz acceleration, mood intensity and how long the run has lasted."""
    r, a, s, age = f["ratio"], f["buzz_accel"], abs(f["s"]), f["age"]
    if r >= 1.4 and age >= 2 and (f["buzz_slope"] < 0 or (f["vel"] * (1 if f["s"] > 0 else -1)) < -0.15):
        return "Exhaustion"
    if (r >= 2.5 and age >= 3) or (s >= 0.7 and r >= 1.8):
        return "Euphoria"
    if r >= 1.5 and f["buzz_slope"] > 0 and a >= 0 and age <= 5:
        return "Acceleration"
    if r >= 1.15 and f["buzz_slope"] > 0:
        return "Emergence"
    return "Dormancy"


def state_of(f):
    s, r = f["s"], f["ratio"]
    if s < -0.7 and r > 2: return "Capitulation"
    if s < -0.5: return "Panic" if r > 1.5 else "Fear"
    if s < -0.2: return "Uncertainty"
    if s > 0.3 and f["mom10"] < -0.06: return "Denial"
    if s > 0.7 and r > 2: return "Euphoria"
    if s > 0.5 and r > 1.5: return "FOMO"
    if s > 0.5 and f["accel"] > 0: return "Excitement"
    if s > 0.4 and r < 0.9: return "Complacency"
    if s > 0.2: return "Anticipation" if f["accel"] > 0 else "Optimism"
    if r > 1.3: return "Curiosity"
    return "Uncertainty"


AGAINST = 1.0   # normal weekly moves against the crowd's lean that rule out riding it


def setups(f, thr=1.2):
    o = []
    e = f.get("earn")
    if (e and CFG["runup_sessions_min"] <= e["sessions"] <= CFG["runup_sessions_max"] and f["ratio"] >= thr
            and f["buzz_slope"] > 0 and abs(f["s"]) > 0.15):
        o.append(("EARNINGS RUN-UP", 1 if f["s"] > 0 else -1))
    # priced in is measured in the crowd's direction: a big move the crowd's way means we're late (1.5+ normal weeks),
    # and a big move AGAINST the crowd (1+ normal week) means the price disagrees with it, so neither is a ride
    if f["phase"] in ("Emergence", "Acceleration") and f["ratio"] >= thr:
        if f["s"] > 0.15 and f["vel"] >= 0 and -AGAINST < f["move_n"] < 1.5: o.append(("FOMO", 1))
        elif f["s"] < -0.15 and f["vel"] <= 0 and -AGAINST < -f["move_n"] < 1.5: o.append(("FEAR CASCADE", -1))
    if f["AAI"] >= 68 and f["s"] > 0.2 and abs(f["mom5"]) < 0.03 and f["ratio"] >= thr: o.append(("IGNITION", 1))
    # riding the crowd only while the move is young: once it is priced in (1.5+ normal weeks' move) we're the late buyer
    if f["ratio"] >= thr and abs(f["s"]) > 0.2 and abs(f["mom5"]) > 0.03 and (f["s"] > 0) == (f["mom5"] > 0) and f["priced"] < 1.5:
        o.append(("CONTINUATION", 1 if f["mom5"] > 0 else -1))
    if f["fear"] >= 3 and f["ret1"] > 0 and f["close"] > f["low3"]: o.append(("RECOVERY", 1))
    if f["s"] > 0.5 and f["accel"] < 0 and f["mom5"] < f["mom_prev"] and f["age"] >= 2: o.append(("EXHAUSTION", -1))
    # denial = the crowd stays bullish while the stock is STILL sinking; a stock already bouncing back isn't in denial
    if f["s"] > 0.3 and f["mom10"] < -0.06 and f["mom5"] < 0: o.append(("DENIAL", -1))
    if f["s"] < -0.6 and f["ratio"] >= max(thr, 1.8) and f["ret1"] < -0.03: o.append(("CAPITULATION", 1))
    # once the crowd is worn out, don't ride it: no new calls on fading excitement, no new puts on fading fear.
    # only the setups that bet against a tired crowd (Exhaustion, Denial, Recovery, Capitulation) stay.
    if f["phase"] == "Exhaustion":
        o = [(s, d) for s, d in o if s not in RIDE_CROWD]
    return o


RIDE_CROWD = ("EARNINGS RUN-UP", "FOMO", "FEAR CASCADE", "IGNITION", "CONTINUATION")


def evaluate(f):
    su = [] if f["thin"] else setups(f)
    dirs = {d for _, d in su}
    ambig = len(dirs) > 1
    setup, direction = (su[0] if su and not ambig else (None, 0))
    score = 0
    if setup:
        extra = (f["exh"] if setup == "EXHAUSTION" else
                 max(0, min(1, 0.5 + f["buzz_accel"])) if setup == "EARNINGS RUN-UP" else
                 max(0, min(1, 0.5 + f["buzz_accel"])) * max(0, 1 - max(0, direction * f["move_n"]) / 1.5) if setup in ("FOMO", "FEAR CASCADE") else
                 min(1, abs(f["mom5"]) / 0.08 + 0.3))
        score = round(100 * max(0, min(1, 0.35 * min(1, abs(f["AAI"] - 50) / 50) + 0.25 * abs(f["s"]) + 0.2 * min(1, f["ratio"] / 3) + 0.2 * extra)))
    confirm = None if f["gap"] is None else (direction != 0 and abs(f["gap"]) > 0.001 and (f["gap"] > 0) == (direction > 0))
    return {**f, "setup": setup, "dir": direction, "ambig": ambig, "others": [s for s, _ in su], "score": score, "confirm": confirm}


# ---------------------------------------------------------------- signals
def build_signals(cfg, mood, ape, comm, state, sess, gap_known, earn):
    universe = list(dict.fromkeys(CORE + [t.upper() for t in cfg.get("watchlist_extra", [])]))
    universe += [t for t in recent_tickers(mood, sess) if t not in universe]
    q = quotes(universe) if TOKEN else {}
    start = sess - dt.timedelta(days=60)
    items = []
    for t in universe:
        qt = q.get(t) or {}
        if TOKEN and (not qt or qt.get("type") not in (None, "stock", "etf")):
            continue
        prices = history(t, start) if TOKEN else []
        gap = None
        if gap_known and qt.get("open") and qt.get("prevclose"):
            gap = num(qt["open"]) / num(qt["prevclose"]) - 1
        # during the session, count today's move too: daily history only runs through yesterday's close,
        # so without this a stock already up 6% today still looked "not priced in"
        live = num(qt.get("last")) if state in ("open", "postmarket") and sess == NOW.date() else None
        f = features(t, sess, mood, prices, gap, earn.get(t), live=live or None)
        if not f:
            continue
        if f["close"] < 5 or f["avg_vol"] < 1_000_000:
            continue
        e = evaluate(f)
        a = ape.get(t)
        e["reddit_mentions"], e["reddit_mentions_24h"] = (a[0], a[1]) if a else (None, None)
        e["communities"], e["communities_24h"] = comm.get(t, [0, 0])
        e["last"] = num(qt.get("last")) or None
        items.append(e)
    items.sort(key=lambda x: (x["setup"] is None or x["ambig"], -x["score"]))
    mins = NOW.hour * 60 + NOW.minute
    in_window = state == "open" and sess == NOW.date() and hm(cfg["entry_after"]) <= mins <= until_min(cfg)
    for e in items[:10]:
        if e["setup"] and not e["ambig"] and e["score"] >= cfg["min_score"] - 10:
            runup = e["setup"] == "EARNINGS RUN-UP"
            if runup:
                e["exit_by"] = e["earn"]["exit_by"]
            c, why = pick_contract(e["t"], e["dir"], cfg, sess, state == "open", e.get("last") or e["close"], e["rv"],
                                   s2d(e["earn"]["date"]) if runup else None)
            e["contract_note"] = why
            if c:
                e["contract"], e["plan"] = c, plan(c, cfg)
                e["plan"]["stock_stop"] = stock_stop_level(e.get("last") or e["close"], e["dir"], e["rv"], cfg)
                e["iv_rv"] = round(c["iv"] / e["rv"], 2) if c["iv"] and e["rv"] else None
    for e in items:
        ok = e["setup"] and not e["ambig"]
        has_c = bool(e.get("plan") and e["plan"]["n"] > 0)
        # options always get pricier before a report, so the IV/RV test doesn't apply to run-ups
        cheap = e["setup"] == "EARNINGS RUN-UP" or e.get("iv_rv") is None or e["iv_rv"] <= cfg["max_iv_rv"]
        e["checks"] = {"setup": bool(ok), "score": e["score"] >= cfg["min_score"], "not_priced": bool(cheap and (e["setup"] not in ("FOMO", "FEAR CASCADE", "IGNITION", "CONTINUATION")
                                                     or -AGAINST < e["dir"] * e.get("move_n", 0) < 1.5)),
                       "confirm": e["confirm"], "contract": has_c}
        has_c = has_c and e["checks"]["not_priced"]
        e["fund"] = e["t"] in FUNDS
        if not ok or e["fund"]:
            e["status"] = "skip"          # index funds aren't traded: the crowd is too small a part of what moves them
        elif e["score"] >= cfg["min_score"] and has_c and e["confirm"] is True and in_window:
            e["status"] = "go"
        elif e["score"] >= cfg["min_score"] and has_c and e["confirm"] is None:
            e["status"] = "prep"
        else:
            e["status"] = "wait"
        for k in ("exh", "avg_vol", "low3"):
            e.pop(k, None)
    order = {"go": 0, "prep": 1, "wait": 2, "skip": 3}
    items.sort(key=lambda x: (order[x["status"]], -x["score"]))
    return items


# ---------------------------------------------------------------- forward paper test
def forward(cfg, items, ape, state, sess, step=15):
    """Paper trading. step = minutes until the next check (15 for the main job, 1 for the watcher)."""
    fw = load("forward.json", {"open": [], "closed": []})
    if not TOKEN:
        return fw
    today = d2s(NOW.date())
    mins = NOW.hour * 60 + NOW.minute
    if fw["open"]:
        q = quotes(list(dict.fromkeys([p["symbol"] for p in fw["open"]] + [p["t"] for p in fw["open"]])))
        still = []
        for p in fw["open"]:
            qt = q.get(p["symbol"]) or {}
            bid = num(qt.get("bid"), None) if qt.get("bid") is not None else None
            reason = None
            if bid is not None and state == "open":
                p["bid"], p["checked"] = bid, NOW.strftime("%Y-%m-%d %H:%M")
                p["peak"] = max(p.get("peak", 0), bid)
                rr = bid / p["entry"] - 1
                held = (NOW - dt.datetime.fromisoformat(p["opened"])).total_seconds() / 60
                spot = num((q.get(p["t"]) or {}).get("last"), None)
                lvl = p.get("stock_stop")
                if not p.get("armed") and lvl and spot and (spot <= lvl if p["dir"] > 0 else spot >= lvl):
                    reason = "Stock stop"      # the stock moved against the crowd's call: the thesis is wrong
                elif not p.get("armed") and rr <= -cfg["sl"]:
                    reason = "Stop"            # backstop on the option itself
                elif cfg["mode"] == "strict" and rr >= cfg["tp"]:
                    reason = "Target"
                elif cfg["mode"] != "strict" and (p.get("armed") or rr >= cfg["tp"]):
                    p["armed"] = True
                    if bid <= p["peak"] * (1 - cfg["trail"]):
                        reason = "Trailing stop"
                a = ape.get(p["t"])
                heat = round(a[0] / max(a[1], 1), 3) if a else None
                if heat is not None:   # buzz is tracked for the record; past the target only the price drop sells
                    p["heat"] = heat if p.get("heat") is None else max(p["heat"], heat)
                multi = bool(p.get("exit_by"))
                # past the target, a rising winner is never sold just because time passed
                if not reason and not multi and not p.get("armed") and held >= cfg["hold_minutes"]:
                    reason = "Time limit"
                # close on the last check that can happen before flat_by
                if not reason and mins + step > flat_min(cfg) and (not multi or today >= p["exit_by"]):
                    reason = "Before earnings" if multi else "End of day"
            elif p.get("exit_by") and state != "open":
                if today > p["exit_by"] or (today == p["exit_by"] and mins >= close_min()):
                    reason = "Market closed before exit"  # a late run missed the planned exit: last bid seen
                    bid = p.get("bid", p["entry"])
            elif state != "open" and (p["opened"][:10] < today or mins >= close_min()):
                reason = "Market closed before exit"  # a late run missed the close: exit at the last bid seen
                bid = p.get("bid", p["entry"])
            if reason:
                pnl = (bid - p["entry"]) * 100 * p["n"] - cfg["commission_per_contract"] * p["n"] * 2
                p.update({"exit": bid, "closed": NOW.isoformat(timespec="minutes"), "reason": reason, "pnl": round(pnl, 2),
                          "ret": round(pnl / (p["entry"] * 100 * p["n"]), 4)})
                fw["closed"].append(p)
            else:
                still.append(p)
        fw["open"] = still
    if state == "open" and sess == NOW.date():
        done_today = [p for p in fw["closed"] + fw["open"] if p["opened"][:10] == today]
        realized = sum(p["pnl"] for p in fw["closed"] if p["opened"][:10] == today)
        for e in items:
            if e["status"] != "go":
                continue
            if len(fw["open"]) >= cfg["max_positions"] or len(done_today) >= cfg["max_trades_per_day"] or -realized >= cfg["max_daily_loss"]:
                break
            if any(p["t"] == e["t"] for p in done_today + fw["open"]):
                continue
            c = e["contract"]
            # buy at the live ask right now, not the price from the last signal run
            lq = quotes([c["symbol"]]).get(c["symbol"]) or {}
            ask, bid = num(lq.get("ask"), None), num(lq.get("bid"), None)
            if not ask or ask <= 0:
                ask, bid = c["ask"], c["bid"]
            if bid and ask and (ask - bid) / ask > cfg["max_spread"] * 1.5:
                log("forward: skipped", e["t"], "spread too wide at entry")
                continue
            n = max(1, int(cfg["size"] // (ask * 100)))   # size 0 = always 1 contract
            p = {"t": e["t"], "dir": e["dir"], "setup": e["setup"], "state": e["state"], "phase": e["phase"], "score": e["score"], "symbol": c["symbol"],
                 "strike": c["strike"], "type": c["type"], "exp": c["exp"], "n": n, "entry": ask, "bid": bid if bid is not None else c["bid"],
                 "opened": NOW.isoformat(timespec="minutes"), "underlying_open": e.get("last"),
                 "stock_stop": stock_stop_level(e.get("last"), e["dir"], e.get("rv"), cfg)}
            if e.get("exit_by"):
                p["exit_by"] = e["exit_by"]
            p["weekday"] = NOW.strftime("%a")
            fw["open"].append(p)
            done_today.append(p)
            log("forward: opened", p["t"], p["symbol"], p["n"], "@", p["entry"])
    fw["closed"] = fw["closed"][-2000:]
    return fw


# ---------------------------------------------------------------- historical study (stock direction only)
def research(cfg, mood, earn):
    days = sorted(mood)
    if len(days) < 40 or not TOKEN:
        return None
    counts = {}
    for d in days:
        for t in mood[d]:
            counts[t] = counts.get(t, 0) + 1
    tickers = [t for t, c in counts.items() if c >= 3 or t in CORE]
    start = s2d(days[0]) - dt.timedelta(days=40)
    px = {}
    for t in tickers:
        _hist.pop(t, None)
        rows = history(t, start)
        if rows:
            px[t] = rows
    rows = []
    for t, prices in px.items():
        dates = [r[0] for r in prices]
        for i in range(12, len(prices)):
            D = dates[i]
            f = features(t, s2d(D), mood, prices[:i], None, earn.get(t))
            if not f:
                continue
            o, c, prev = prices[i][1], prices[i][4], prices[i - 1][4]
            gap = o / prev - 1
            f["gap"] = gap
            e = evaluate(f)
            nxt = prices[i + 1][4] / c - 1 if i + 1 < len(prices) else None
            hold = c / o - 1  # intraday setups: open to close
            if e["setup"] == "EARNINGS RUN-UP":  # held from the open to the close of the session before the report
                xb = f["earn"]["exit_by"]
                j = max((k for k in range(i, len(prices)) if dates[k] <= xb), default=None)
                hold = prices[j][4] / o - 1 if j is not None and dates[-1] >= xb else None
            rows.append({"d": D, "t": t, "phase": f["phase"], "s": f["s"], "setup": e["setup"] if not e["ambig"] else None, "dir": e["dir"], "confirm": e["confirm"],
                         "score": e["score"], "oc": c / o - 1, "cc": c / prev - 1, "next": nxt, "ret1": f["ret1"], "mom5": f["mom5"],
                         "ratio": f["ratio"], "hold": hold, "earn_s": f["earn"]["sessions"] if f["earn"] else None,
                         "wd": s2d(D).weekday()})
    if not rows:
        return None
    rows.sort(key=lambda r: r["d"])
    cut = rows[int(len(rows) * 0.7)]["d"]

    def summarize(sel, ret_key, sign_fn):
        out = {}
        for part, rr in (("discovery", [r for r in sel if r["d"] < cut]), ("holdout", [r for r in sel if r["d"] >= cut])):
            vals = [(sign_fn(r), r[ret_key]) for r in rr if r[ret_key] is not None and sign_fn(r)]
            n = len(vals)
            k = sum(1 for s, v in vals if s * v > 0)
            avg = statistics.mean(s * v for s, v in vals) if n else None
            out[part] = {"n": n, "acc": round(k / n, 4) if n else None, "ci": wilson(k, n), "avg": round(avg, 5) if avg is not None else None}
        return out

    sign = lambda x: 1 if x > 0 else -1 if x < 0 else 0
    result = {"generated": NOW.isoformat(timespec="minutes"), "cut": cut, "first": rows[0]["d"], "last": rows[-1]["d"],
              "tickers": len(px), "observations": len(rows), "setups": {}, "tests": {}}
    traded = [r for r in rows if r["setup"] and r["confirm"]]
    result["setups"]["ALL (confirmed)"] = summarize(traded, "hold", lambda r: r["dir"])
    for s in ("EARNINGS RUN-UP", "FOMO", "FEAR CASCADE", "IGNITION", "CONTINUATION", "RECOVERY", "EXHAUSTION", "DENIAL", "CAPITULATION"):
        result["setups"][s] = summarize([r for r in traded if r["setup"] == s], "hold", lambda r: r["dir"])
    result["setups"]["Price momentum only"] = summarize([r for r in rows if abs(r["mom5"]) > 0.03], "oc", lambda r: sign(r["mom5"]))
    result["phases"] = {ph: summarize([r for r in rows if r["phase"] == ph and abs(r["s"]) > 0.15], "next", lambda r: sign(r["s"]))
                        for ph in PHASES}
    # Reproduce the three earlier hypotheses: yesterday's move predicts today's close-to-close move.
    result["tests"]["H-001 momentum only"] = summarize(rows, "cc", lambda r: sign(r["ret1"]))
    result["tests"]["H-002 momentum + buzz ≥ 1.25×"] = summarize([r for r in rows if r["ratio"] >= 1.25], "cc", lambda r: sign(r["ret1"]))
    result["tests"]["H-003 momentum + buzz ≥ 2×"] = summarize([r for r in rows if r["ratio"] >= 2.0], "cc", lambda r: sign(r["ret1"]))
    near = lambda r: r["earn_s"] is not None and r["earn_s"] <= 10
    result["tests"]["Setups, earnings ≤10 sessions away"] = summarize([r for r in traded if near(r)], "hold", lambda r: r["dir"])
    result["tests"]["Setups, no earnings soon"] = summarize([r for r in traded if not near(r)], "hold", lambda r: r["dir"])
    result["tests"]["Setups on Mondays"] = summarize([r for r in traded if r["wd"] == 0], "hold", lambda r: r["dir"])
    result["tests"]["Setups, Tuesday to Friday"] = summarize([r for r in traded if r["wd"] != 0], "hold", lambda r: r["dir"])
    return result


# ---------------------------------------------------------------- main
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import notify  # phone alerts through ntfy; does nothing without the NTFY_TOPIC secret
except Exception:
    notify = None


# ---------------------------------------------------------------- whispers
WHISPER_MIN = 3   # below this, a "rise" is just one or two people


def _lean(i):
    m = i.get("mood_raw")
    return "mixed" if m is None or abs(m) < 0.15 else "upbeat" if m > 0 else "fearful"


def whispers(items, sess, cfg):
    """Stocks under the comment minimum whose chatter is climbing. Watch only: never traded.
    Each one is logged in whispers.json, with whether it later reached the minimum (became a conversation),
    how many days that took, and whether it then had a trade setup. Returns (top 5, stats, newly graduated)."""
    need, today = cfg["min_comments"], d2s(sess)
    by_t = {i["t"]: i for i in items}
    cur = [i for i in items if WHISPER_MIN <= i.get("comments", 0) < need
           and i["comments"] > i.get("comments_prev", 0) and i.get("ratio", 0) >= 1.0]
    cur.sort(key=lambda i: (-(i["comments"] - i.get("comments_prev", 0)), -i["ratio"]))
    book = load("whispers.json", {"log": []})
    grads = []
    for e in book["log"]:
        if e.get("graduated") or e.get("faded"):
            continue
        i = by_t.get(e["t"])
        if i and i.get("comments", 0) >= need:
            e.update(graduated=today, days=(sess - s2d(e["first"])).days, comments=i["comments"],
                     setup=i.get("setup"), dir=i.get("dir"), status=i.get("status"))
            grads.append(e)
        elif (sess - s2d(e["last"])).days > 7:
            e["faded"] = True
    live = {e["t"]: e for e in book["log"] if not e.get("graduated") and not e.get("faded")}
    for i in cur:
        e = live.get(i["t"])
        if e:
            e["last"], e["peak"] = today, max(e.get("peak", 0), i["comments"])
        else:
            live[i["t"]] = {"t": i["t"], "first": today, "last": today, "peak": i["comments"], "lean": _lean(i)}
            book["log"].append(live[i["t"]])
    book["log"] = book["log"][-1000:]
    save("whispers.json", book)
    grad = [e for e in book["log"] if e.get("graduated")]
    stats = {"tracked": len(book["log"]), "graduated": len(grad), "faded": sum(1 for e in book["log"] if e.get("faded")),
             "avg_days": round(statistics.mean(e["days"] for e in grad), 1) if grad else None,
             "became_signal": sum(1 for e in grad if e.get("setup"))}
    top = [{"t": i["t"], "comments": i["comments"], "prev": i.get("comments_prev", 0), "ratio": i["ratio"],
            "lean": _lean(i), "phase": i.get("phase"), "since": live[i["t"]]["first"]} for i in cur[:5]]
    return top, stats, grads


# ---------------------------------------------------------------- signal accuracy (record only, never trades)
def accuracy(items, sess):
    """Direction scoreboard. Every call or put signal is logged once per stock per session, with the price when it
    first appeared, then scored by whether the stock moved that way by that session's close and the next session's.
    Traded or not, so it builds evidence much faster than the paper trades do. Never changes a score or a trade."""
    book = load("accuracy.json", {"log": []})
    sd, have = d2s(sess), {(e["session"], e["t"]) for e in book["log"]}
    for i in items:
        if i.get("setup") and not i.get("ambig") and i.get("dir") and (sd, i["t"]) not in have:
            ref = i.get("last") or i.get("close")
            if ref:
                book["log"].append({"t": i["t"], "session": sd, "dir": i["dir"], "setup": i["setup"], "status": i["status"],
                                    "phase": i.get("phase"), "ref": round(ref, 4), "at": NOW.isoformat(timespec="minutes")})
    today = d2s(NOW.date())
    for e in book["log"]:
        if e.get("next") is not None or e["session"] >= today:   # a session is scored once its daily close exists
            continue
        rows = history(e["t"], s2d(e["session"]) - dt.timedelta(days=5)) if TOKEN else []
        day = next((r[4] for r in rows if r[0] == e["session"]), None)
        nxt = next((r[4] for r in rows if r[0] > e["session"]), None)
        if day and e.get("day") is None:
            e["day"] = round(day / e["ref"] - 1, 4)
        if nxt:
            e["next"] = round(nxt / e["ref"] - 1, 4)
    book["log"] = book["log"][-3000:]
    save("accuracy.json", book)
    done = [e for e in book["log"] if e.get("day") is not None]

    def grp(rows):
        if not rows:
            return {"n": 0}
        nx = [e for e in rows if e.get("next") is not None]
        return {"n": len(rows), "right": sum(1 for e in rows if e["day"] * e["dir"] > 0),
                "n_next": len(nx), "right_next": sum(1 for e in nx if e["next"] * e["dir"] > 0),
                "avg": round(statistics.mean(e["day"] * e["dir"] for e in rows), 4)}
    recent = sorted(done, key=lambda e: (e["session"], e["at"]))[-10:][::-1]
    return {"all": grp(done), "calls": grp([e for e in done if e["dir"] > 0]), "puts": grp([e for e in done if e["dir"] < 0]),
            "setups": {k: grp([e for e in done if e["setup"] == k]) for k in sorted({e["setup"] for e in done})},
            "pending": len(book["log"]) - len(done),
            "recent": [{k: e.get(k) for k in ("t", "session", "dir", "setup", "status", "day", "next")} for e in recent]}


# ---------------------------------------------------------------- crowd lifecycle curve (measure only, never trade)
LIFE_HORIZONS = (1, 2, 5, 10, 20)     # sessions after the day the crowd was read
LIFE_MIN_COMMENTS = 3                 # whispers count too: the point is to learn how much chatter is enough
LIFE_MIN_MOOD = 0.15                  # a clear lean, the same bar the setups use
LIFE_BENCH = "SPY"
LIFE_BUDGET = 120                     # most price histories fetched per run, to stay inside Tradier's limits
FUNDS = {"SPY", "QQQ", "IWM", "DIA", "VOO", "VTI", "TQQQ", "SQQQ", "SPXL", "SPXS", "UPRO", "SOXL", "SOXS", "SMH", "SOXX",
         "ARKK", "XLF", "XLE", "XLK", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC", "GLD", "SLV", "GDX", "USO",
         "TLT", "HYG", "LQD", "EEM", "EFA", "FXI", "KWEB", "UVXY", "VXX", "SVXY", "IBIT", "FBTC", "ETHA", "BITO", "MSTU",
         "MSTX", "NVDL", "TSLL", "KRE", "XBI", "JETS", "TNA", "TZA", "LABU", "LABD", "BOIL", "KOLD", "UNG", "SCHD"}


def _closes(t, start):
    """Daily closes by date, fetched fresh (the shared history cache may start later than needed)."""
    d = tradier("/markets/history", symbol=t, interval="daily", start=d2s(start), end=d2s(NOW.date()))
    return {r["date"]: num(r["close"]) for r in aslist(((d or {}).get("history") or {}).get("day")) if r.get("close") is not None}


def _bucket(v, edges, labels):
    for e, l in zip(edges, labels):
        if v < e:
            return l
    return labels[-1]


def lifecycle(items, state):
    """The crowd lifecycle curve. Once per session, after the close, every stock with a clear crowd mood is logged with
    its stage, mood, chatter and setup. Later runs score it against the market (SPY) 1, 2, 5, 10 and 20 sessions on:
    did the stock beat the market in the mood's direction? Market-adjusted, so a day when everything rallies can't make
    the bulls look smart. Shows where the crowd leads price, where it reverses, and for how long. Never trades."""
    book = load("lifecycle.json", {"log": []})
    today, mins = NOW.date(), NOW.hour * 60 + NOW.minute
    if not (is_session(today) and state != "open" and mins >= close_min(today)):
        return None                                   # only after a session has closed
    td = d2s(today)
    if book.get("logged") != td:
        for i in items:
            s, c = i.get("s") or 0, i.get("comments") or 0
            if abs(s) >= LIFE_MIN_MOOD and c >= LIFE_MIN_COMMENTS:
                book["log"].append({"t": i["t"], "day": td, "dir": 1 if s > 0 else -1, "mood": round(s, 3),
                                    "comments": c, "ratio": i.get("ratio"), "phase": i.get("phase"), "setup": i.get("setup"),
                                    "status": i.get("status"), "score": i.get("score"), "fund": i["t"] in FUNDS})
        book["logged"] = td
    # score: once a day is enough (prices only change once per session); retried hourly if Tradier had a hiccup
    if TOKEN and book.get("scored") != td:
        stale = d2s(today - dt.timedelta(days=45))     # 20 sessions fit well inside 45 days; older gaps are missing prices
        todo = [e for e in book["log"] if any(f"x{h}" not in e for h in LIFE_HORIZONS) and stale <= e["day"] < td]
        need = {}
        for e in todo:
            need[e["t"]] = min(need.get(e["t"], e["day"]), e["day"])
        tickers = sorted(need, key=lambda t: need[t])[:LIFE_BUDGET]
        first = min(need.values()) if need else td
        bench = _closes(LIFE_BENCH, s2d(first) - dt.timedelta(days=7)) if need else {}
        bdays = sorted(bench)
        closes = {t: _closes(t, s2d(need[t]) - dt.timedelta(days=7)) for t in tickers if t != LIFE_BENCH}
        closes[LIFE_BENCH] = bench
        for e in todo:
            px = closes.get(e["t"])
            if not px or e["day"] not in px or e["day"] not in bench:
                continue
            after = [d for d in bdays if d > e["day"]]
            for h in LIFE_HORIZONS:
                if f"x{h}" in e or len(after) < h:
                    continue
                d = after[h - 1]
                if d not in px:
                    continue
                stock = px[d] / px[e["day"]] - 1
                mkt = bench[d] / bench[e["day"]] - 1
                e[f"x{h}"] = round(e["dir"] * (stock - mkt), 4)     # + means it beat the market the way the crowd leaned
        if len(tickers) == len(need):
            book["scored"] = td
    book["log"] = book["log"][-20000:]

    def grp(rows):
        out = {}
        for h in LIFE_HORIZONS:
            v = [e[f"x{h}"] for e in rows if f"x{h}" in e]
            out[str(h)] = {"n": len(v), "hit": round(sum(1 for x in v if x > 0) / len(v), 3), "avg": round(statistics.mean(v), 4)} if v else {"n": 0}
        return out

    def by(keyf, order):
        return [{"k": k, **{"h": grp([e for e in book["log"] if keyf(e) == k])}} for k in order]
    L = book["log"]
    book["summary"] = {
        "generated": NOW.isoformat(timespec="minutes"), "n": len(L), "days": len({e["day"] for e in L}),
        "all": grp(L),
        "stage": by(lambda e: e.get("phase"), ["Dormancy", "Emergence", "Acceleration", "Euphoria", "Exhaustion"]),
        "lean": by(lambda e: "Bullish" if e["dir"] > 0 else "Bearish", ["Bullish", "Bearish"]),
        "chatter": by(lambda e: _bucket(e["comments"], (10, 25, 50), ("3–9 comments", "10–24", "25–49", "50+")),
                      ["3–9 comments", "10–24", "25–49", "50+"]),
        "strength": by(lambda e: _bucket(abs(e["mood"]), (0.3, 0.5), ("Mild", "Clear", "Strong")), ["Mild", "Clear", "Strong"]),
        "kind": by(lambda e: "Fund" if e.get("fund") else "Single stock", ["Single stock", "Fund"]),
        "signal": by(lambda e: "Had a setup" if e.get("setup") else "Mood only", ["Had a setup", "Mood only"]),
    }
    save("lifecycle.json", book)
    return book["summary"]


# ---------------------------------------------------------------- shadow exits (measure only, never trade)
SHADOW_MAX_SESSIONS = 3     # multi-day version: sell at the end of the 3rd session held at the latest
SHADOW_NEAR_EXP = 2         # ...or when the contract has 2 calendar days or less left


def crowd_turned(i, direction):
    """Why the crowd has turned against a trade, or None if it still backs it. Only the crowd read counts here,
    not the contract or the opening move, which are entry checks."""
    if not i:
        return "Crowd faded"                      # dropped out of the scored list: not enough chatter left
    if i.get("phase") in ("Euphoria", "Exhaustion"):
        return "Crowd peaked"                     # the late crowd has arrived: the theory's exit
    if not i.get("setup") or i.get("ambig") or i.get("dir") != direction:
        return "Crowd turned"                     # the signal is gone, mixed or flipped
    if (i.get("checks") or {}).get("score") is False:
        return "Crowd cooled"
    return None


def shadow(cfg, items, state, sess):
    """Shadow exits: for every paper trade, two alternative exits that hold through price dips while the crowd
    still backs the trade. 'day' sells by flat_by the same day; 'multi' may hold up to 3 sessions. Both keep the
    option backstop. Checked on each engine run (every 15 minutes), so the prices are estimates. Reads
    forward.json, writes shadow.json only: it never opens, closes or changes a real paper trade."""
    fw = load("forward.json", {"open": [], "closed": []})
    sh = load("shadow.json", {"trades": []})
    have = {r["key"] for r in sh["trades"]}
    for p in fw["open"] + fw["closed"]:
        k = p["symbol"] + "|" + p["opened"]
        if k not in have:
            base = {"exit": None, "closed": None, "reason": None, "bid": p.get("bid"), "checked": None}
            sh["trades"].append({"key": k, "t": p["t"], "symbol": p["symbol"], "dir": p["dir"], "setup": p.get("setup"),
                                 "strike": p.get("strike"), "type": p.get("type"), "exp": p.get("exp"), "n": p.get("n", 1),
                                 "entry": p["entry"], "opened": p["opened"], "exit_by": p.get("exit_by"),
                                 "day": dict(base), "multi": dict(base)})
            have.add(k)
    by_t = {i["t"]: i for i in items}
    live = [r for r in sh["trades"] if r["day"]["exit"] is None or r["multi"]["exit"] is None]
    today, mins = NOW.date(), NOW.hour * 60 + NOW.minute
    last_check = mins + 15 > flat_min(cfg)           # the last engine run that can happen before flat_by
    q = quotes(list(dict.fromkeys(r["symbol"] for r in live))) if live and TOKEN and state == "open" else {}
    for r in live:
        opened = dt.date.fromisoformat(r["opened"][:10])
        held = sum(1 for k in range((today - opened).days + 1) if is_session(opened + dt.timedelta(days=k)))
        bid = num((q.get(r["symbol"]) or {}).get("bid"), None)
        turned = crowd_turned(by_t.get(r["t"]), r["dir"]) if items else None
        for name in ("day", "multi"):
            v = r[name]
            if v["exit"] is not None:
                continue
            reason = None
            if (name == "day" and opened < today) or (name == "multi" and held > SHADOW_MAX_SESSIONS):
                # its exit day has passed without a check (a run was missed): close at the last price seen
                reason = "Market closed before exit"
            elif state == "open" and bid is not None:
                v["bid"], v["checked"] = bid, NOW.strftime("%Y-%m-%d %H:%M")
                exp_left = (dt.date.fromisoformat(r["exp"]) - today).days if r.get("exp") else 99
                if bid <= r["entry"] * (1 - cfg["sl"]):
                    reason = "Backstop"
                elif turned:
                    reason = turned
                elif name == "day" and last_check:
                    reason = "End of day"
                elif name == "multi" and last_check and (held >= SHADOW_MAX_SESSIONS or exp_left <= SHADOW_NEAR_EXP
                                                         or (r.get("exit_by") and d2s(today) >= r["exit_by"])):
                    reason = "Day limit" if held >= SHADOW_MAX_SESSIONS else "Near expiration" if exp_left <= SHADOW_NEAR_EXP else "Before earnings"
            if reason:
                px = v["bid"] if v["bid"] is not None else r["entry"]
                pnl = (px - r["entry"]) * 100 * r["n"] - cfg["commission_per_contract"] * r["n"] * 2
                v.update({"exit": px, "closed": NOW.isoformat(timespec="minutes"), "reason": reason, "pnl": round(pnl, 2),
                          "ret": round(pnl / (r["entry"] * 100 * r["n"]), 4)})
    sh["trades"] = sh["trades"][-2000:]

    actual = {p["symbol"] + "|" + p["opened"]: p for p in fw["closed"]}

    def grp(rows):
        if not rows:
            return {"n": 0}
        return {"n": len(rows), "wins": sum(1 for x in rows if x["pnl"] > 0), "total": round(sum(x["pnl"] for x in rows), 2),
                "avg": round(statistics.mean(x["ret"] for x in rows), 4), "worst": round(min(x["pnl"] for x in rows), 2)}
    # compare only trades where all three versions have finished, so the rows are like for like
    done = [r for r in sh["trades"] if r["key"] in actual and r["day"]["exit"] is not None and r["multi"]["exit"] is not None]
    sh["summary"] = {"actual": grp([actual[r["key"]] for r in done]), "day": grp([r["day"] for r in done]),
                     "multi": grp([r["multi"] for r in done]), "pending": len(sh["trades"]) - len(done),
                     "generated": NOW.isoformat(timespec="minutes")}
    save("shadow.json", sh)
    return sh


def broker_timing(items, cfg, sess, state, cap=10):
    """Display only: Tradier's view of each whisper (price move, and how pricey its options are) for the page's
    early / building / too-late colors. Runs after the paper test, and never feeds a score, a status or a trade."""
    out = {}
    loose = {**cfg, "min_open_interest": 50, "max_spread": 0.5}  # only reading the option price level, not trading it
    ws = [i for i in items if i.get("phase") != "Dormancy" and i["comments"] > i.get("comments_prev", 0)
          and WHISPER_MIN <= i["comments"] < cfg["min_comments"]]
    ws.sort(key=lambda i: (i["priced"] >= 1.5, -i["comments"]))
    for i in ws[:cap]:
        o = {"priced": i["priced"], "mom5": i["mom5"], "iv_rv": None}
        try:
            c, _ = pick_contract(i["t"], 1 if i["s"] >= 0 else -1, loose, sess, state == "open", i.get("last") or i["close"], i["rv"])
            if c and c["iv"] and i["rv"]:
                o["iv_rv"] = round(c["iv"] / i["rv"], 2)
        except Exception as ex:
            log("timing:", i["t"], ex)
        out[i["t"]] = o
    return out


def alerts(state, sess, items, whisper_list=None):
    """Morning briefing (once, premarket from 8:00 ET) and daily recap (once, after 4:05 PM ET)."""
    sent = load("notify.json", {})
    today, mins = d2s(NOW.date()), NOW.hour * 60 + NOW.minute
    ready = [i for i in items if i.get("status") == "prep"]
    told = set((sent.get("prepared") or {}).get(d2s(sess), []))
    if state == "premarket" and mins >= 8 * 60 and sess == NOW.date() and sent.get("briefing") != today:
        notify.briefing(items, NOW.strftime("%a %b %-d"), whisper_list)
        sent["briefing"] = today
        told |= {i["t"] for i in ready}   # the briefing already named them
    new = [i for i in ready if i["t"] not in told]
    if new:   # a stock turned Prepare since the last alert: tell right away, any hour, once per session
        notify.prepared(new, sess.strftime("%a %b %-d"))
        told |= {i["t"] for i in new}
    sent["prepared"] = {d2s(sess): sorted(told)}
    if state in ("postmarket", "closed") and mins >= 16 * 60 + 5 and is_session(NOW.date()) and sent.get("recap") != today:
        fw = load("forward.json", {"open": [], "closed": []})
        notify.recap([p for p in fw["closed"] if str(p.get("closed", ""))[:10] == today], fw["open"])
        sent["recap"] = today
    save("notify.json", sent)


def main():
    os.makedirs(DATA, exist_ok=True)
    cfg = dict(DEFAULT_CFG)
    user_cfg = load("config.json", None)
    if user_cfg is None:
        save("config.json", DEFAULT_CFG)
    else:
        cfg.update({k: v for k, v in user_cfg.items() if k in DEFAULT_CFG})
    CFG.update(cfg)
    state, sess, gap_known = market_clock()
    log(f"now {NOW:%Y-%m-%d %H:%M} ET · market {state} · session {sess} · tradier {'on' if TOKEN else 'off'}{' (sandbox)' if SANDBOX else ''}")
    mood = update_mood(load_mood())
    if mood:
        update_calendar(s2d(min(mood)))
    ape = collect_apewisdom()
    comm = collect_communities()
    update_buzz(ape, state)
    universe = CORE + [t.upper() for t in cfg.get("watchlist_extra", [])] + recent_tickers(mood, sess)
    earn = update_earnings(universe)
    items = build_signals(cfg, mood, ape, comm, state, sess, gap_known, earn) if TOKEN else []
    if os.environ.get("WATCHER_ACTIVE") == "1":
        log("paper trading: the 1-minute watcher is running, so it handles trades")
    else:
        before = load("forward.json", {"open": [], "closed": []})
        fw = forward(cfg, items, ape, state, sess)
        save("forward.json", fw)
        if notify:
            notify.trade_events(before, fw)
    wl, wstats, grads = whispers(items, sess, cfg) if items else ([], {}, [])
    if notify:
        for e in grads:
            notify.graduated(e, cfg["min_comments"])
        alerts(state, sess, items, wl)
    try:
        timing = broker_timing(items, cfg, sess, state) if items else {}
    except Exception as ex:
        timing = {}
        log("timing: skipped,", ex)
    try:
        acc = accuracy(items, sess) if TOKEN else None
    except Exception as ex:
        acc = None
        log("accuracy: skipped,", ex)
    if os.environ.get("INRTIA_LIFECYCLE") != "0":
        try:
            lifecycle(items, state)
        except Exception as ex:
            log("lifecycle: skipped,", ex)
    if os.environ.get("INRTIA_SHADOW") != "0":
        try:
            shadow(cfg, items, state, sess)
        except Exception as ex:
            log("shadow: skipped,", ex)
    status = {"tradier": bool(TOKEN), "sandbox": SANDBOX, "apewisdom": len(ape), "mood_days": len(mood),
              "earnings": sum(1 for v in earn.values() if v),
              "mood_last": max(mood) if mood else None}
    save("signals.json", {"generated": NOW.isoformat(timespec="minutes"), "market": state, "session": d2s(sess),
                          "gap_known": gap_known, "close_at": close_min(sess), "config": cfg, "status": status, "items": items[:60],
                          "whispers": wl, "whisper_stats": wstats, "timing": timing, "accuracy": acc})
    res = load("research.json", None)
    if (state in ("postmarket", "closed") and (not res or res.get("generated", "")[:10] != d2s(NOW.date()))) or (res is None and len(mood) >= 40):
        counts = {}
        for d in mood:
            for t in mood[d]:
                counts[t] = counts.get(t, 0) + 1
        r = research(cfg, mood, update_earnings([t for t, c in counts.items() if c >= 3] + CORE))
        if r:
            save("research.json", r)
            log("research: updated,", r["observations"], "observations")
    log("done:", len(items), "tickers scored;", sum(1 for i in items if i["status"] in ("go", "prep")), "go/prep")


if __name__ == "__main__":
    main()
