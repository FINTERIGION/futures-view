"""Metric definitions that have to mean what everyone else means by the same
name.

Checked against values derived here from the definition rather than against
``compute_metrics``' own output, because the failure mode being guarded is a
formula that is self-consistent and still not the ratio it is labelled as.
"""

from __future__ import annotations

import datetime
import math

import numpy as np
import pytest

from core.metrics import DEFAULT_RISK_FREE_RATE, annualization_factor, compute_metrics

_RETURNS = [0.011, -0.019, 0.014, -0.006, 0.008, -0.012, 0.0, 0.021, -0.028, 0.013,
            0.004, -0.009, 0.017, -0.002, -0.015, 0.006, 0.010, -0.021, 0.009, 0.003]


def _records(returns, initial_cash=100_000.0):
    day = datetime.date(2024, 1, 1)
    equity = initial_cash
    out = []
    for i, r in enumerate(returns):
        equity *= 1.0 + r
        out.append({
            'date': day + datetime.timedelta(days=i),
            'equity': equity,
            'daily_return': r,
            'margin_used': 0.0,
            'available': equity,
            'position': {},
        })
    return out


def test_sortino_uses_downside_deviation_not_the_spread_of_losing_days():
    """Downside deviation is the root mean square of the shortfall below the
    target, over *every* observation.

    The implementation used to take ``excess[excess < 0].std()``, which is a
    different quantity twice over: it centres on the mean of the negatives, so
    it measures how much the bad days differ from one another rather than how
    far they fall, and it divides by the count of negatives rather than the
    sample size. Both are self-consistent and neither is Sortino.
    """
    assert DEFAULT_RISK_FREE_RATE == 0.0
    records = _records(_RETURNS)
    metrics = compute_metrics(records, [], 100_000.0)

    tdy = annualization_factor([r['date'] for r in records])
    assert tdy == 252.0  # < 30 calendar days falls back to 252 instead of spiking to 365.25
    excess = np.array(_RETURNS, dtype=float) - DEFAULT_RISK_FREE_RATE / tdy
    downside_deviation = math.sqrt(float(np.mean(np.minimum(excess, 0.0) ** 2)))
    expected = excess.mean() / downside_deviation * math.sqrt(tdy)
    expected_sharpe = excess.mean() / excess.std(ddof=1) * math.sqrt(tdy)

    assert metrics['sortino_ratio'] == pytest.approx(expected, abs=1e-4)
    assert metrics['sharpe_ratio'] == pytest.approx(expected_sharpe, abs=1e-4)

    # Explicit risk_free_rate override still works as expected.
    m_rf = compute_metrics(records, [], 100_000.0, risk_free_rate=0.03)
    ex_rf = np.array(_RETURNS, dtype=float) - 0.03 / tdy
    dd_rf = math.sqrt(float(np.mean(np.minimum(ex_rf, 0.0) ** 2)))
    assert m_rf['sortino_ratio'] == pytest.approx(ex_rf.mean() / dd_rf * math.sqrt(tdy), abs=1e-4)

    # And the two really do disagree -- this is not a distinction without a
    # difference that happens to round the same way.
    superseded = excess.mean() / excess[excess < 0].std() * math.sqrt(tdy)
    assert abs(superseded - expected) / abs(expected) > 0.05


def test_sortino_is_zero_when_nothing_ever_fell_below_the_target():
    """No shortfall means no downside deviation to divide by. The ratio is
    undefined there, and 0.0 is what every other guard in this module returns
    for an undefined denominator -- not an infinity the JSON layer then has to
    special-case."""
    flat = [0.02] * 10          # every day beats the risk-free rate
    metrics = compute_metrics(_records(flat), [], 100_000.0)
    assert metrics['sortino_ratio'] == 0.0


def test_zero_return_and_zero_pnl_ratios_are_zero_not_inf():
    flat_zero = [0.0] * 10
    zero_trades = [{
        'net_pnl': 0.0,
        'open_date': datetime.date(2024, 1, 1),
        'close_date': datetime.date(2024, 1, 3),
        'open_price': 100.0,
        'close_price': 100.0,
        'size': 1,
        'symbol': 'SA',
        'exit_reason': 'signal',
    }]
    metrics = compute_metrics(_records(flat_zero), zero_trades, 100_000.0)
    assert metrics['calmar_ratio'] == 0.0
    assert metrics['profit_factor'] == 0.0
    assert metrics['profit_loss_ratio'] == 0.0
    assert math.isfinite(metrics['annualized_return'])


def test_extreme_short_window_return_does_not_overflow():
    # Huge positive return over 2 calendar days used to raise OverflowError
    # on (1 + total_return) ** (1 / n_years); it should now complete cleanly.
    records = _records([0.0, 500.0])
    metrics = compute_metrics(records, [], 100_000.0)
    assert metrics['annualized_return'] == float('inf')
    assert metrics['calmar_ratio'] == float('inf')


def test_turnover_uses_traded_notional_including_rolls_and_annualizes_one_way():
    # 252 trading bars (~1 year): 100k flat equity, 1 trade with 400k two-way traded_notional
    # (e.g. open + roll close/open + close) -> one-way annualized turnover = 0.5 * 400k / 100k / 1yr = 2.0x.
    start = datetime.date(2024, 1, 1)
    records = [
        {
            'date': start + datetime.timedelta(days=int(round(i * 365.25 / 252.0))),
            'equity': 100_000.0,
            'daily_return': 0.0,
            'margin_used': 0.0,
            'available': 100_000.0,
            'position': {},
        }
        for i in range(252)
    ]
    trades = [{
        'net_pnl': 0.0,
        'open_date': start,
        'close_date': records[-1]['date'],
        'open_price': 100.0,
        'close_price': 100.0,
        'size': 1,
        'traded_notional': 400_000.0,
        'symbol': 'SA',
        'exit_reason': 'signal',
    }]
    metrics = compute_metrics(records, trades, 100_000.0)
    assert metrics['turnover'] == pytest.approx(2.0, rel=0.02)

