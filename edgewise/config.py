"""Configuration loaded from environment variables.

Every setting has an environment variable; nothing is read from fixed paths in
the user's home directory. A ``.env`` file in the working directory is loaded
first if present, without overriding variables already set in the process.

Variables:
    KALSHI_KEY_ID: API key id. Required for live trading.
    KALSHI_PRIVATE_KEY_PATH: Path to the RSA private key PEM file.
    KALSHI_PRIVATE_KEY: PEM contents, used when no path is given (CI secrets).
    KALSHI_REST_BASE: REST base URL; defaults to production.
    EDGEWISE_MODE: ``paper`` (default) or ``live``.
    EDGEWISE_DAILY_BUDGET: Dollars the strategy may commit per budget day.
        Unset, empty or zero keeps the runner in paper mode.
    EDGEWISE_PER_MARKET_CAP: Dollar cap per market; zero means no extra cap.
    EDGEWISE_MAX_ORDERS_PER_RUN: Hard cap on orders sent in one run.
    EDGEWISE_BUDGET_TZ / EDGEWISE_BUDGET_RESET_HOUR: When the budget day rolls.
    EDGEWISE_DATA_DIR: Directory for the SQLite ledger and lock file.
    EDGEWISE_PAPER_BUDGET: Notional daily budget used in paper mode when
        EDGEWISE_DAILY_BUDGET is unset. Defaults to 100.
    EDGEWISE_STRATEGY: Strategy import spec, ``package.module:ClassName``.
    EDGEWISE_STRATEGY_PARAMS: JSON object passed to the strategy constructor.
    EDGEWISE_NOTIFY_URL: Optional webhook URL for trade notifications.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_REST_BASE = "https://api.elections.kalshi.com/trade-api/v2"
DEFAULT_STRATEGY = "edgewise.strategies.example:ThresholdToy"


def load_env_file(path: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    """Read ``KEY=VALUE`` lines from a dotenv-style file into ``environ``.

    Blank lines and lines starting with ``#`` are ignored. Surrounding quotes
    are stripped. Existing keys are never overwritten.

    Args:
        path: File to read. A missing file is not an error.
        environ: Mapping to update; defaults to ``os.environ``.

    Returns:
        The key/value pairs parsed from the file.
    """
    target = os.environ if environ is None else environ
    parsed: dict[str, str] = {}
    if not path.is_file():
        return parsed
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        parsed[k] = v.strip().strip('"').strip("'")
    for k, v in parsed.items():
        target.setdefault(k, v)
    return parsed


def _float_env(env: dict[str, str] | os._Environ, name: str, default: float) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as e:
        raise ValueError(f"{name} must be a number, got {raw!r}") from e


@dataclass(frozen=True)
class Credentials:
    """Kalshi API credentials.

    Attributes:
        key_id: API key id, or None.
        private_key_pem: PEM bytes of the RSA private key, or None.
    """

    key_id: str | None = None
    private_key_pem: bytes | None = field(default=None, repr=False)

    @property
    def present(self) -> bool:
        """True when both the key id and the private key are available."""
        return bool(self.key_id and self.private_key_pem)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Credentials":
        """Load credentials from environment variables.

        Args:
            env: Mapping to read; defaults to ``os.environ``.

        Returns:
            Credentials, possibly empty.

        Raises:
            FileNotFoundError: If ``KALSHI_PRIVATE_KEY_PATH`` names a missing file.
        """
        e = os.environ if env is None else env
        key_id = (e.get("KALSHI_KEY_ID") or "").strip() or None
        pem: bytes | None = None
        path = (e.get("KALSHI_PRIVATE_KEY_PATH") or "").strip()
        if path:
            p = Path(path).expanduser()
            if not p.is_file():
                raise FileNotFoundError(f"KALSHI_PRIVATE_KEY_PATH does not exist: {p}")
            pem = p.read_bytes()
        elif (e.get("KALSHI_PRIVATE_KEY") or "").strip():
            pem = e["KALSHI_PRIVATE_KEY"].strip().encode() + b"\n"
        return cls(key_id=key_id, private_key_pem=pem)


@dataclass(frozen=True)
class Settings:
    """Runtime settings shared by the CLI and the runner.

    Attributes:
        mode: Requested mode, ``paper`` or ``live``.
        daily_budget: Dollars per budget day; 0 disables live trading.
        per_market_cap: Dollar cap per market; 0 means only the daily budget applies.
        max_orders_per_run: Upper bound on orders sent in a single run.
        budget_tz: IANA time zone in which the budget day is defined.
        budget_reset_hour: Local hour at which a new budget day starts.
        rest_base: Kalshi REST base URL.
        data_dir: Directory for the ledger database and lock file.
        paper_budget: Notional budget for paper runs without a daily budget.
        strategy: Strategy import spec.
        strategy_params: Keyword arguments for the strategy constructor.
        notify_url: Optional webhook for notifications.
        creds: Kalshi credentials.
    """

    mode: str = "paper"
    daily_budget: float = 0.0
    per_market_cap: float = 0.0
    max_orders_per_run: int = 20
    budget_tz: str = "UTC"
    budget_reset_hour: int = 0
    rest_base: str = DEFAULT_REST_BASE
    data_dir: Path = Path("data")
    paper_budget: float = 100.0
    strategy: str = DEFAULT_STRATEGY
    strategy_params: dict = field(default_factory=dict)
    notify_url: str | None = None
    creds: Credentials = field(default_factory=Credentials)

    @property
    def db_path(self) -> Path:
        """Location of the SQLite ledger."""
        return self.data_dir / "edgewise.db"

    @property
    def api_path_prefix(self) -> str:
        """URL path of the REST base, used when signing requests."""
        return urlparse(self.rest_base).path.rstrip("/")

    @property
    def live(self) -> bool:
        """True only when every live-trading precondition holds.

        Live trading needs ``mode == "live"``, a positive daily budget and
        complete credentials. Anything else falls back to paper trading.
        """
        return self.mode == "live" and self.daily_budget > 0 and self.creds.present

    @property
    def effective_budget(self) -> float:
        """Daily budget for the current mode: the real budget live, a notional one on paper."""
        if self.live:
            return self.daily_budget
        return self.daily_budget if self.daily_budget > 0 else self.paper_budget

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None, dotenv: Path | None = Path(".env")) -> "Settings":
        """Build settings from the environment.

        Args:
            env: Mapping to read; defaults to ``os.environ``.
            dotenv: Optional dotenv file loaded into ``env`` first.

        Returns:
            The resolved settings.

        Raises:
            ValueError: If a numeric variable is malformed or the mode is unknown.
        """
        e = os.environ if env is None else env
        if dotenv is not None:
            load_env_file(dotenv, e)
        mode = (e.get("EDGEWISE_MODE") or "paper").strip().lower()
        if mode not in ("paper", "live"):
            raise ValueError(f"EDGEWISE_MODE must be 'paper' or 'live', got {mode!r}")
        hour = int(_float_env(e, "EDGEWISE_BUDGET_RESET_HOUR", 0))
        if not 0 <= hour <= 23:
            raise ValueError("EDGEWISE_BUDGET_RESET_HOUR must be between 0 and 23")
        raw_params = (e.get("EDGEWISE_STRATEGY_PARAMS") or "").strip()
        try:
            params = json.loads(raw_params) if raw_params else {}
        except json.JSONDecodeError as err:
            raise ValueError(f"EDGEWISE_STRATEGY_PARAMS is not valid JSON: {err}") from err
        if not isinstance(params, dict):
            raise ValueError("EDGEWISE_STRATEGY_PARAMS must be a JSON object")
        return cls(
            mode=mode,
            daily_budget=max(0.0, _float_env(e, "EDGEWISE_DAILY_BUDGET", 0.0)),
            per_market_cap=max(0.0, _float_env(e, "EDGEWISE_PER_MARKET_CAP", 0.0)),
            max_orders_per_run=max(0, int(_float_env(e, "EDGEWISE_MAX_ORDERS_PER_RUN", 20))),
            budget_tz=(e.get("EDGEWISE_BUDGET_TZ") or "UTC").strip(),
            budget_reset_hour=hour,
            rest_base=(e.get("KALSHI_REST_BASE") or DEFAULT_REST_BASE).strip().rstrip("/"),
            data_dir=Path(e.get("EDGEWISE_DATA_DIR") or "data").expanduser(),
            paper_budget=max(0.0, _float_env(e, "EDGEWISE_PAPER_BUDGET", 100.0)),
            strategy=(e.get("EDGEWISE_STRATEGY") or DEFAULT_STRATEGY).strip(),
            strategy_params=params,
            notify_url=(e.get("EDGEWISE_NOTIFY_URL") or "").strip() or None,
            creds=Credentials.from_env(e),
        )
