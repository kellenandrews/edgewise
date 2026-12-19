"""Synchronous Kalshi REST client.

Public market data works without credentials. Portfolio endpoints (balance,
orders, cancels) require a key and are signed per request. Read requests are
retried with backoff on rate limits and server errors; order placement is never
retried automatically, so a timeout cannot silently double an order.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Callable, Iterator

import httpx

from .auth import auth_headers, load_private_key
from .book import OrderBook
from .config import DEFAULT_REST_BASE, Credentials
from .models import Market, OrderResult, Side

RETRY_STATUS = {429, 500, 502, 503, 504}


class AuthRequired(RuntimeError):
    """Raised when a signed endpoint is called without credentials."""


def _num(o: dict[str, Any], *keys: str) -> float:
    for k in keys:
        v = o.get(k)
        if v not in (None, ""):
            return float(v)
    return 0.0


def parse_order(o: dict[str, Any], side: Side) -> OrderResult:
    """Normalise an order object from any of the order endpoints.

    Order prices on the wire are quoted on the YES leg; this converts the
    average fill price to the price paid for ``side``.

    Args:
        o: The ``order`` object from the API.
        side: The side we hold.

    Returns:
        The normalised result.
    """
    filled = _num(o, "fill_count_fp", "fill_count")
    remaining = _num(o, "remaining_count_fp", "remaining_count")
    avg_yes = o.get("average_fill_price")
    avg: float | None = None
    if avg_yes not in (None, "") and filled > 0:
        y = float(avg_yes)
        avg = round(y if side == "yes" else 1.0 - y, 4)
    if o.get("taker_fees_dollars") is not None or o.get("maker_fees_dollars") is not None:
        fee = _num(o, "taker_fees_dollars") + _num(o, "maker_fees_dollars")
    else:
        fee = _num(o, "average_fee_paid") * filled
    return OrderResult(
        order_id=o.get("order_id"),
        status=(o.get("status") or "").lower(),
        filled=filled,
        remaining=remaining,
        avg_price=avg,
        fee=round(fee, 4),
    )


def order_side(o: dict[str, Any]) -> Side:
    """Which outcome an order is long, from an order object."""
    s = (o.get("outcome_side") or "").lower()
    if s in ("yes", "no"):
        return s
    bs = (o.get("book_side") or o.get("side") or "").lower()
    return "yes" if bs in ("bid", "yes") else "no"


def order_price(o: dict[str, Any], side: Side) -> float:
    """Limit price of an order expressed for ``side``."""
    yp = o.get("yes_price_dollars")
    y = float(yp) if yp not in (None, "") else float(o.get("yes_price") or 0) / 100
    return round(y if side == "yes" else 1.0 - y, 4)


class KalshiClient:
    """Thin wrapper over the Kalshi trade API.

    Args:
        creds: API credentials; may be empty for read-only use.
        base_url: REST base URL including the ``/trade-api/v2`` path.
        timeout: Per-request timeout in seconds.
        max_retries: Attempts for idempotent reads.
        sleep: Sleep function, injectable for tests.
        transport: Optional httpx transport, used by tests.
    """

    def __init__(
        self,
        creds: Credentials | None = None,
        base_url: str = DEFAULT_REST_BASE,
        timeout: float = 20.0,
        max_retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.creds = creds or Credentials()
        self._key = load_private_key(self.creds.private_key_pem) if self.creds.present and self.creds.private_key_pem else None
        self._prefix = httpx.URL(base_url).path.rstrip("/")
        self._max_retries = max(1, max_retries)
        self._sleep = sleep
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            headers={"User-Agent": "edgewise/0.1"},
            transport=transport,
        )

    def __enter__(self) -> "KalshiClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._http.close()

    @property
    def authenticated(self) -> bool:
        """True when requests can be signed."""
        return self._key is not None

    def _headers(self, method: str, path: str, signed: bool) -> dict[str, str]:
        if not signed:
            return {}
        if self._key is None or not self.creds.key_id:
            raise AuthRequired("this endpoint needs KALSHI_KEY_ID and a private key")
        return auth_headers(self.creds.key_id, self._key, method, self._prefix + path)

    def _get(self, path: str, signed: bool = False, **params: Any) -> dict[str, Any]:
        params = {k: v for k, v in params.items() if v is not None}
        attempt = 0
        while True:
            final = attempt >= self._max_retries - 1
            try:
                r = self._http.get(path, params=params, headers=self._headers("GET", path, signed))
            except httpx.TransportError:
                if final:
                    raise
            else:
                if r.status_code not in RETRY_STATUS or final:
                    r.raise_for_status()
                    return r.json()
            self._sleep(min(1.5 * (attempt + 1), 10.0))
            attempt += 1

    def _paginate(self, path: str, key: str, signed: bool = False, **params: Any) -> Iterator[dict[str, Any]]:
        cursor: str | None = None
        while True:
            d = self._get(path, signed=signed, cursor=cursor, **params)
            yield from d.get(key, [])
            cursor = d.get("cursor") or None
            if not cursor:
                return

    def markets(self, series: str, status: str = "open") -> list[Market]:
        """All markets in a series with the given status, following pagination.

        Args:
            series: Series ticker.
            status: Market status filter, e.g. ``open`` or ``settled``.

        Returns:
            Parsed markets.
        """
        return [Market.from_api(m, series) for m in self._paginate("/markets", "markets", series_ticker=series, status=status, limit=200)]

    def market(self, ticker: str) -> Market:
        """One market by ticker."""
        d = self._get(f"/markets/{ticker}")
        return Market.from_api(d.get("market", d))

    def orderbook(self, ticker: str) -> OrderBook:
        """Current order book for a market."""
        return OrderBook.from_rest(self._get(f"/markets/{ticker}/orderbook"), int(time.time() * 1000))

    def balance(self) -> float:
        """Available cash balance in dollars."""
        d = self._get("/portfolio/balance", signed=True)
        if d.get("balance_dollars") not in (None, ""):
            return float(d["balance_dollars"])
        return float(d.get("balance", 0)) / 100

    def place_order(
        self,
        ticker: str,
        side: Side,
        count: int,
        price: float,
        *,
        time_in_force: str = "immediate_or_cancel",
        post_only: bool = False,
        expiration_s: int | None = None,
        client_order_id: str | None = None,
    ) -> OrderResult:
        """Buy ``count`` contracts of ``side`` at no worse than ``price``.

        Orders are quoted on the YES leg: buying YES at ``p`` is a YES bid at
        ``p``; buying NO at ``p`` is a YES ask at ``1 - p``.

        Args:
            ticker: Market ticker.
            side: Outcome to buy.
            count: Contracts; must be positive.
            price: Limit price for ``side`` in dollars.
            time_in_force: ``immediate_or_cancel`` or ``good_till_canceled``.
            post_only: Reject instead of crossing the spread.
            expiration_s: Optional expiry for resting orders, epoch seconds.
            client_order_id: Idempotency key; generated when omitted.

        Returns:
            The normalised order result.

        Raises:
            ValueError: On a non-positive count or out-of-range price.
            AuthRequired: Without credentials.
            httpx.HTTPStatusError: If the exchange rejects the order.
        """
        if count <= 0:
            raise ValueError("count must be positive")
        if not 0.0 < price < 1.0:
            raise ValueError("price must be strictly between 0 and 1")
        yes_price = round(price if side == "yes" else 1.0 - price, 4)
        body: dict[str, Any] = {
            "ticker": ticker,
            "client_order_id": client_order_id or str(uuid.uuid4()),
            "side": "bid" if side == "yes" else "ask",
            "count": f"{int(count)}.00",
            "price": f"{yes_price:.4f}",
            "time_in_force": time_in_force,
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": bool(post_only),
        }
        if expiration_s:
            body["expiration_time"] = int(expiration_s)
        path = "/portfolio/events/orders"
        headers = {**self._headers("POST", path, True), "Content-Type": "application/json"}
        r = self._http.post(path, content=json.dumps(body), headers=headers)
        r.raise_for_status()
        d = r.json()
        return parse_order(d.get("order", d), side)

    def order(self, order_id: str) -> dict[str, Any]:
        """Raw order object by id."""
        return self._get(f"/portfolio/orders/{order_id}", signed=True).get("order", {})

    def resting_orders(self) -> list[dict[str, Any]]:
        """All resting orders on the account, following pagination."""
        return list(self._paginate("/portfolio/orders", "orders", signed=True, status="resting", limit=200))

    def cancel(self, order_id: str, ticker: str) -> None:
        """Cancel one resting order.

        Raises:
            httpx.HTTPStatusError: If the exchange refuses the cancel.
        """
        path = f"/portfolio/events/orders/{order_id}"
        r = self._http.delete(path, params={"market_ticker": ticker}, headers=self._headers("DELETE", path, True))
        r.raise_for_status()
