"""Command-line entry point: ``edgewise <command>``.

Commands:
    check      Show configuration, credential status and API connectivity.
    scan       Print the signals the strategy would act on now; places nothing.
    run        Run one trading cycle, then reconcile settled markets.
    reconcile  Settle ledger rows whose markets have resolved.
    report     Print the ledger summary.
    cancel     Cancel every live resting order this strategy has recorded.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys

import httpx

from .client import KalshiClient
from .config import Settings
from .ledger import Ledger
from .report import report
from .runner import Runner
from .settlement import reconcile
from .strategy import load_strategy


def _client(s: Settings) -> KalshiClient:
    return KalshiClient(s.creds if s.creds.present else None, base_url=s.rest_base)


def cmd_check(s: Settings) -> int:
    """Print configuration and probe the API. Returns a process exit code."""
    print(f"mode requested: {s.mode}  effective: {'LIVE' if s.live else 'paper'}")
    print(f"daily budget: ${s.daily_budget:.2f}  paper budget: ${s.paper_budget:.2f}  per-market cap: ${s.per_market_cap:.2f}")
    print(f"budget day: resets {s.budget_reset_hour:02d}:00 {s.budget_tz}")
    print(f"strategy: {s.strategy}")
    print(f"ledger: {s.db_path}")
    print(f"credentials: {'present' if s.creds.present else 'missing (KALSHI_KEY_ID / KALSHI_PRIVATE_KEY_PATH)'}")
    ok = 0
    with _client(s) as c:
        if c.authenticated:
            try:
                print(f"authenticated: balance ${c.balance():.2f}")
            except httpx.HTTPError as e:
                print(f"authenticated: FAILED {type(e).__name__}: {e}")
                ok = 1
        try:
            strat = load_strategy(s.strategy, s.strategy_params)
            for series in strat.series():
                print(f"public: {series} open markets: {len(c.markets(series))}")
        except Exception as e:  # noqa: BLE001
            print(f"public: FAILED {type(e).__name__}: {e}")
            ok = 1
    return ok


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch.

    Args:
        argv: Arguments without the program name; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code.
    """
    ap = argparse.ArgumentParser(prog="edgewise", description="Automated Kalshi trading framework.")
    ap.add_argument("--strategy", help="override EDGEWISE_STRATEGY (package.module:ClassName)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "scan", "run", "reconcile", "cancel"):
        sub.add_parser(name)
    rep = sub.add_parser("report")
    rep.add_argument("--all", action="store_true", help="include every strategy in the ledger")
    args = ap.parse_args(argv)

    s = Settings.from_env()
    if args.strategy:
        s = dataclasses.replace(s, strategy=args.strategy)

    if args.cmd == "check":
        return cmd_check(s)

    strategy = load_strategy(s.strategy, s.strategy_params)
    if args.cmd == "report":
        print(report(s.db_path, None if args.all else strategy.name))
        return 0

    with _client(s) as client, Ledger(s.db_path) as ledger:
        runner = Runner(strategy, s, client, ledger)
        if args.cmd == "scan":
            for sig, m, book in runner.scan():
                q = book.quote()
                print(f"  {sig.kind:<4} {sig.ticker:<28} {sig.side.upper():<3} limit {sig.limit_price:.4f}"
                      f"  yes {q.yes_bid}/{q.yes_ask}  {sig.reason}")
            return 0
        if args.cmd == "run":
            rep_ = runner.run_once()
            for a in rep_.actions:
                print(f"  {a.status:<14} {a.signal.ticker:<28} {a.signal.side.upper():<3} x{a.count} cost ${a.cost:.2f}")
            for st in reconcile(ledger, client, strategy.name, runner.log):
                print(f"  settled {st.ticker} {st.result} pnl={st.pnl:+.2f}")
            print(report(s.db_path, strategy.name))
            return 1 if rep_.aborted else 0
        if args.cmd == "reconcile":
            for st in reconcile(ledger, client, strategy.name, runner.log):
                print(f"  settled {st.ticker} {st.result} pnl={st.pnl:+.2f}")
            return 0
        if args.cmd == "cancel":
            if not client.authenticated:
                print("cancel needs credentials")
                return 1
            n = 0
            for row in ledger.open_live_orders(strategy.name):
                if row.order_id and row.status in ("resting", "partial"):
                    client.cancel(row.order_id, row.ticker)
                    ledger.set_status(row.id, "canceled" if row.filled <= 0 else "filled")
                    n += 1
            print(f"canceled {n} resting orders")
            return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
