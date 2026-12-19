"""Generic run loop that executes any :class:`~edgewise.strategy.Strategy`.

One call to :meth:`Runner.run_once` is one trading cycle:

1. Take an exclusive per-strategy file lock so overlapping runs (a scheduler
   firing while a manual run is active) cannot both spend the budget.
2. Call ``strategy.prepare``. Any exception aborts the cycle with no orders.
3. In live mode, refresh open orders, read the account balance and compute the
   budget left today. Any exception aborts the cycle with no orders.
4. Cancel this strategy's resting orders that it no longer wants, or all of
   them when live trading has been switched off (kill switch).
5. Fetch markets, let the strategy select and evaluate them, then fund the
   resulting signals in score order under the budget, per-market cap,
   per-run order cap and one-position-per-market rule.
6. Write each order to the ledger before sending it, then record the result.
"""

from __future__ import annotations

import contextlib
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

import httpx

from .book import OrderBook
from .client import KalshiClient
from .config import Settings
from .execution import Executor, LiveExecutor, PaperExecutor
from .fees import maker_fee, taker_fee
from .ledger import OPEN, Ledger
from .models import Market, Signal
from .notify import Notifier
from .risk import BudgetGuard, RiskLimits, budget_day_start_ms
from .settlement import refresh_open_orders
from .strategy import Context, Strategy

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]


class RunLocked(RuntimeError):
    """Raised when another run of the same strategy holds the lock."""


@contextlib.contextmanager
def run_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive, non-blocking lock on ``path`` for the duration.

    Raises:
        RunLocked: If another process holds the lock.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                raise RunLocked(f"another run holds {path}") from e
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        yield
    finally:
        fh.close()


@dataclass
class Action:
    """What the runner did with one signal."""

    signal: Signal
    count: int
    status: str
    cost: float = 0.0


@dataclass
class RunReport:
    """Summary of one cycle."""

    strategy: str
    mode: str
    aborted: str | None = None
    budget_room: float = 0.0
    actions: list[Action] = field(default_factory=list)
    canceled: list[str] = field(default_factory=list)


class Runner:
    """Executes a strategy under the framework's risk controls.

    Args:
        strategy: The strategy to run.
        settings: Runtime settings.
        client: Kalshi client; authenticated for live mode.
        ledger: Ledger to record into.
        executor: Override the executor (tests); chosen from settings otherwise.
        notifier: Alert sink; built from settings when omitted.
        clock: Returns epoch milliseconds; injectable for tests.
        echo: Line printer for progress output.
    """

    def __init__(
        self,
        strategy: Strategy,
        settings: Settings,
        client: KalshiClient,
        ledger: Ledger,
        executor: Executor | None = None,
        notifier: Notifier | None = None,
        clock: Callable[[], int] = lambda: int(time.time() * 1000),
        echo: Callable[[str], None] = lambda s: print(s, flush=True),
    ) -> None:
        self.strategy = strategy
        self.s = settings
        self.client = client
        self.ledger = ledger
        self.live = settings.live
        if executor is not None:
            self.executor = executor
        else:
            self.executor = LiveExecutor(client) if self.live else PaperExecutor()
        self.mode = self.executor.mode
        self.notifier = notifier or Notifier(settings.notify_url)
        self.clock = clock
        self.echo = echo
        self.limits = RiskLimits(
            daily_budget=settings.effective_budget,
            per_market_cap=settings.per_market_cap,
            max_orders_per_run=settings.max_orders_per_run,
        )

    def log(self, level: str, msg: str) -> None:
        """Print and persist one event line."""
        self.echo(f"[{time.strftime('%H:%M:%S')}] {level.upper():5} {self.strategy.name}: {msg}")
        self.ledger.event(level, msg, self.strategy.name)

    def run_once(self) -> RunReport:
        """Run one cycle under the per-strategy lock.

        Returns:
            What happened. ``aborted`` is set when the cycle placed no orders
            because a precondition failed.
        """
        report = RunReport(self.strategy.name, self.mode)
        try:
            with run_lock(self.s.data_dir / f"{self.strategy.name}.lock"):
                self._cycle(report)
        except RunLocked as e:
            report.aborted = str(e)
            self.log("warn", report.aborted)
        return report

    def _abort(self, report: RunReport, why: str) -> RunReport:
        report.aborted = why
        self.log("error", f"aborted, no orders placed: {why}")
        return report

    def _cycle(self, report: RunReport) -> RunReport:
        now = self.clock()
        ctx = Context(now_ms=now, live=self.live, params=self.s.strategy_params)
        try:
            self.strategy.prepare(ctx)
        except Exception as e:  # noqa: BLE001
            return self._abort(report, f"prepare: {type(e).__name__}: {e}")

        if self.client.authenticated:
            refresh_open_orders(self.ledger, self.client, self.strategy.name, self.log)
            report.canceled = self._cancel_unwanted(ctx)

        try:
            committed = self.ledger.committed_since(
                self.strategy.name, self.mode, budget_day_start_ms(now, self.s.budget_tz, self.s.budget_reset_hour)
            )
            balance = self.client.balance() if self.live else None
        except Exception as e:  # noqa: BLE001
            return self._abort(report, f"budget: {type(e).__name__}: {e}")
        guard = BudgetGuard(self.limits, committed, balance)
        report.budget_room = guard.room

        try:
            markets, selected, planned = self._plan(ctx)
        except Exception as e:  # noqa: BLE001
            return self._abort(report, f"markets: {type(e).__name__}: {e}")

        seen: set[str] = set()
        for sig, m, book in planned:
            if not guard.can_send():
                report.actions.append(Action(sig, 0, "order_cap"))
                continue
            if sig.ticker in seen or (self.limits.one_position_per_market and self.ledger.holds(self.strategy.name, self.mode, sig.ticker)):
                report.actions.append(Action(sig, 0, "held"))
                continue
            report.actions.append(self._execute(sig, m, book, guard))
            seen.add(sig.ticker)
        self.log("info", f"mode={self.mode} markets={len(markets)} selected={len(selected)} signals={len(planned)} room=${guard.room:.2f}")
        return report

    def _plan(self, ctx: Context) -> tuple[list[Market], list[Market], list[tuple[Signal, Market, OrderBook]]]:
        """Fetch, select and evaluate markets.

        Market listing errors propagate so the caller can fail closed. Errors
        while evaluating a single market skip only that market.

        Returns:
            All fetched markets, the selected ones, and signals in funding order.
        """
        markets: list[Market] = []
        for series in self.strategy.series():
            markets.extend(self.client.markets(series, "open"))
        selected = self.strategy.select_markets(markets, ctx)
        planned: list[tuple[Signal, Market, OrderBook]] = []
        for m in selected:
            try:
                book = self.client.orderbook(m.ticker)
                for sig in self.strategy.evaluate(m, book, ctx):
                    planned.append((sig, m, book))
            except Exception as e:  # noqa: BLE001
                self.log("warn", f"evaluate {m.ticker}: {type(e).__name__}: {e}")
        planned.sort(key=lambda t: t[0].score, reverse=True)
        return markets, selected, planned

    def scan(self) -> list[tuple[Signal, Market, OrderBook]]:
        """Evaluate the strategy now without touching the budget or placing orders.

        Returns:
            Signals in the order the runner would fund them.
        """
        ctx = Context(now_ms=self.clock(), live=False, params=self.s.strategy_params)
        self.strategy.prepare(ctx)
        return self._plan(ctx)[2]

    def _execute(self, sig: Signal, m: Market, book: OrderBook, guard: BudgetGuard) -> Action:
        maker = sig.kind == "rest"
        available = None if maker else book.fillable(sig.side, sig.limit_price)[0]
        n = guard.size(
            sig.limit_price,
            available=available,
            market_committed=self.ledger.committed_on_ticker(self.strategy.name, self.mode, sig.ticker),
            signal_cap=sig.max_dollars,
            maker=maker,
        )
        if n <= 0:
            return Action(sig, 0, "no_size" if available != 0 else "no_liquidity")
        worst = n * sig.limit_price + (maker_fee if maker else taker_fee)(n, sig.limit_price)
        coid = str(uuid.uuid4())
        row = self.ledger.record_intent(
            strategy=self.strategy.name, ticker=sig.ticker, side=sig.side, kind=sig.kind, mode=self.mode,
            limit_price=sig.limit_price, count=n, reason=sig.reason, client_order_id=coid,
        )
        try:
            result, status = self.executor.execute(sig, n, book, m, coid)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            status = "error" if code >= 500 or code == 429 else "rejected"
            self.ledger.set_status(row, status)
            guard.spend(worst if status == "error" else 0.0)
            self.log("error", f"order {sig.ticker} {sig.side} x{n}: HTTP {code}: {e.response.text[:200]}")
            self._alert_failure(sig, f"HTTP {code}")
            return Action(sig, n, status, worst if status == "error" else 0.0)
        except Exception as e:  # noqa: BLE001
            self.ledger.set_status(row, "error")
            guard.spend(worst)
            self.log("error", f"order {sig.ticker} {sig.side} x{n}: {type(e).__name__}: {e}")
            self._alert_failure(sig, type(e).__name__)
            return Action(sig, n, "error", worst)
        self.ledger.record_result(row, result, status)
        if status in OPEN:
            cost = worst
        else:
            cost = result.filled * (result.avg_price or sig.limit_price) + result.fee
        guard.spend(cost)
        self.log("info", f"{self.mode} {sig.kind} {sig.ticker} {sig.side.upper()} x{n} @<={sig.limit_price:.4f} -> {status} filled={result.filled:g}")
        if self.mode == "live" and result.filled > 0:
            self.notifier.send(
                f"{self.strategy.name}: bought {sig.side.upper()}",
                f"{sig.ticker} {result.filled:g}/{n} @ {result.avg_price}, fee ${result.fee:.2f}",
            )
        return Action(sig, n, status, round(cost, 4))

    def _alert_failure(self, sig: Signal, why: str) -> None:
        if self.mode == "live":
            self.notifier.send(f"{self.strategy.name}: order failed", f"{sig.ticker} {sig.side}: {why}", tags="warning")

    def _cancel_unwanted(self, ctx: Context) -> list[str]:
        """Cancel this strategy's live resting orders that should no longer rest.

        Only order ids recorded in this ledger under this strategy are
        touched, never other resting orders on the account. When live trading
        is off, every one of them is cancelled.
        """
        canceled: list[str] = []
        for row in self.ledger.open_live_orders(self.strategy.name):
            if row.status not in OPEN or not row.order_id:
                continue
            if self.live and self.strategy.wants(row.ticker, row.side, ctx):
                continue
            why = "disarmed" if not self.live else "unwanted"
            try:
                self.client.cancel(row.order_id, row.ticker)
                self.ledger.set_status(row.id, "canceled" if row.filled <= 0 else "filled")
                canceled.append(row.order_id)
                self.log("info", f"canceled {row.ticker} {row.order_id} ({why})")
            except httpx.HTTPError as e:
                self.log("warn", f"cancel {row.order_id}: {type(e).__name__}: {e}")
        return canceled
