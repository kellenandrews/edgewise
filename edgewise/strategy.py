"""The strategy plug-in interface.

A strategy decides *what* to trade. Everything else (market discovery, risk
limits, sizing, deduplication, order placement, logging, settlement) is the
runner's job. A strategy is any class implementing :class:`Strategy`; it is
loaded by import spec, so production strategies can live in a separate,
private package and be selected with ``EDGEWISE_STRATEGY=pkg.module:Class``.
"""

from __future__ import annotations

import importlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .book import OrderBook
from .models import Market, Signal


@dataclass
class Context:
    """Read-only inputs handed to a strategy on each evaluation.

    Attributes:
        now_ms: Evaluation time in epoch milliseconds.
        live: Whether the run is placing real orders.
        params: Free-form parameters from the strategy's configuration.
    """

    now_ms: int
    live: bool = False
    params: Mapping[str, Any] = field(default_factory=dict)


class Strategy(ABC):
    """Base class for strategies.

    Subclasses set :attr:`name` and implement :meth:`series`,
    :meth:`select_markets` and :meth:`evaluate`. :meth:`prepare` is an
    optional hook for loading external inputs once per run; if it raises, the
    runner places no orders for that run.
    """

    name: str = "strategy"

    @abstractmethod
    def series(self) -> list[str]:
        """Series tickers whose open markets the runner should fetch."""

    def prepare(self, ctx: Context) -> None:
        """Load any per-run inputs. Raise to abort the run without trading."""

    @abstractmethod
    def select_markets(self, markets: Iterable[Market], ctx: Context) -> list[Market]:
        """Narrow the fetched markets to those worth an order-book request.

        Args:
            markets: Open markets from :meth:`series`.
            ctx: Run context.

        Returns:
            Markets to evaluate.
        """

    @abstractmethod
    def evaluate(self, market: Market, book: OrderBook, ctx: Context) -> list[Signal]:
        """Turn one market and its live book into zero or more signals.

        Args:
            market: The market listing.
            book: Fresh order book for the market.
            ctx: Run context.

        Returns:
            Signals for the runner to size and execute.
        """

    def wants(self, ticker: str, side: str, ctx: Context) -> bool:
        """Whether a resting order on ``ticker``/``side`` is still wanted.

        The runner cancels this strategy's resting orders for which this
        returns False. The default keeps every resting order.
        """
        return True


def load_strategy(spec: str, params: Mapping[str, Any] | None = None) -> Strategy:
    """Instantiate a strategy from an import spec.

    Args:
        spec: ``package.module:ClassName``.
        params: Keyword arguments passed to the class constructor.

    Returns:
        The strategy instance.

    Raises:
        ValueError: If the spec is malformed.
        TypeError: If the target is not a :class:`Strategy`.
    """
    if ":" not in spec:
        raise ValueError(f"strategy spec must look like 'package.module:ClassName', got {spec!r}")
    mod_name, cls_name = spec.split(":", 1)
    cls = getattr(importlib.import_module(mod_name), cls_name)
    obj = cls(**dict(params or {}))
    if not isinstance(obj, Strategy):
        raise TypeError(f"{spec} is not an edgewise Strategy")
    return obj
