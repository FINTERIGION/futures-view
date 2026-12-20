"""Tests for ``core.factor_eval``: open-to-open returns, CS/TS eval, synthesis, corr."""

from __future__ import annotations

import numpy as np
import pytest

from core.factor_eval import (
    compute_forward_returns,
    compute_open_to_open_returns,
    newey_west_tstat,
    run_factor_evaluation,
)
from tests.conftest import build_market, build_panel


def _monotonic_trend_market(n_bars: int = 160):
    """6 symbols with strictly ordered constant drift rates -> deterministic CS RankIC = +1."""
    rates = {
        'SA': 0.006,
        'FG': 0.004,
        'CF': 0.002,
        'C': -0.002,
        'JM': -0.004,
        'RB': -0.006,
    }
    products = {}
    for sym, rate in rates.items():
        # Constant growth + tiny deterministic ripple so vol > 0 without changing drift order
        t = np.arange(n_bars, dtype='float64')
        close = 100.0 * np.exp(rate * t + 0.002 * np.sin(t * 0.7))
        open_ = close.copy()
        high = close * 1.005
        low = close * 0.995
        oi = np.full(n_bars, 5000.0)
        vol = np.full(n_bars, 1000.0)
        weighted = {
            'open': open_, 'high': high, 'low': low, 'close': close,
            'settle': close, 'oi': oi, 'volume': vol, 'session': np.ones(n_bars),
        }
        code = f'{sym}2505'
        far_code = f'{sym}2509'
        # Make carry aligned with drift too (backwardation for uptrend, contango for downtrend)
        far_close = close * np.exp(-rate * 20.0)
        contracts = {
            code: {i: (open_[i], high[i], low[i], close[i], close[i], oi[i], vol[i]) for i in range(n_bars)},
            far_code: {i: (far_close[i], far_close[i] * 1.005, far_close[i] * 0.995, far_close[i], far_close[i], 3000.0, 500.0) for i in range(n_bars)},
        }
        products[sym] = build_panel(
            sym, n_bars, weighted=weighted, contracts=contracts,
            contract_by_bar=[code] * n_bars, first_bar=0,
        )
    return build_market(products, n_bars, start='2024-01-01')


def test_open_to_open_returns_have_zero_roll_jump():
    """Rolling from contract A (100) to contract B (150) at bar 5 OPEN must not create a +50% jump."""
    n_bars = 10
    # Contract A stays flat at 100 on bars 0..5; Contract B stays flat at 150 on bars 5..9
    c_a = {i: (100.0, 101.0, 99.0, 100.0, 100.0, 1000.0, 500.0) for i in range(6)}
    c_b = {i: (150.0, 151.0, 149.0, 150.0, 150.0, 2000.0, 500.0) for i in range(5, n_bars)}
    cbb = ['SA2505'] * 5 + ['SA2509'] * 5
    panel = build_panel('SA', n_bars, contracts={'SA2505': c_a, 'SA2509': c_b}, contract_by_bar=cbb)
    market = build_market({'SA': panel}, n_bars)

    r_oo = compute_open_to_open_returns(market)
    np.testing.assert_allclose(r_oo[0, :n_bars - 1], 0.0, atol=1e-12)
    assert np.isnan(r_oo[0, n_bars - 1])

    fwd3 = compute_forward_returns(r_oo, 3)
    np.testing.assert_allclose(fwd3[0, :n_bars - 4], 0.0, atol=1e-12)


def test_cs_evaluation_positive_ic_and_monotonic_quantiles():
    market = _monotonic_trend_market(160)
    out = run_factor_evaluation(
        market,
        [{'key': 'vol_adj_momentum', 'weight': 1.0, 'params': {'lookback': 20, 'skip': 0, 'vol_window': 10}}],
        mode='cs',
        horizons=(1, 5, 10),
        rebalance_days=5,
        n_quantiles=3,
        weighting='equal',
        cost_bps=0.0,
        check_library_corr=True,
    )
    summary = out['summary']
    report = out['report']
    assert summary['mode'] == 'cs'
    assert summary['rank_ic_mean'] > 0.9
    assert summary['monotonicity'] > 0.9
    assert summary['ls_ann_return'] > 0.0
    assert summary['ls_sharpe'] > 1.0
    assert len(report['quantiles']) == 3
    assert report['quantiles'][-1]['metrics']['annualized_return'] > report['quantiles'][0]['metrics']['annualized_return']
    assert len(report['decay']) == 3
    assert len(report['by_year']) >= 1
    assert len(report['by_symbol']) == 6
    assert report['library_corr'] is not None
    assert set(out['series_by_symbol'].keys()) == set(market.symbols)


def test_ts_evaluation_produces_positive_edge_on_trends():
    market = _monotonic_trend_market(160)
    out = run_factor_evaluation(
        market,
        [{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 5, 'slow': 20, 'vol_window': 10}}],
        mode='ts',
        horizons=(1, 5, 10),
        rebalance_days=5,
        n_quantiles=3,
        weighting='inv_vol',
        cost_bps=1.0,
    )
    summary = out['summary']
    assert summary['mode'] == 'ts'
    assert summary['ls_ann_return'] > 0.0
    assert summary['ls_sharpe'] > 1.0
    assert len(out['report']['by_symbol']) == 6


@pytest.mark.parametrize('combine_method', ['weighted', 'icir_weighted', 'orthogonal'])
@pytest.mark.parametrize('mode', ['cs', 'ts'])
def test_multifactor_synthesis_and_correlation_matrix(combine_method, mode):
    market = _monotonic_trend_market(160)
    out = run_factor_evaluation(
        market,
        [
            {'key': 'vol_adj_momentum', 'weight': 1.0, 'params': {'lookback': 20, 'skip': 0, 'vol_window': 10}},
            {'key': 'term_structure_carry', 'weight': 1.0, 'params': {'smooth': 3}},
            {'key': 'return_skewness', 'weight': 0.5, 'params': {'window': 25}},
        ],
        mode=mode,
        combine_method=combine_method,
        horizons=(1, 5),
        rebalance_days=5,
        n_quantiles=3,
    )
    report = out['report']
    assert len(report['component_stats']) == 3
    cm = report['corr_matrix']
    assert cm is not None
    assert cm['keys'] == ['vol_adj_momentum', 'term_structure_carry', 'return_skewness']
    for i in range(3):
        assert cm['signal_corr'][i][i] == 1.0
        for j in range(3):
            assert cm['signal_corr'][i][j] == cm['signal_corr'][j][i]


def test_newey_west_penalizes_positive_autocorrelation():
    # Identical mean & variance, but positively autocorrelated series has smaller NW t-stat
    rng = np.random.default_rng(1)
    iid = rng.normal(0.1, 0.2, 300)
    # Smooth positively autocorrelated series with same mean
    ar = np.convolve(iid, np.ones(5) / 5.0, mode='valid')
    t0 = newey_west_tstat(ar, max_lag=0)
    t4 = newey_west_tstat(ar, max_lag=4)
    assert abs(t4) < abs(t0)


def test_ts_neutral_zone_accounting_charges_exit_cost_and_keeps_calendar_flat_days():
    from core.factor_eval import _evaluate_ts, _simulate_ts_portfolio

    market = _monotonic_trend_market(120)
    r_oo = compute_open_to_open_returns(market)
    vol_mat = np.full((6, 120), 0.01, dtype='float64')

    # Intrinsic neutral/flat zone: active on bars 20..59 (+1 for uptrends, -1 for downtrends),
    # then strictly 0.0 (flat) on bars 60..119.
    sig = np.full((6, 120), np.nan, dtype='float64')
    sig[:, 20:] = 0.0
    for si, sym in enumerate(market.symbols):
        direction = 1.0 if sym in ('SA', 'FG', 'CF') else -1.0
        sig[si, 20:60] = direction

    sim = _simulate_ts_portfolio(
        sig, r_oo, vol_mat,
        rebalance_days=1, weighting='equal', cost_bps=10.0, buffer=0.0, bpy=252.0,
    )
    # Bar 60 close -> bar 61 OPEN flattens from full position to 0.0:
    # gross return on bar 61 is 0.0, but closing turnover cost MUST be deducted on net[61].
    assert sim['gross'][61] == pytest.approx(0.0)
    assert sim['turnover'][61] > 0.0
    assert sim['net'][61] < 0.0
    assert sim['net'][61] == pytest.approx(-sim['turnover'][61] * 2.0 * 10.0 * 1e-4)
    # Subsequent flat days carry 0.0 return (finite, not NaN) and zero turnover
    np.testing.assert_allclose(sim['gross'][62:119], 0.0, atol=1e-12)
    np.testing.assert_allclose(sim['net'][62:119], 0.0, atol=1e-12)
    # Per-symbol net also deducts closing cost on bar 61 and keeps 0.0 on subsequent flat days
    assert np.all(sim['sym_net'][:, 61] < 0.0)
    np.testing.assert_allclose(sim['sym_net'][:, 62:119], 0.0, atol=1e-12)

    ev = _evaluate_ts(
        market, sig, sig, r_oo, vol_mat,
        horizons=(1, 5), primary_horizon=1, rebalance_days=1, n_quantiles=3,
        weighting='equal', cost_bps=10.0, buffer=0.0, ts_threshold=0.0,
    )
    summary = ev['summary']
    # Active for 40 of ~98 evaluated bars -> ~40% active, ~60% flat
    assert 35.0 <= summary['active_pct'] <= 45.0
    assert summary['flat_pct'] == pytest.approx(100.0 - summary['active_pct'], abs=0.2)
    assert summary['long_pct'] + summary['short_pct'] == pytest.approx(summary['active_pct'], abs=0.2)
    # All-flat days must NOT be counted as losses in daily directional edge win rate
    assert summary['rank_ic_win_rate'] > 95.0
    # Equity curve remains continuous (no None gaps) through the flat period
    net_eq = ev['portfolio']['net_equity']
    assert all(v is not None for v in net_eq[21:119])
    assert net_eq[110] == pytest.approx(net_eq[62])
    # Per-symbol breakdown includes active_pct / flat_pct
    for row in ev['by_symbol']:
        assert 35.0 <= row['active_pct'] <= 45.0
        assert row['flat_pct'] == pytest.approx(100.0 - row['active_pct'], abs=0.2)


def test_ts_evaluation_with_ts_threshold_deadzone_and_all_flat_edge_case():
    market = _monotonic_trend_market(160)
    base = run_factor_evaluation(
        market,
        [{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 5, 'slow': 20, 'vol_window': 10}}],
        mode='ts',
        preprocess='forecast',
        horizons=(1, 5),
        rebalance_days=5,
        n_quantiles=3,
        weighting='inv_vol',
        cost_bps=1.0,
        ts_threshold=0.0,
    )
    # Apply a deadzone large enough to silence weaker signals (some bars < 1.05 in forecast space)
    deadzoned = run_factor_evaluation(
        market,
        [{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 5, 'slow': 20, 'vol_window': 10}}],
        mode='ts',
        preprocess='forecast',
        horizons=(1, 5),
        rebalance_days=5,
        n_quantiles=3,
        weighting='inv_vol',
        cost_bps=1.0,
        ts_threshold=1.05,
    )
    assert deadzoned['report']['ts_threshold'] == pytest.approx(1.05)
    assert deadzoned['summary']['ts_threshold'] == pytest.approx(1.05)
    assert deadzoned['summary']['active_pct'] < base['summary']['active_pct']
    # Signal series overlaid on chart must zero out entries within [-1.05, 1.05]
    sa_sig = deadzoned['series_by_symbol']['SA']['signal']
    assert all(v is None or v == 0.0 or abs(v) > 1.05 for v in sa_sig)

    # Extreme deadzone (forecast is capped at 2.0) -> 100% flat without NaN crash
    all_flat = run_factor_evaluation(
        market,
        [{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 5, 'slow': 20, 'vol_window': 10}}],
        mode='ts',
        preprocess='forecast',
        horizons=(1, 5),
        rebalance_days=5,
        n_quantiles=3,
        weighting='inv_vol',
        cost_bps=1.0,
        ts_threshold=2.0,
    )
    assert all_flat['summary']['active_pct'] == pytest.approx(0.0)
    assert all_flat['summary']['flat_pct'] == pytest.approx(100.0)
    assert all_flat['summary']['ls_ann_return'] == pytest.approx(0.0)
    assert all_flat['summary']['ann_turnover'] == pytest.approx(0.0)
    assert all_flat['summary']['ls_sharpe'] is None

    with pytest.raises(ValueError, match='ts_threshold'):
        run_factor_evaluation(
            market,
            [{'key': 'ewmac', 'weight': 1.0}],
            mode='ts',
            ts_threshold=-0.1,
        )
