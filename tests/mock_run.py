"""Offline end-to-end test: runs scripts/inrtia.py against a fake market (no network).

Usage: python3 tests/mock_run.py
Creates a scratch copy of the repo in /tmp and runs a premarket, open, midday and after-close cycle.
"""
import datetime as dt, importlib.util, json, math, os, random, shutil, sys, urllib.parse

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = "/tmp/inrtia-mock"
shutil.rmtree(WORK, ignore_errors=True)
shutil.copytree(SRC, WORK, ignore=shutil.ignore_patterns("data", ".git"))
os.environ["TRADIER_TOKEN"] = "mock"
spec = importlib.util.spec_from_file_location("inrtia", os.path.join(WORK, "scripts", "inrtia.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.time.sleep = lambda s: None
ET = m.ET

rng = random.Random(7)
TICKERS = m.CORE + ["GME", "AMC", "SPY", "QQQ", "LCID", "NIO", "BABA", "DIS", "PYPL", "ROKU", "UPST", "MARA", "RIOT", "CVNA", "DKNG",
                    "SNAP", "PINS", "ABNB", "LYFT", "ZM"]
START = dt.date(2025, 6, 1)
END = dt.date(2026, 12, 18)
DAYS = [START + dt.timedelta(days=i) for i in range((END - START).days + 1)]
TD = [d for d in DAYS if d.weekday() < 5]
PX = {}
for t in TICKERS:
    p, rows = rng.uniform(20, 400), {}
    vol = rng.uniform(0.3, 0.8) / math.sqrt(252)
    for d in TD:
        o = p * math.exp(rng.gauss(0, vol * 0.4))
        c = o * math.exp(rng.gauss(0, vol * 0.9))
        rows[d.isoformat()] = (round(o, 2), round(max(o, c) * 1.01, 2), round(min(o, c) * 0.99, 2), round(c, 2), int(rng.uniform(2e6, 5e7)))
        p = c
    PX[t] = rows
MOOD = {}
for d in DAYS:
    top = rng.sample(TICKERS, 50)
    MOOD[d.isoformat()] = [{"ticker": t, "sentiment_score": round(rng.gauss(0.12, 0.12), 3), "no_of_comments": int(rng.lognormvariate(4, 1)),
                            "sentiment": "Bullish"} for t in top]
NOW_HOLDER = {}


def bs(S, K, T, v, call):
    from math import log, sqrt, exp, erf
    N = lambda x: 0.5 * (1 + erf(x / sqrt(2)))
    T = max(T, 1e-4)
    d1 = (log(S / K) + 0.5 * v * v * T) / (v * sqrt(T))
    d2 = d1 - v * sqrt(T)
    return (S * N(d1) - K * N(d2), N(d1)) if call else (K * N(-d2) - S * N(-d1), N(d1) - 1)


def spot(t):
    now = NOW_HOLDER["now"]
    d = now.date().isoformat()
    rows = PX[t]
    if d in rows:
        o, h, l, c, v = rows[d]
        mins = now.hour * 60 + now.minute
        frac = min(1, max(0, (mins - 570) / 390))
        return o + (c - o) * frac + rng.gauss(0, o * 0.003), rows, d
    prev = max(k for k in rows if k < d)
    return rows[prev][3], rows, d


def fake_get(url, headers=None, tries=3):
    u = urllib.parse.urlparse(url)
    q = dict(urllib.parse.parse_qsl(u.query))
    now = NOW_HOLDER["now"]
    if "tradestie" in u.netloc:
        return MOOD.get(q["date"])
    if "apewisdom" in u.netloc:
        if "/page/" in u.path or not u.path.endswith("all-stocks"):
            if not u.path.endswith("all-stocks") and "/page/" not in u.path:
                return {"count": 20, "pages": 1, "results": [{"ticker": t, "mentions": str(rng.randint(0, 60)), "mentions_24h_ago": str(rng.randint(0, 60))} for t in rng.sample(TICKERS, 20)]}
            return {"count": 0, "pages": 1, "results": []}
        return {"count": len(TICKERS), "pages": 1, "current_page": 1,
                "results": [{"ticker": t, "mentions": str(rng.randint(5, 900)), "mentions_24h_ago": str(rng.randint(5, 900)), "upvotes": "10", "rank": i + 1}
                            for i, t in enumerate(TICKERS)]}
    path = u.path.replace("/v1", "")
    if path == "/markets/calendar":
        y, mo = int(q["year"]), int(q["month"])
        days = []
        d = dt.date(y, mo, 1)
        while d.month == mo:
            days.append({"date": d.isoformat(), "status": "open" if d.weekday() < 5 and d != dt.date(2026, 12, 25) else "closed"})
            d += dt.timedelta(days=1)
        return {"calendar": {"month": mo, "year": y, "days": {"day": days}}}
    if path == "/markets/clock":
        mins = now.hour * 60 + now.minute
        st = "premarket" if 240 <= mins < 570 else "open" if mins < 960 else "postmarket" if mins < 1200 else "closed"
        if now.weekday() >= 5:
            st = "closed"
        return {"clock": {"state": st, "date": now.date().isoformat()}}
    if path == "/markets/quotes":
        out = []
        for s in q["symbols"].split(","):
            if s in PX:
                S, rows, d = spot(s)
                prev = max(k for k in rows if k < d)
                out.append({"symbol": s, "type": "stock", "last": round(S, 2), "prevclose": rows[prev][3],
                            "open": rows[d][0] if d in rows and now.hour * 60 + now.minute >= 570 else None})
            else:  # option symbol like NVDA261231C00180000
                root = s[:-15]
                exp = dt.date(2000 + int(s[-15:-13]), int(s[-13:-11]), int(s[-11:-9]))
                call = s[-9] == "C"
                K = int(s[-8:]) / 1000
                S, _, _ = spot(root)
                T = ((exp - now.date()).days + 0.5) / 365
                price, _ = bs(S, K, T, 0.5, call)
                price = max(price, 0.05)
                out.append({"symbol": s, "type": "option", "bid": round(price * 0.985, 2), "ask": round(price * 1.015, 2)})
        return {"quotes": {"quote": out[0] if len(out) == 1 else out}}
    if path == "/markets/history":
        t = q["symbol"]
        rows = PX.get(t, {})
        days = [{"date": k, "open": v[0], "high": v[1], "low": v[2], "close": v[3], "volume": v[4]} for k, v in sorted(rows.items())
                if q["start"] <= k < now.date().isoformat() or (k == now.date().isoformat() and now.hour >= 16)]
        return {"history": {"day": days}}
    if path == "/markets/options/expirations":
        out, d = [], now.date()
        for i in range(1, 40):
            x = d + dt.timedelta(days=i)
            if x.weekday() == 4:
                out.append((x if x != dt.date(2026, 12, 25) else x - dt.timedelta(days=1)).isoformat())
        return {"expirations": {"date": out}}
    if path == "/markets/options/chains":
        t, exp = q["symbol"], dt.date.fromisoformat(q["expiration"])
        S, _, _ = spot(t)
        step = 1 if S < 50 else 2.5 if S < 200 else 5
        K0 = round(S / step) * step
        opts = []
        for i in range(-8, 9):
            K = K0 + i * step
            for call in (True, False):
                T = ((exp - now.date()).days + 0.5) / 365
                price, delta = bs(S, K, T, 0.5, call)
                price = max(price, 0.05)
                sym = f"{t}{exp:%y%m%d}{'C' if call else 'P'}{int(K * 1000):08d}"
                opts.append({"symbol": sym, "strike": K, "option_type": "call" if call else "put", "bid": round(price * 0.985, 2),
                             "ask": round(price * 1.015, 2), "open_interest": 5000, "volume": 900, "expiration_date": exp.isoformat(),
                             "greeks": {"delta": delta, "gamma": 0.01, "theta": -0.05, "vega": 0.1, "mid_iv": 0.5}})
        return {"options": {"option": opts}}
    if path == "/beta/markets/fundamentals/calendars":
        out = []
        for t in q["symbols"].split(","):
            first = dt.date(2025, 6, 2) + dt.timedelta(days=(TICKERS.index(t) * 5) % 91 if t in TICKERS else 30)
            cal = [{"begin_date_time": (first + dt.timedelta(days=91 * k)).isoformat(), "event_type": 8, "event": f"{t} Quarterly Earnings"}
                   for k in range(8)] + [{"begin_date_time": first.isoformat(), "event_type": 13, "event": f"{t} Earnings Conference Call"}]
            out.append({"request": t, "type": "Symbol", "results": [{"type": "Company", "id": t, "tables": {"corporate_calendars": cal}}]})
        return out
    raise RuntimeError("unmocked " + url)


m.get = fake_get


def run(y, mo, d, h, mi, budget=None):
    now = dt.datetime(y, mo, d, h, mi, tzinfo=ET)
    NOW_HOLDER["now"] = now
    m.NOW = now
    m._hist.clear()
    if budget:
        orig = m.update_mood
        m.update_mood = lambda mood, budget=budget: orig(mood, budget)
    m.main()
    if budget:
        m.update_mood = orig


run(2026, 12, 17, 7, 0, budget=500)     # premarket, full backfill
sig = json.load(open(f"{WORK}/data/signals.json"))
print("premarket:", sig["market"], sig["session"], [(i["t"], i["status"], i["setup"], i["score"]) for i in sig["items"][:5]])
for hh, mm in [(10, 0), (10, 15), (11, 0), (12, 0), (13, 0), (15, 50), (17, 0)]:
    run(2026, 12, 17, hh, mm)
    sig = json.load(open(f"{WORK}/data/signals.json"))
    fw = json.load(open(f"{WORK}/data/forward.json"))
    print(f"{hh}:{mm:02d}", sig["market"], sig["session"], "go:", [i["t"] for i in sig["items"] if i["status"] == "go"],
          "open:", len(fw["open"]), "closed:", len(fw["closed"]))
run(2026, 12, 19, 5, 0)  # Saturday
sig = json.load(open(f"{WORK}/data/signals.json"))
print("saturday:", sig["market"], sig["session"], [(i["t"], i["status"]) for i in sig["items"][:4]])
fw = json.load(open(f"{WORK}/data/forward.json"))
for p in fw["closed"]:
    print("closed", p["t"], p["symbol"], p["n"], p["entry"], "->", p["exit"], p["reason"], p["pnl"])
res = json.load(open(f"{WORK}/data/research.json"))
print("research", res["observations"], res["cut"], json.dumps(res["tests"])[:300])
print("files:", sorted(os.listdir(f"{WORK}/data")), os.listdir(f"{WORK}/data/mood"), os.listdir(f"{WORK}/data/buzz"))
print("sizes:", {f: os.path.getsize(f"{WORK}/data/{f}") for f in os.listdir(f"{WORK}/data") if f.endswith(".json")})
item = next((i for i in sig["items"] if i.get("plan")), None)
print("sample item:", json.dumps(item)[:700])


# ---- earnings, chatter quality and multi-day holds
earn = json.load(open(f"{WORK}/data/earnings.json"))
print("earnings cached for", len(earn["dates"]), "tickers; e.g. NVDA", earn["dates"].get("NVDA", [])[:3])
ru = [(i["t"], i["status"], i["earn"]) for i in sig["items"] if i.get("setup") == "EARNINGS RUN-UP"]
print("run-up setups on Saturday:", ru[:4])
print("thin items skipped:", sum(1 for i in sig["items"] if i.get("thin")), "of", len(sig["items"]))
print("research run-up row:", res["setups"].get("EARNINGS RUN-UP"))
print("research earnings tests:", {k: v["holdout"]["n"] for k, v in res["tests"].items() if "earnings" in k})

# multi-day position: survives the close and the next morning, exits the session before the report
fw = {"open": [{"t": "NVDA", "dir": 1, "setup": "EARNINGS RUN-UP", "symbol": "NVDA270115C00180000", "strike": 180, "type": "call",
                "exp": "2027-01-15", "n": 1, "entry": 0.01, "bid": 0.01, "opened": "2026-12-14T10:00-05:00", "exit_by": "2026-12-16"}],
      "closed": []}
json.dump(fw, open(f"{WORK}/data/forward.json", "w"))
m.CFG.update(m.DEFAULT_CFG, sl=0.999, tp=100000, mode="strict")   # unreachable target/stop: only the date rule can close it
def fw_at(y, mo, d, h, mi):
    now = dt.datetime(y, mo, d, h, mi, tzinfo=ET); NOW_HOLDER["now"] = now; m.NOW = now
    state = "open" if 570 <= h * 60 + mi < 960 else "postmarket"
    out = m.forward(m.CFG, [], {}, state, now.date())
    json.dump(out, open(f"{WORK}/data/forward.json", "w"))
    return out
for when in [(2026, 12, 15, 15, 45), (2026, 12, 15, 17, 0), (2026, 12, 16, 10, 0)]:
    out = fw_at(*when); print("multi-day", when[2], f"{when[3]}:{when[4]:02d}", "open" if out["open"] else "closed: " + out["closed"][-1]["reason"])
out = fw_at(2026, 12, 16, 15, 45)
print("multi-day 16 15:45", "open" if out["open"] else "closed: " + out["closed"][-1]["reason"])
assert out["closed"] and out["closed"][-1]["reason"] == "Before earnings"
# intraday position still closes at the last run before flat_by
fw = {"open": [dict(fw["open"][0], exit_by=None, setup="FOMO", opened="2026-12-16T14:00-05:00")], "closed": []}
fw["open"][0].pop("exit_by")
json.dump(fw, open(f"{WORK}/data/forward.json", "w"))
out = fw_at(2026, 12, 16, 15, 45)
print("intraday 15:45", out["closed"][-1]["reason"] if out["closed"] else "still open")
assert out["closed"] and out["closed"][-1]["reason"] == "End of day"

# ---- weekend and holiday chatter folds into the trading day before it
fake = {"2026-12-11": {"ZZZ": [0.30, 10], "AAA": [0.0, 50]}, "2026-12-12": {"ZZZ": [0.10, 4], "AAA": [0.0, 2]},
        "2026-12-13": {"ZZZ": [0.20, 6], "AAA": [0.0, 2]}, "2026-12-14": {"ZZZ": [0.0, 3], "AAA": [0.0, 40]}}
m._mcache.clear()
ser = m.mood_series(fake, "ZZZ", "2026-12-15")       # Tuesday's view: Fri bucket and Mon bucket
print("buckets for Tuesday:", [(x[0], round(x[2], 1), x[3], round(x[4], 3)) for x in ser])
assert [b for b, *_ in ser] == ["2026-12-11", "2026-12-14"] and ser[0][2] == 20, ser
mon = m.mood_series(fake, "ZZZ", "2026-12-14")       # Monday's view: Fri+Sat+Sun only, no Monday data
assert [b for b, *_ in mon] == ["2026-12-11"] and mon[0][2] == 20
assert sorted(m.recent_tickers(fake, dt.date(2026, 12, 14))) == ["AAA", "ZZZ"]
m.OPEN_DAYS["2026-12-25"] = "closed"                 # Christmas folds into Thursday the 24th
m._mcache.clear()
xmas = {"2026-12-24": {"ZZZ": [0.1, 5]}, "2026-12-25": {"ZZZ": [0.1, 7]}}
assert [(x[0], x[2]) for x in m.mood_series(xmas, "ZZZ", "2026-12-28")] == [("2026-12-24", 12)]
print("weekend and holiday folding OK")
print("research weekday tests:", {k: v["holdout"]["n"] for k, v in res["tests"].items() if "day" in k})
assert "Setups on Mondays" in res["tests"]
mo = res["tests"]["Setups on Mondays"]; rest = res["tests"]["Setups, Tuesday to Friday"]
n_mo = mo["discovery"]["n"] + mo["holdout"]["n"]; n_rest = rest["discovery"]["n"] + rest["holdout"]["n"]
print(f"Monday share of setups: {n_mo / (n_mo + n_rest):.0%} (about 20% expected if Mondays aren't favoured)")
assert n_mo / (n_mo + n_rest) < 0.3
print("ALL CHECKS PASSED")
