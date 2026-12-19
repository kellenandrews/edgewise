"""Plain-text performance summary built from the ledger."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def report(db_path: Path, strategy: str | None = None, recent: int = 15) -> str:
    """Summarise settled and open orders.

    Args:
        db_path: Ledger database.
        strategy: Restrict to one strategy; None includes all.
        recent: How many recent orders to list.

    Returns:
        A multi-line report.
    """
    if not db_path.exists():
        return f"no ledger at {db_path}"
    where = "WHERE strategy=?" if strategy else ""
    args: tuple = (strategy,) if strategy else ()
    lines: list[str] = []
    with closing(sqlite3.connect(str(db_path))) as c:
        groups = c.execute(
            f"SELECT strategy, mode, COUNT(*),"
            f" SUM(CASE WHEN reconciled_ms IS NOT NULL AND filled>0 THEN 1 ELSE 0 END),"
            f" SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),"
            f" ROUND(COALESCE(SUM(pnl),0),2),"
            f" ROUND(COALESCE(SUM(CASE WHEN reconciled_ms IS NOT NULL THEN fee END),0),2),"
            f" ROUND(COALESCE(SUM(CASE WHEN reconciled_ms IS NOT NULL THEN filled*avg_price END),0),2),"
            f" SUM(CASE WHEN reconciled_ms IS NULL AND (filled>0 OR status IN ('resting','partial','pending','error')) THEN 1 ELSE 0 END)"
            f" FROM orders {where} GROUP BY strategy, mode ORDER BY strategy, mode",
            args,
        ).fetchall()
        if not groups:
            return "ledger is empty"
        for strat, mode, n, settled, wins, pnl, fees, premium, open_n in groups:
            roi = f"{100.0 * pnl / premium:.1f}%" if premium else "n/a"
            lines.append(
                f"{strat} [{mode}] orders={n} settled_positions={settled or 0} wins={wins or 0}"
                f" pnl=${pnl:.2f} fees=${fees:.2f} premium=${premium:.2f} return={roi} open={open_n or 0}"
            )
        lines.append("")
        lines.append("recent orders:")
        for ts, strat, mode, ticker, side, kind, limit, count, status, filled, avg, result, pnl in c.execute(
            "SELECT ts_ms, strategy, mode, ticker, side, kind, limit_price, count, status, filled, avg_price, result, pnl"
            f" FROM orders {where} ORDER BY ts_ms DESC LIMIT ?",
            (*args, recent),
        ):
            when = datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%m-%d %H:%MZ")
            px = f"{avg:.4f}" if avg is not None else f"<={limit:.4f}"
            pnl_s = f"{pnl:+.2f}" if pnl is not None else ""
            lines.append(
                f"  {when} {strat:<16} {mode:<5} {kind:<4} {ticker:<28} {side.upper():<3} {filled:g}/{count} @{px}"
                f" {status:<14} -> {result or 'open'} {pnl_s}"
            )
    return "\n".join(lines)
