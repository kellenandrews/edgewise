# Edgewise

[![tests](https://github.com/kellenandrews/edgewise/actions/workflows/tests.yml/badge.svg)](https://github.com/kellenandrews/edgewise/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![license](https://img.shields.io/badge/license-MIT-green)

Edgewise is an automated trading system for [Kalshi](https://kalshi.com), the CFTC-regulated exchange for event contracts. You write a strategy that says what to buy. Edgewise handles everything else: signed API calls, sizing, risk limits, order placement, record keeping and settlement. It runs as unattended bots on a schedule.

I use it to run four strategies with real money. Each one came out of my own research into where Kalshi markets are mispriced, and each was tested out of sample before it went live. The strategies and the research are private, however this repository is the engine they run on, plus one toy strategy so you can see the whole loop work.

## What it does

- **Plug-in strategies.** A strategy is one small class with three methods. It never sees the budget, the ledger or the order executor, so a bug in a strategy can't get around the risk limits.
- **Paper and live trading on the same code.** Paper mode fills against the real, current order book, level by level, so paper results reflect real liquidity.
- **Risk controls built in.** Daily budget with fees counted, a cap at the account balance, per-market and per-signal limits, one position per market, and a kill switch.
- **Crash-safe accounting.** Every order is written to the ledger before it is sent. A timeout or crash counts at worst-case cost, so a restart can't spend the same money twice.
- **Fails closed.** If the strategy's inputs, the account balance or the market list can't be loaded, the run places no orders.
- **Settlement and reporting.** Edgewise records realised profit and loss when markets resolve and prints a summary per strategy and mode.

## How a run works

```mermaid
flowchart TD
    A[Scheduler starts edgewise run] --> B{Lock free?}
    B -- no --> X[Exit, another run is active]
    B -- yes --> C[strategy.prepare]
    C -- error --> Z[Stop, no orders]
    C --> D[Refresh open orders, cancel ones no longer wanted]
    D --> E[Load today's spend and account balance]
    E -- error --> Z
    E --> F[Fetch markets, strategy picks candidates]
    F --> G[Order book per market, strategy returns signals]
    G --> H[Rank signals, size each within budget and caps]
    H --> I[Write pending row to ledger]
    I --> J[Send order: paper or live]
    J --> K[Record fill]
    K --> L[Settle resolved markets, report]
```

Each run is short and stateless. All state lives in one SQLite ledger, so the same command works from cron, a systemd timer or a CI scheduler.

## Writing a strategy

```python
from edgewise.strategy import Strategy, Context
from edgewise.models import Market, Signal
from edgewise.book import OrderBook


class CheapYes(Strategy):
    name = "cheap-yes"

    def series(self) -> list[str]:
        return ["SOME-SERIES"]

    def select_markets(self, markets, ctx: Context) -> list[Market]:
        return [m for m in markets if m.yes_bid is not None]

    def evaluate(self, market: Market, book: OrderBook, ctx: Context) -> list[Signal]:
        ask, size = book.quote().ask("yes")
        if ask is not None and size > 0 and ask <= 0.25:
            return [Signal(market.ticker, "yes", ask, kind="take", max_dollars=2.0)]
        return []
```

A `Signal` names a market, a side, the worst price you'll accept and an order type:
- `take` sends an immediate-or-cancel order.
- `rest` places a post-only bid that expires when the market closes.

`max_dollars` caps that one signal, and `score` decides which signals get funded first when the budget is tight. Override `prepare` to load outside data once per run, and `wants` to have the runner cancel resting orders the strategy no longer backs.

Strategies load by import path, so they can live in a separate private package:

```bash
EDGEWISE_STRATEGY=my_private_pkg.strategies:MyStrategy
EDGEWISE_STRATEGY_PARAMS='{"some_option": 3}'
```

## Risk controls

| Control | Behaviour |
|---|---|
| Paper by default | Live trading needs `EDGEWISE_MODE=live`, a positive daily budget **and** full credentials. Missing any one gives a paper run. |
| Daily budget | Resets at a set local hour (time-zone and daylight-saving aware). Fills count at cost plus fees; resting orders count at full size. |
| Balance cap | The live budget never exceeds the cash in the account. |
| Position limits | Per-market cap, per-signal cap, max orders per run, one position per market. |
| Write-ahead ledger | Orders are recorded as `pending` before sending. Timeouts and 5xx errors stay counted at worst case; a 4xx rejection frees the budget. |
| Fail closed | No inputs, no balance or no market list means no orders. An error on one market skips only that market. |
| Kill switch | Turning live off cancels this strategy's resting orders on the next run, matched by its own ledger, never touching other orders on the account. |
| No overlapping runs | A per-strategy file lock makes a second run exit without trading. |
| No blind retries | Reads retry with backoff on 429/5xx. Order placement never retries automatically. |

## Quick start

Requires Python 3.11+.

```bash
git clone https://github.com/kellenandrews/edgewise.git
cd edgewise
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Paper trading needs no credentials, because Kalshi's market data is public. Set `EDGEWISE_STRATEGY_PARAMS` to a series you want the toy strategy to watch, then:

```bash
edgewise check       # config, credentials, connectivity
edgewise scan        # what the strategy would trade right now; places nothing
edgewise run         # one full cycle, then settle and report
edgewise report      # profit and loss summary (--all for every strategy)
edgewise cancel      # cancel this strategy's resting live orders
```

For live trading, create an API key in your Kalshi account settings, put the private key file in the project folder (it's git-ignored), and fill in `KALSHI_KEY_ID` and `KALSHI_PRIVATE_KEY_PATH`. Point `KALSHI_REST_BASE` at Kalshi's demo environment to test with fake money first.

## Paper vs live

| | Paper | Live |
|---|---|---|
| Turned on by | Default | `EDGEWISE_MODE=live`, budget > 0, credentials |
| `take` orders | Filled against the current book up to the limit price | Immediate-or-cancel order at the limit price |
| `rest` orders | Recorded, never filled | Post-only order that expires at market close |
| Budget | `EDGEWISE_DAILY_BUDGET`, or `EDGEWISE_PAPER_BUDGET` if unset | `EDGEWISE_DAILY_BUDGET`, capped by account balance |

Paper and live rows share one ledger but are budgeted and reported separately.

## Project layout

```
edgewise/
  auth.py         RSA-PSS request signing for the Kalshi API
  client.py       REST client: markets, order books, balance, orders, cancels
  book.py         Order book model, quotes, ask ladders, sweep simulation
  fees.py         Kalshi fee formula and fee-aware sizing
  risk.py         Budget-day windows and sizing caps
  strategy.py     Strategy base class, run context, plug-in loader
  runner.py       One trading cycle, start to finish
  execution.py    Paper and live executors
  ledger.py       SQLite record of every order, fill and settlement
  settlement.py   Books realised profit and loss when markets resolve
  report.py       Per-strategy performance summary
  notify.py       Optional webhook alerts
  cli.py          Command-line entry point
  strategies/
    example.py    ThresholdToy, the demonstration strategy
tests/            Offline suite against a fake Kalshi API
```

## Tests

```bash
python -m pytest
```

The suite runs fully offline. A fake Kalshi API, built on `httpx.MockTransport`, drives the real client, runner, executors and settlement code. It covers request signing, pagination and retries, fee rounding, sizing, budget windows across daylight-saving changes, write-ahead accounting, kill-switch scope, lock contention and reconciliation. CI runs it on Python 3.11, 3.12 and 3.13 for every push.

## Disclaimer

The included strategy is a demonstration, not trading advice, and is not meant for real money. Trading event contracts can lose money. Use the demo environment first.

## License

MIT. See [LICENSE](LICENSE).
