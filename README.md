# INRTIA

**Quantifying human nature.** A personal research tool that reads what the crowd is saying about stocks, places each stock in the FOMO cycle, and turns early crowd emotion into short-dated options trades. Every signal is paper-traded with real option prices.

**Paper trading only.** Nothing here places real orders. Signals are experimental until the forward test and the history study both show an edge.

## The idea

Crowd chatter moves before price does. Buy short-dated calls or puts while the crowd's emotion is building but not yet priced in, then sell into the enthusiasm of the people who arrive late.

Every hype runs through five stages:

| Stage | What the crowd is doing | What INRTIA does |
| --- | --- | --- |
| Dormancy | Quiet | Waits |
| Emergence | Chatter starts climbing | Gets ready, shows it as a whisper or as early |
| Acceleration | Buzz speeds up before price | Buys, if the move isn't priced in yet |
| Euphoria | Everyone is talking | Sells into it |
| Exhaustion | The buzz fades | Never rides the crowd here; only bets against it |

The same cycle runs on the fear side. So far, fear setups have tested stronger than FOMO.

## How it runs

```
cron-job.org (8:05 AM and 1:35 PM New York time, weekdays)
        │  presses "Run workflow"
        ▼
1-minute watcher (GitHub Actions, scripts/watch.py)
  ├─ every 15 min: runs the full engine (scripts/inrtia.py) and saves signals
  ├─ every minute: checks prices, opens and closes paper trades
  └─ after the close: one last engine run, phone recap, history study
        ▼
data/*.json  ──►  index.html (GitHub Pages)  +  phone alerts (ntfy)
```

GitHub's own scheduler skips runs, so cron-job.org starts the watcher. GitHub stops any job after 6 hours, so the second press at 1:35 PM queues a fresh watcher that takes over through the close. The GitHub schedules that remain are evening and weekend backups only.

Bluesky (every 15 minutes) and YouTube (every 2 hours) run on their own GitHub schedules.

## Data sources

| Source | What it gives | Secret |
| --- | --- | --- |
| Tradestie | WallStreetBets top 50 daily: mood and comment counts, with history | None |
| ApeWisdom | Mentions across trading subreddits, and how many communities mention a stock | None |
| Bluesky (Jetstream) | Live posts with cashtags | None |
| YouTube Data API | Comments on trading videos from the last 48 hours | `YOUTUBE_API_KEY` |
| Claude API | AI crowd reading: mood, calls vs puts, fear vs excitement, a one-line story | `ANTHROPIC_API_KEY` |
| Tradier | Prices, option chains with Greeks, earnings dates, market calendar | `TRADIER_TOKEN` (variable `TRADIER_ENV` = `sandbox` for a paper token) |
| ntfy.sh | Phone alerts | `NTFY_TOPIC` |

The repo is public, so the readers save only counts and scores, never post text or usernames.

## How a trade is chosen

Every 15 minutes, each stock goes through five checks:

1. **Enough chatter:** at least 10 WallStreetBets comments ("6 is a whisper, 10 is a conversation").
2. **Buzz vs. normal:** how much more it's discussed than usual, and whether that's speeding up.
3. **Stage and setup:** where it sits in the cycle, and whether it matches one of nine patterns.
4. **Not priced in:** for setups that ride the crowd, the stock's move must be under 1.5 normal weeks' move, counting today's live price, and its options can't be expensive.
5. **A good contract:** 7–14 days to expiry, delta 0.45–0.65, open interest of 500 or more, spread under 6%.

The result is a score and a label: Buy, Prepare, Wait or Skip.

### Setups

| Setup | Buys | What the crowd is doing |
| --- | --- | --- |
| Earnings run-up | Calls or puts | Buzz builds ahead of a report. Held overnight, sold the session before. |
| FOMO | Calls | Buzz speeding up, crowd turning bullish, price hasn't moved |
| Fear cascade | Puts | Fear spreading before price catches up |
| Ignition | Calls | Buzz surging while price sits still |
| Continuation | With the trend | Crowd and price moving together, while the move is still young |
| Recovery | Calls | Fear fading as price turns up |
| Exhaustion | Puts | Excitement peaking while momentum slows |
| Denial | Puts | Crowd stays bullish while price falls |
| Capitulation | Calls | Panic selling may be ending |

The first five ride the crowd and are blocked once the move is priced in or the stage is Exhaustion. The last four bet against a crowd that has gone too far.

### Exits

| Rule | Action |
| --- | --- |
| +20% | Doesn't sell: starts watching for the top |
| Then | Sells on the first 8% drop from the contract's high |
| Stock stop | Sells if the stock moves 0.75× its normal daily move against the signal (about 2–3% for a volatile stock): the crowd's call was wrong |
| −35% | Backstop on the option itself, for anything the stock stop misses |
| 4 hours | Time limit, never applied to a trade already past +20% |
| 3:50 PM New York time | Same-day trades closed |
| Earnings run-ups | Sold in the session before the report |

On early-close days (like Christmas Eve, 1:00 PM), the closing time comes from Tradier's market calendar and every same-day deadline moves up by the same amount: no new trades after 12:00 and everything sold by 12:50.

Each paper trade buys 1 contract at the live ask, after a 65¢ commission each way.

Why a stock stop instead of a −10% option stop: a trade starts down by the bid-ask spread, so −10% on the option sat inside normal noise and stopped out about 3 in 4 trades within 20 minutes in simulation, even when the signal was right. A grid of 1,280 exit settings across 18 market scenarios put the sweet spot at a 0.75× stock stop, a 35% backstop and an 8% trail. Results are judged on % return, with dollars alongside.

### Rule changes before round 1 (Dec 26)

- **Priced in follows the crowd's direction.** A big 5-day move the crowd's way (1.5+ normal weekly moves) means we're late; a move of 1+ normal week *against* the crowd means the price disagrees, so FOMO and Fear Cascade don't ride it. Before, only the size of the move counted, so a stock rising 6% while the crowd panicked could still get a put.
- **Index funds aren't traded** (QQQ, SPY, IWM, sector and leveraged ETFs): the crowd is too small a part of what moves them. They're still logged in the crowd lifecycle, so the data can prove this wrong.

Round 1 starts Monday, Dec 28, 2026 under these rules.

### Crowd lifecycle (measured, never traded)

After each close, every stock with a clear crowd mood (mood at least ±0.15, 3+ Reddit comments) is logged with its stage, mood, chatter and setup, traded or not. Later runs score it against the market (SPY) 1, 2, 5, 10 and 20 trading days on: did it beat SPY in the direction the crowd leaned? Market-adjusted, so a day when everything rallies doesn't make the bulls look right. The Results page shows hit rates by crowd stage, chatter level, mood strength, bullish vs bearish, single stock vs fund, and setup vs mood only. Above 50% means the crowd led the price; below means it reversed. Saved in `data/lifecycle.json`. Set `INRTIA_LIFECYCLE=0` to switch it off. Read a group only once it has 30+ checks.

### Shadow exits (measured, never traded)

Every paper trade is also tracked two other ways, to test whether exits should follow the crowd instead of the price:

- **Crowd exit, same day:** hold through price dips while the crowd still backs the trade; sell by 3:50 PM.
- **Crowd exit, multi-day:** the same, but it may hold overnight, up to 3 sessions, or until 2 days before expiration.

"The crowd turned" means the stock reaches Euphoria or Exhaustion, the setup disappears, flips direction or turns mixed, the score drops below the minimum, or the stock drops out of the scored list. Both versions keep the −35% backstop. They're checked on each engine run (every 15 minutes), so their prices are estimates. They're saved in `data/shadow.json` and compared on the Results page; they never open, close or change a real paper trade. Set `INRTIA_SHADOW=0` to switch them off. The winner is picked at the end-of-round review, not mid-round.

## The page

- **Today:** the top setups, the stage, the checks, and the exact order with an exit plan and a Copy order button.
- **Crowd watch:** everything the crowd is discussing that isn't a trade, color-coded by timing: green early, amber building, red too late or priced in, gray quiet, reversal or no Reddit data. It includes whispers (3–9 comments and rising), conversations with no setup, and names talked about only on Bluesky and YouTube. Display only: it never trades.
- **Results:** every paper trade, the average % per trade, win rate with its uncertainty range, dollars for 1 contract, a running total and a weekday breakdown.
- **Research and Setup** (admin only, open the page with `#admin`): the history study, the health of each data source, and the rules in use.

Times show in the viewer's own time zone, with New York time in small print.

## Phone alerts

The morning briefing (with whispers), Bought, Closed (with % and $), "whisper became a conversation" when a whisper reaches 10 comments, the daily recap, and job failure alerts.

## Files

| Path | What it is |
| --- | --- |
| `index.html` | The whole page |
| `scripts/inrtia.py` | The engine: data, scoring, setups, contracts, paper trades, whispers, research |
| `scripts/watch.py` | The 1-minute watcher, which also runs the engine every 15 minutes |
| `scripts/notify.py` | Phone alerts through ntfy |
| `scripts/crowd_reader.py` | AI crowd reading with the Claude API, with a daily token budget |
| `scripts/bluesky_reader.py`, `scripts/youtube_reader.py` | Chatter readers |
| `data/config.json` | The rules. Edit on GitHub; the next run uses them |
| `data/*.json` | Signals, paper trades, shadow exits, crowd lifecycle, research, whispers, mood history |
| `.github/workflows/` | `inrtia-watch.yml`, `inrtia.yml` (backups), `bluesky.yml`, `youtube.yml` |
| `tests/` | Offline tests with a fake market |

## Setup

1. Public repo with these files. **Settings → Actions → General → Workflow permissions:** Read and write.
2. **Settings → Secrets and variables → Actions:** add the secrets in the data sources table.
3. **Settings → Pages:** deploy from `main`, `/ (root)`.
4. cron-job.org: two jobs that POST to `https://api.github.com/repos/<owner>/<repo>/actions/workflows/inrtia-watch.yml/dispatches` with body `{"ref":"main"}`, the headers `Accept: application/vnd.github+json`, `Authorization: Bearer <fine-grained token with Actions read and write on this repo only>`, `X-GitHub-Api-Version: 2022-11-28` and `Content-Type: application/json`. Schedules `5 8 * * 1-5` and `35 13 * * 1-5`, time zone America/New_York.
5. Run **INRTIA data** once from the Actions tab.

Renewal dates for the tokens and keys are kept in the separate maintenance doc.

## What is and isn't measured

- Measured: buzz level and acceleration, mood and its change, spread across communities, how long the hype has run, price move including today's, mood vs. price divergence, implied vs. realized volatility, option spread, delta, open interest, earnings dates.
- Bluesky, YouTube and the AI reading show on the page but don't feed the score yet, until they have 1–2 weeks of baseline.
- The history study tests stock direction only, because historical option quotes aren't available. Real option results, with spreads and time decay, come from the forward test.
- Paper fills assume the live ask at that minute. Real fills can be worse.

## Test offline

```
python3 tests/mock_run.py        # the whole engine against a fake market
python3 tests/whisper_mock.py    # whispers, graduation alerts, briefing line
python3 tests/watch_mock.py      # the 1-minute watcher (set INRTIA_ENGINE=0)
python3 tests/engine_mock.py     # the watcher's engine runs and pushes
python3 tests/exit_mock.py       # stock stop, backstop, trailing exit
python3 tests/accuracy_mock.py   # signal accuracy scoring
python3 tests/shadow_mock.py     # shadow crowd exits
python3 tests/early_close_mock.py  # early-close days (Christmas Eve): deadlines move up
python3 tests/lifecycle_mock.py    # crowd lifecycle, scored against SPY
python3 tests/rules_mock.py        # directional priced-in, no index funds
```
