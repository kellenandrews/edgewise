"""Order-book model for binary Kalshi markets.

Kalshi books are bid-only on each side. A YES ask is the complement of the best
NO bid (``1 - best_no_bid``) and a NO ask is the complement of the best YES
bid. Buying YES therefore lifts resting NO bids, and vice versa.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def _r(p: float) -> float:
    return round(p, 4)


@dataclass(frozen=True)
class Quote:
    """Top of book for both sides of a binary market.

    Attributes:
        yes_bid: Best YES bid, or None.
        yes_ask: Best YES ask (``1 - best NO bid``), or None.
        no_bid: Best NO bid, or None.
        no_ask: Best NO ask (``1 - best YES bid``), or None.
        yes_ask_size: Contracts available at the YES ask.
        no_ask_size: Contracts available at the NO ask.
    """

    yes_bid: float | None
    yes_ask: float | None
    no_bid: float | None
    no_ask: float | None
    yes_ask_size: float = 0.0
    no_ask_size: float = 0.0

    @property
    def mid(self) -> float | None:
        """YES midpoint, or None when either side of the YES quote is missing."""
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return (self.yes_bid + self.yes_ask) / 2

    @property
    def spread(self) -> float | None:
        """YES ask minus YES bid, or None when either side is missing."""
        if self.yes_bid is None or self.yes_ask is None:
            return None
        return _r(self.yes_ask - self.yes_bid)

    def ask(self, side: str) -> tuple[float | None, float]:
        """Best ask price and size for ``side`` (``"yes"`` or ``"no"``)."""
        return (self.yes_ask, self.yes_ask_size) if side == "yes" else (self.no_ask, self.no_ask_size)


@dataclass
class OrderBook:
    """Mutable bid ladders for both sides of one market.

    Attributes:
        yes_bids: Price to resting size for YES bids.
        no_bids: Price to resting size for NO bids.
        ts_ms: Timestamp of the last update.
    """

    yes_bids: dict[float, float] = field(default_factory=dict)
    no_bids: dict[float, float] = field(default_factory=dict)
    ts_ms: int = 0

    def load_snapshot(self, yes: list[list[Any]], no: list[list[Any]], ts_ms: int) -> None:
        """Replace both ladders.

        Args:
            yes: ``[price, size]`` pairs for YES bids, prices in dollars.
            no: ``[price, size]`` pairs for NO bids.
            ts_ms: Snapshot timestamp.
        """
        self.yes_bids = {_r(float(p)): float(s) for p, s in yes if float(s) > 0}
        self.no_bids = {_r(float(p)): float(s) for p, s in no if float(s) > 0}
        self.ts_ms = ts_ms

    @classmethod
    def from_rest(cls, payload: dict[str, Any], ts_ms: int = 0) -> "OrderBook":
        """Build a book from a ``GET /markets/{ticker}/orderbook`` response.

        Accepts both the fixed-point (``orderbook_fp`` with ``*_dollars``
        ladders) and the legacy cents (``orderbook`` with ``yes``/``no``) shapes.

        Args:
            payload: Parsed JSON response.
            ts_ms: Timestamp to stamp on the book.

        Returns:
            The populated order book.
        """
        book = cls()
        fp = payload.get("orderbook_fp")
        if fp:
            book.load_snapshot(fp.get("yes_dollars") or [], fp.get("no_dollars") or [], ts_ms)
            return book
        ob = payload.get("orderbook") or {}
        cents = [[[float(p) / 100, s] for p, s in (ob.get(k) or [])] for k in ("yes", "no")]
        book.load_snapshot(cents[0], cents[1], ts_ms)
        return book

    def apply_delta(self, side: str, price: float, delta: float, ts_ms: int) -> None:
        """Apply an incremental size change to one level.

        Args:
            side: ``"yes"`` or ``"no"``.
            price: Level price in dollars.
            delta: Signed change in resting size.
            ts_ms: Update timestamp.
        """
        book = self.yes_bids if side == "yes" else self.no_bids
        p = _r(price)
        new = book.get(p, 0.0) + delta
        if new <= 1e-9:
            book.pop(p, None)
        else:
            book[p] = new
        self.ts_ms = ts_ms

    def quote(self) -> Quote:
        """Current top of book."""
        yb = max(self.yes_bids) if self.yes_bids else None
        nb = max(self.no_bids) if self.no_bids else None
        return Quote(
            yes_bid=yb,
            yes_ask=_r(1.0 - nb) if nb is not None else None,
            no_bid=nb,
            no_ask=_r(1.0 - yb) if yb is not None else None,
            yes_ask_size=self.no_bids.get(nb, 0.0) if nb is not None else 0.0,
            no_ask_size=self.yes_bids.get(yb, 0.0) if yb is not None else 0.0,
        )

    def asks(self, side: str) -> list[tuple[float, float]]:
        """Full ask ladder for ``side`` as ``(price, size)``, cheapest first.

        Args:
            side: ``"yes"`` or ``"no"``.

        Returns:
            Ask levels derived from the opposite side's bids.
        """
        opposite = self.no_bids if side == "yes" else self.yes_bids
        return sorted((_r(1.0 - p), s) for p, s in opposite.items())

    def fillable(self, side: str, limit: float) -> tuple[float, float]:
        """Contracts and premium a taker would get sweeping up to ``limit``.

        Args:
            side: ``"yes"`` or ``"no"``.
            limit: Worst acceptable price.

        Returns:
            ``(contracts, premium)`` available at or below ``limit``.
        """
        n = cost = 0.0
        for p, s in self.asks(side):
            if p > limit + 1e-9:
                break
            n += s
            cost += p * s
        return n, cost
