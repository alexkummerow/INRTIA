# INRTIA

Quantifying human nature. A personal research tool that ranks short-term options setups from Reddit crowd psychology, writes out the exact order, and paper-tests every signal with real option quotes.

**Paper trading only.** Nothing here places real orders. Signals are experimental until the forward test and the history study both show an edge.

## How it works

- `scripts/inrtia.py` runs every 15 minutes on weekdays in GitHub Actions (free for public repos). Each run:
  - collects Reddit buzz from **ApeWisdom** (mentions across r/wallstreetbets, r/stocks, r/options, r/investing, r/Daytrading…)
  - collects WallStreetBets mood from **Tradestie** (top 50 tickers, sentiment score, comment counts, with history)
  - pulls prices and option chains with Greeks from **Tradier**
  - places each ticker in the FOMO cycle (Dormancy → Emergence → Acceleration → Euphoria → Exhaustion), finds setups, and picks a contract
  - opens and closes paper trades at real bid/ask (the forward test)
  - after the close, re-runs the history study
- Results are written to `data/*.json`. `index.html` (GitHub Pages) reads them.

## Setup (about 10 minutes)

1. Create a new **public** repo (e.g. `inrtia`) and upload everything in this folder, keeping the folders.
2. Get a Tradier API token: open a Tradier brokerage account, then go to dash.tradier.com/settings/api. A sandbox (paper) token also works, but its data is delayed.
3. Repo → **Settings → Secrets and variables → Actions → New repository secret**: name `TRADIER_TOKEN`, value = your token.
   For a sandbox token, also add a **variable** (Variables tab) `TRADIER_ENV` = `sandbox`.
4. Repo → **Settings → Actions → General → Workflow permissions** → choose **Read and write permissions** → Save.
5. Repo → **Actions** tab → enable workflows → **INRTIA data → Run workflow**.
6. Repo → **Settings → Pages** → Deploy from a branch → `main` → `/ (root)`.

Your site: `https://<username>.github.io/<repo>/`

## Changing the rules

Edit `data/config.json` on GitHub (position size, +20% target, −10% stop, trailing, expiry window, delta range, limits). The next run uses it.

## What is and isn't measured

- Measured: buzz level and acceleration, mood and its change, spread across communities, hype age, price momentum, mood/price divergence, implied vs realized volatility, option spread, delta, open interest.
- Not measured yet: purchase intent and narrative repetition. These need post text, and Reddit's API closed to new developers on Oct 31, 2026.
- The history study tests stock direction only, because historical option quotes aren't available from Tradier. Real option P&L, with spreads and time decay, comes from the forward test.
- Exits are checked every 15 minutes, so real fills can be worse than the logged ones.

## Test offline

`python3 tests/mock_run.py` runs the whole engine against a fake market with no network.
