"""SQLite ledger of every order intent, fill and settlement.

Each order is written *before* it is sent, with status ``pending``. If the
process dies or the request times out, the row stays ``pending`` and is
counted against the budget at its worst-case cost, so a restart cannot spend
the same budget twice.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .fees import maker_fee, taker_fee
from .models import OrderResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  strategy TEXT NOT NULL,
  ticker TEXT NOT NULL,
  side TEXT NOT NULL,
  kind TEXT NOT NULL,
  mode TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  limit_price REAL NOT NULL,
  count INTEGER NOT NULL,
  client_order_id TEXT,
  order_id TEXT,
  status TEXT NOT NULL,
  filled REAL NOT NULL DEFAULT 0,
  avg_price REAL,
  fee REAL NOT NULL DEFAULT 0,
  reason TEXT,
  result TEXT,
  pnl REAL,
  reconciled_ms INTEGER
);
CREATE INDEX IF NOT EXISTS orders_strategy_ticker ON orders(strategy, ticker);
CREATE INDEX IF NOT EXISTS orders_open ON orders(reconciled_ms);
CREATE TABLE IF NOT EXISTS events (
  ts_ms INTEGER NOT NULL,
  strategy TEXT,
  level TEXT NOT NULL,
  msg TEXT NOT NULL
);
"""

UNCERTAIN = ("pending", "error")
OPEN = ("resting", "partial", "paper_rest")


def now_ms() -> int:
    """Current time in epoch milliseconds."""
    return int(time.time() * 1000)


@dataclass(frozen=True)
class OrderRow:
    """One ledger row, as read back for reconciliation."""

    id: int
    strategy: str
    ticker: str
    side: str
    kind: str
    mode: str
    limit_price: float
    count: int
    order_id: str | None
    status: str
    filled: float
    avg_price: float | None
    fee: float


class Ledger:
    """Persistent record of orders and events.

    Args:
        path: SQLite file; parent directories are created.
    """

    def __init__(self, path: Path | str) -> None:
        p = Path(path)
        if str(p) != ":memory:":
            p.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(p), timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        """Close the database connection."""
        self.conn.close()

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def event(self, level: str, msg: str, strategy: str | None = None) -> None:
        """Append an event row."""
        self.conn.execute("INSERT INTO events VALUES (?,?,?,?)", (now_ms(), strategy, level, msg[:1000]))
        self.conn.commit()

    def record_intent(
        self,
        *,
        strategy: str,
        ticker: str,
        side: str,
        kind: str,
        mode: str,
        limit_price: float,
        count: int,
        reason: str = "",
        client_order_id: str | None = None,
        status: str = "pending",
        ts_ms: int | None = None,
    ) -> int:
        """Insert an order row before it is sent.

        Returns:
            The new row id.
        """
        cur = self.conn.execute(
            "INSERT INTO orders(strategy,ticker,side,kind,mode,ts_ms,limit_price,count,client_order_id,status,reason)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (strategy, ticker, side, kind, mode, ts_ms or now_ms(), limit_price, count, client_order_id, status, reason),
        )
        self.conn.commit()
        return int(cur.lastrowid or 0)

    def record_result(self, row_id: int, result: OrderResult, status: str) -> None:
        """Store what the exchange (or the paper simulator) reported for an order."""
        self.conn.execute(
            "UPDATE orders SET order_id=COALESCE(?, order_id), status=?, filled=?, avg_price=?, fee=? WHERE id=?",
            (result.order_id, status, result.filled, result.avg_price, result.fee, row_id),
        )
        self.conn.commit()

    def set_status(self, row_id: int, status: str) -> None:
        """Overwrite the status of one row."""
        self.conn.execute("UPDATE orders SET status=? WHERE id=?", (status, row_id))
        self.conn.commit()

    def committed_since(self, strategy: str, mode: str, since_ms: int) -> float:
        """Dollars committed by a strategy since ``since_ms``, fees included.

        Filled orders count at their actual cost. Resting orders count at full
        size and limit price. Orders whose outcome is unknown (``pending`` or
        ``error``) count at their worst case, so an ambiguous failure can never
        free up budget.

        Args:
            strategy: Strategy name.
            mode: ``paper`` or ``live``.
            since_ms: Start of the budget window.

        Returns:
            Dollars committed.
        """
        total = 0.0
        for kind, status, count, limit, filled, avg, fee in self.conn.execute(
            "SELECT kind, status, count, limit_price, filled, avg_price, fee FROM orders WHERE strategy=? AND mode=? AND ts_ms>=?",
            (strategy, mode, since_ms),
        ):
            if status in UNCERTAIN or status in OPEN:
                f = maker_fee if kind == "rest" else taker_fee
                total += count * limit + f(count, limit)
            else:
                total += (filled or 0.0) * (avg if avg is not None else limit) + (fee or 0.0)
        return round(total, 4)

    def committed_on_ticker(self, strategy: str, mode: str, ticker: str) -> float:
        """Dollars a strategy has committed to one market across all time."""
        total = 0.0
        for kind, status, count, limit, filled, avg, fee in self.conn.execute(
            "SELECT kind, status, count, limit_price, filled, avg_price, fee FROM orders WHERE strategy=? AND mode=? AND ticker=? AND reconciled_ms IS NULL",
            (strategy, mode, ticker),
        ):
            if status in UNCERTAIN or status in OPEN:
                total += count * limit
            else:
                total += (filled or 0.0) * (avg if avg is not None else limit)
        return total

    def holds(self, strategy: str, mode: str, ticker: str) -> bool:
        """True if the strategy has, or may have, a position or live order on ``ticker``.

        Rows with no fill and a final no-position status do not count, so a
        rejected or unfilled attempt may be retried on a later run.
        """
        row = self.conn.execute(
            "SELECT 1 FROM orders WHERE strategy=? AND mode=? AND ticker=? AND reconciled_ms IS NULL"
            f" AND (filled>0 OR status IN ({','.join('?' * len(UNCERTAIN + OPEN))})) LIMIT 1",
            (strategy, mode, ticker, *UNCERTAIN, *OPEN),
        ).fetchone()
        return row is not None

    def open_live_orders(self, strategy: str) -> list[OrderRow]:
        """Live orders that may still be resting or whose outcome is unknown."""
        return list(self._rows(
            f"mode='live' AND strategy=? AND order_id IS NOT NULL AND status IN ({','.join('?' * len(OPEN + UNCERTAIN))})"
            " AND reconciled_ms IS NULL",
            (strategy, *OPEN, *UNCERTAIN),
        ))

    def unreconciled(self, strategy: str | None = None) -> list[OrderRow]:
        """Rows not yet settled, optionally for one strategy."""
        if strategy is None:
            return list(self._rows("reconciled_ms IS NULL", ()))
        return list(self._rows("reconciled_ms IS NULL AND strategy=?", (strategy,)))

    def _rows(self, where: str, args: tuple) -> Iterator[OrderRow]:
        for r in self.conn.execute(
            "SELECT id,strategy,ticker,side,kind,mode,limit_price,count,order_id,status,filled,avg_price,fee"
            f" FROM orders WHERE {where} ORDER BY id",
            args,
        ).fetchall():
            yield OrderRow(*r)

    def settle(self, row_id: int, result: str, pnl: float) -> None:
        """Mark a row as settled with its realised profit and loss."""
        self.conn.execute(
            "UPDATE orders SET result=?, pnl=?, reconciled_ms=? WHERE id=?",
            (result, round(pnl, 4), now_ms(), row_id),
        )
        self.conn.commit()
