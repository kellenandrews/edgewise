"""Fee math and fee-aware sizing."""

import pytest

from edgewise.fees import breakeven_prob, contracts_for, maker_fee, order_cost, taker_fee


def test_taker_fee_at_the_money():
    """0.07 * 100 * 0.5 * 0.5 is exactly 1.75."""
    assert taker_fee(100, 0.5) == 1.75


def test_taker_fee_rounds_up_to_cent():
    """0.063 rounds up to 0.07."""
    assert taker_fee(10, 0.9) == 0.07


def test_maker_fee_is_quarter_rate_rounded_up():
    """0.4375 rounds up to 0.44."""
    assert maker_fee(100, 0.5) == 0.44


def test_empty_orders_pay_nothing():
    """Zero contracts means zero fee."""
    assert taker_fee(0, 0.5) == 0.0 and maker_fee(-1, 0.5) == 0.0


def test_breakeven_above_price_and_rejects_zero():
    """Break-even includes the fee; zero size is an error, not a crash."""
    assert breakeven_prob(0.9) > 0.9
    with pytest.raises(ValueError):
        breakeven_prob(0.5, 0)


@pytest.mark.parametrize("dollars,price,expected", [(5.0, 0.1, 50), (5.0, 0.05, 100), (10.0, 0.1, 100), (5.0, 0.7, 7)])
def test_contracts_for_avoids_float_floor_error(dollars, price, expected):
    """Plain ``//`` gives 49 for 5.0 // 0.1; sizing must not lose a contract."""
    assert contracts_for(dollars, price, include_fee=False) == expected


def test_contracts_for_keeps_fee_inside_budget():
    """With fees included, total cost never exceeds the dollars given."""
    for price in (0.05, 0.33, 0.5, 0.77, 0.92):
        n = contracts_for(10.0, price)
        assert order_cost(n, price) <= 10.0 + 1e-9
        assert order_cost(n + 1, price) > 10.0


def test_contracts_for_degenerate_inputs():
    """No money or no price buys nothing."""
    assert contracts_for(0, 0.5) == 0 and contracts_for(5, 0) == 0
