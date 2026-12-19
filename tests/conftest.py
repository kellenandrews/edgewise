"""Shared fixtures: an in-memory fake of the Kalshi REST API."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from edgewise.client import KalshiClient
from edgewise.config import Credentials, Settings
from edgewise.ledger import Ledger

BASE = "https://api.test/trade-api/v2"
NOW_MS = 1_800_000_000_000


@pytest.fixture(scope="session")
def rsa_key() -> rsa.RSAPrivateKey:
    """A throwaway RSA key generated once per test session."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def pem(rsa_key: rsa.RSAPrivateKey) -> bytes:
    """The session key as unencrypted PKCS#8 PEM."""
    return rsa_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


@pytest.fixture
def creds(pem: bytes) -> Credentials:
    """Complete test credentials."""
    return Credentials(key_id="test-key", private_key_pem=pem)


def market(ticker: str, yes_bid: float, yes_ask: float, close_ms: int = NOW_MS + 30 * 3_600_000, **extra: Any) -> dict:
    """An API-shaped market object."""
    from datetime import datetime, timezone

    close = datetime.fromtimestamp(close_ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "ticker": ticker,
        "status": "open",
        "close_time": close,
        "yes_bid_dollars": f"{yes_bid:.4f}",
        "yes_ask_dollars": f"{yes_ask:.4f}",
        **extra,
    }


@dataclass
class FakeKalshi:
    """Routes httpx requests to canned responses and records what was sent."""

    markets: dict[str, list[dict]] = field(default_factory=dict)
    books: dict[str, dict] = field(default_factory=dict)
    results: dict[str, dict] = field(default_factory=dict)
    balance: float = 1000.0
    fill_ratio: float = 1.0
    order_status_code: int = 201
    resting: bool = False
    orders: dict[str, dict] = field(default_factory=dict)
    posted: list[dict] = field(default_factory=list)
    canceled: list[str] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    page_size: int = 1000

    def handler(self, request: httpx.Request) -> httpx.Response:
        """Serve one request from the in-memory state."""
        self.requests.append(request)
        path = request.url.path.removeprefix("/trade-api/v2")
        p = request.url.params
        if request.method == "GET" and path == "/markets":
            ms = self.markets.get(p.get("series_ticker", ""), [])
            start = int(p.get("cursor") or 0)
            page = ms[start:start + self.page_size]
            nxt = start + self.page_size
            return httpx.Response(200, json={"markets": page, "cursor": str(nxt) if nxt < len(ms) else ""})
        if request.method == "GET" and path.endswith("/orderbook"):
            t = path.split("/")[2]
            return httpx.Response(200, json={"orderbook_fp": self.books.get(t, {})})
        if request.method == "GET" and path.startswith("/markets/"):
            t = path.split("/")[2]
            return httpx.Response(200, json={"market": self.results.get(t, {"ticker": t, "status": "open", "result": ""})})
        if path == "/portfolio/balance":
            return httpx.Response(200, json={"balance_dollars": f"{self.balance:.2f}"})
        if request.method == "POST" and path == "/portfolio/events/orders":
            body = json.loads(request.content)
            self.posted.append(body)
            if self.order_status_code >= 300:
                return httpx.Response(self.order_status_code, json={"error": "nope"})
            count = float(body["count"])
            filled = 0.0 if self.resting else round(count * self.fill_ratio)
            oid = f"o{len(self.posted)}"
            o = {
                "order_id": oid,
                "status": "resting" if self.resting else "executed",
                "fill_count": f"{filled:.2f}",
                "remaining_count": f"{count - filled:.2f}" if self.resting else "0.00",
                "average_fill_price": body["price"] if filled else None,
                "average_fee_paid": "0.01" if filled else "0",
            }
            self.orders[oid] = {**o, "side": body["side"], "ticker": body["ticker"]}
            return httpx.Response(201, json={"order": o})
        if request.method == "GET" and path.startswith("/portfolio/orders/"):
            oid = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"order": self.orders.get(oid, {})})
        if request.method == "GET" and path == "/portfolio/orders":
            return httpx.Response(200, json={"orders": [o for o in self.orders.values() if o["status"] == "resting"], "cursor": ""})
        if request.method == "DELETE" and path.startswith("/portfolio/events/orders/"):
            oid = path.rsplit("/", 1)[1]
            self.canceled.append(oid)
            if oid in self.orders:
                self.orders[oid]["status"] = "canceled"
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": f"unrouted {request.method} {path}"})

    def client(self, creds: Credentials | None = None) -> KalshiClient:
        """A real KalshiClient wired to this fake."""
        return KalshiClient(creds, base_url=BASE, transport=httpx.MockTransport(self.handler), sleep=lambda s: None)


@pytest.fixture
def fake() -> FakeKalshi:
    """A fresh fake API."""
    return FakeKalshi()


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[Ledger]:
    """A ledger in a temporary directory."""
    led = Ledger(tmp_path / "ledger.db")
    yield led
    led.close()


def settings(tmp_path: Path, creds: Credentials | None = None, **kw: Any) -> Settings:
    """Settings pointing at the fake API and a temporary data directory."""
    base: dict[str, Any] = dict(data_dir=tmp_path, rest_base=BASE, creds=creds or Credentials())
    base.update(kw)
    return Settings(**base)
