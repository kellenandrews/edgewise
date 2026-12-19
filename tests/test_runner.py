"""End-to-end runner behaviour against the fake API."""

from edgewise.fees import order_cost
from edgewise.notify import Notifier
from edgewise.runner import Runner, run_lock
from edgewise.strategies.example import ThresholdToy
from edgewise.strategy import Context
from tests.conftest import NOW_MS, market, settings


class Boom(ThresholdToy):
    """A toy whose external inputs fail to load."""

    name = "boom"

    def prepare(self, ctx: Context) -> None:
        """Simulate an unavailable data source."""
        raise RuntimeError("source down")


def _seed(fake, n=3, no_bid="0.66"):
    fake.markets["SER"] = [market(f"SER-{i}", 0.32, 0.34) for i in range(n)]
    for i in range(n):
        fake.books[f"SER-{i}"] = {"yes_dollars": [["0.32", "100"]], "no_dollars": [[no_bid, "100"]]}


def _runner(fake, tmp_path, ledger, creds=None, strategy=None, **kw):
    s = settings(tmp_path, creds, **kw)
    toy = strategy or ThresholdToy(series=["SER"], dollars_per_market=3.0)
    return Runner(toy, s, fake.client(creds), ledger, notifier=Notifier(None), clock=lambda: NOW_MS, echo=lambda s: None)


def test_paper_run_fills_against_book_and_dedupes(fake, tmp_path, ledger):
    """Paper takes fill at book prices and are not repeated next run."""
    _seed(fake)
    r = _runner(fake, tmp_path, ledger).run_once()
    assert r.aborted is None and r.mode == "paper"
    filled = [a for a in r.actions if a.status == "filled"]
    assert len(filled) == 3 and all(order_cost(a.count, 0.34) <= 3.0 for a in filled)
    assert not fake.posted
    again = _runner(fake, tmp_path, ledger).run_once()
    assert {a.status for a in again.actions} == {"held"}


def test_paper_budget_is_enforced(fake, tmp_path, ledger):
    """Total commitment never exceeds the daily budget."""
    _seed(fake, n=5)
    r = _runner(fake, tmp_path, ledger, paper_budget=12.0).run_once()
    assert sum(a.cost for a in r.actions) <= 12.0 + 1e-9
    assert ledger.committed_since("threshold-toy", "paper", 0) <= 12.0 + 1e-9


def test_prepare_failure_places_nothing(fake, tmp_path, ledger):
    """If prepare raises, the cycle aborts before any order."""
    _seed(fake)
    r = _runner(fake, tmp_path, ledger, strategy=Boom(series=["SER"])).run_once()
    assert r.aborted and "source down" in r.aborted and not r.actions


def test_live_run_places_signed_orders_within_budget(fake, tmp_path, ledger, creds):
    """Live mode sends IOC orders and stops at the budget."""
    _seed(fake, n=4)
    r = _runner(fake, tmp_path, ledger, creds, mode="live", daily_budget=8.0).run_once()
    assert r.mode == "live" and fake.posted
    assert all(p["time_in_force"] == "immediate_or_cancel" for p in fake.posted)
    assert ledger.committed_since("threshold-toy", "live", 0) <= 8.0 + 1e-9


def test_live_budget_capped_by_balance(fake, tmp_path, ledger, creds):
    """The account balance caps spending below the configured budget."""
    _seed(fake, n=4)
    fake.balance = 3.0
    _runner(fake, tmp_path, ledger, creds, mode="live", daily_budget=250.0).run_once()
    assert ledger.committed_since("threshold-toy", "live", 0) <= 3.0 + 1e-9


def test_server_error_counts_worst_case_and_blocks_retry(fake, tmp_path, ledger, creds):
    """A 5xx on send is ambiguous: budget is reserved and the market is not retried."""
    _seed(fake, n=1)
    fake.order_status_code = 503
    r = _runner(fake, tmp_path, ledger, creds, mode="live", daily_budget=50.0).run_once()
    assert [a.status for a in r.actions] == ["error"]
    assert ledger.committed_since("threshold-toy", "live", 0) > 0
    fake.order_status_code = 201
    again = _runner(fake, tmp_path, ledger, creds, mode="live", daily_budget=50.0).run_once()
    assert [a.status for a in again.actions] == ["held"]


def test_rejection_frees_budget_and_allows_retry(fake, tmp_path, ledger, creds):
    """A 4xx is a definite no: nothing reserved, retry allowed."""
    _seed(fake, n=1)
    fake.order_status_code = 400
    _runner(fake, tmp_path, ledger, creds, mode="live", daily_budget=50.0).run_once()
    assert ledger.committed_since("threshold-toy", "live", 0) == 0
    fake.order_status_code = 201
    again = _runner(fake, tmp_path, ledger, creds, mode="live", daily_budget=50.0).run_once()
    assert [a.status for a in again.actions] == ["filled"]


def test_disarming_cancels_only_own_resting_orders(fake, tmp_path, ledger, creds):
    """Turning live off cancels this strategy's resting orders and nothing else."""
    _seed(fake, n=2, no_bid="0.50")
    fake.resting = True
    toy = ThresholdToy(series=["SER"], rest=True, max_price=0.40, max_spread=0.5, dollars_per_market=4.0)
    _runner(fake, tmp_path, ledger, creds, strategy=toy, mode="live", daily_budget=50.0).run_once()
    ours = set(fake.orders)
    assert len(ours) == 2
    fake.orders["foreign"] = {"order_id": "foreign", "status": "resting", "ticker": "OTHER-1", "side": "bid"}
    r = _runner(fake, tmp_path, ledger, creds, strategy=toy, mode="paper").run_once()
    assert set(r.canceled) == ours and "foreign" not in fake.canceled


def test_concurrent_run_is_refused(fake, tmp_path, ledger):
    """A second run while the lock is held does nothing."""
    _seed(fake)
    with run_lock(tmp_path / "threshold-toy.lock"):
        r = _runner(fake, tmp_path, ledger).run_once()
    assert r.aborted and "another run" in r.aborted and not r.actions
