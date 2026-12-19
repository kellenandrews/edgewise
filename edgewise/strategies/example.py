"""Illustrative toy strategy.

``ThresholdToy`` exists to show the plug-in contract end to end and to give
the tests something concrete to drive. It is NOT one of the production
strategies and encodes no market research: the rule is an arbitrary
"buy if it looks cheap and the spread is tight" filter with made-up defaults.
Do not trade it with real money.
"""

from __future__ import annotations

from typing import Iterable, cast

from ..book import OrderBook
from ..models import Market, Side, Signal
from ..strategy import Context, Strategy


class ThresholdToy(Strategy):
    """Buy one side of a market when its ask is at or below a fixed price.

    Args:
        series: Series tickers to scan. Required; there is no default.
        side: Side to buy, ``"yes"`` or ``"no"``.
        max_price: Highest ask the toy will pay.
        max_spread: Widest YES bid/ask spread it will trade into.
        min_minutes_to_close: Skip markets closing sooner than this.
        dollars_per_market: Dollar cap per signal.
        rest: Rest a post-only bid at ``max_price`` instead of taking.
    """

    name = "threshold-toy"

    def __init__(
        self,
        series: list[str] | str | None = None,
        side: str = "yes",
        max_price: float = 0.40,
        max_spread: float = 0.05,
        min_minutes_to_close: float = 30.0,
        dollars_per_market: float = 2.0,
        rest: bool = False,
    ) -> None:
        if isinstance(series, str):
            series = [s.strip() for s in series.split(",") if s.strip()]
        if side not in ("yes", "no"):
            raise ValueError("side must be 'yes' or 'no'")
        if not 0.0 < max_price < 1.0:
            raise ValueError("max_price must be strictly between 0 and 1")
        self._series = list(series or [])
        self.side: Side = cast(Side, side)
        self.max_price = max_price
        self.max_spread = max_spread
        self.min_minutes_to_close = min_minutes_to_close
        self.dollars_per_market = dollars_per_market
        self.rest = rest

    def series(self) -> list[str]:
        """Configured series tickers."""
        return list(self._series)

    def select_markets(self, markets: Iterable[Market], ctx: Context) -> list[Market]:
        """Keep markets with a two-sided quote that are not about to close."""
        out = []
        for m in markets:
            if m.yes_bid is None or m.yes_ask is None:
                continue
            hours = m.hours_to_close(ctx.now_ms)
            if hours is None or hours * 60 < self.min_minutes_to_close:
                continue
            out.append(m)
        return out

    def evaluate(self, market: Market, book: OrderBook, ctx: Context) -> list[Signal]:
        """Emit one signal when the configured side is offered at or below ``max_price``."""
        q = book.quote()
        if q.spread is None or q.spread > self.max_spread + 1e-9:
            return []
        ask, size = q.ask(self.side)
        if self.rest:
            if ask is not None and ask <= self.max_price:
                return []
            return [Signal(market.ticker, self.side, self.max_price, kind="rest",
                           max_dollars=self.dollars_per_market, reason="toy-rest")]
        if ask is None or size <= 0 or ask > self.max_price + 1e-9:
            return []
        return [Signal(market.ticker, self.side, ask, kind="take",
                       max_dollars=self.dollars_per_market, reason="toy-take", score=-ask)]

    def wants(self, ticker: str, side: str, ctx: Context) -> bool:
        """Keep resting orders only on the configured side."""
        return side == self.side
