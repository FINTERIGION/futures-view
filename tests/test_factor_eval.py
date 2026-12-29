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


def test_open_to_open_preserves_dark_bar_gap_return():
    """A contract dark on bar 1 must preserve the full open[0] -> open[2] move without dropping the gap."""
    c = {
        0: (100.0, 103.0, 99.0, 102.0, 102.0, 1000.0, 500.0),
        2: (108.0, 111.0, 107.0, 110.0, 110.0, 1000.0, 500.0),
        3: (110.0, 112.0, 109.0, 110.0, 110.0, 1000.0, 500.0),
    }
    panel = build_panel('SA', 4, contracts={'SA2505': c}, contract_by_bar=['SA2505', '', 'SA2505', 'SA2505'])
    r_oo = compute_open_to_open_returns(build_market({'SA': panel}, 4))[0]
    assert r_oo[0] == pytest.approx(108.0 / 100.0 - 1.0)
    assert np.isnan(r_oo[1])
    assert r_oo[2] == pytest.approx(110.0 / 108.0 - 1.0)
    assert np.isnan(r_oo[3])
    comp = float(np.prod(1.0 + np.where(np.isfinite(r_oo[:3]), r_oo[:3], 0.0)) - 1.0)
    assert comp == pytest.approx(110.0 / 100.0 - 1.0)


def test_final_bar_is_nan_and_rebalance_flattens_when_empty():
    from core.factor_eval import _simulate_cs_quantiles, _simulate_ts_portfolio

    market = _monotonic_trend_market(60)
    r_oo = compute_open_to_open_returns(market)
    vol_mat = np.full((6, 60), 0.01, dtype='float64')
    sig = np.tile(np.array([3.0, 2.0, 1.0, -1.0, -2.0, -3.0])[:, None], (1, 60))

    sim_cs = _simulate_cs_quantiles(
        sig, r_oo, vol_mat, n_quantiles=3, rebalance_days=1, weighting='equal', min_cs=4, cost_bps=10.0,
    )
    sim_ts = _simulate_ts_portfolio(
        sig, r_oo, vol_mat, rebalance_days=1, weighting='equal', cost_bps=10.0, buffer=0.0,
    )
    # Final bar (n_bars - 1) has no next OPEN so gross/net must stay NaN (not 0.0 minus cost).
    assert np.isnan(sim_cs['ls_gross'][-1])
    assert np.isnan(sim_cs['ls_net'][-1])
    assert np.isnan(sim_ts['gross'][-1])
    assert np.isnan(sim_ts['net'][-1])

    # Single-symbol vs multi-symbol TS must both flatten to 0.0 when signal turns NaN on rebalance day.
    sig1 = np.ones((1, 40), dtype='float64')
    sig1[0, 20:] = np.nan
    s1 = _simulate_ts_portfolio(sig1, r_oo[:1], vol_mat[:1], rebalance_days=1, weighting='equal', cost_bps=0.0, buffer=0.0)
    sig2 = np.ones((2, 40), dtype='float64')
    sig2[0, 20:] = np.nan
    s2 = _simulate_ts_portfolio(sig2, r_oo[:2], vol_mat[:2], rebalance_days=1, weighting='equal', cost_bps=0.0, buffer=0.0)
    assert s1['weights'][0, 25] == pytest.approx(0.0)
    assert s2['weights'][0, 25] == pytest.approx(0.0)
    # Standalone per-symbol series in TS is invariant to the number of other symbols in the run.
    np.testing.assert_allclose(s1['sym_net'][0], s2['sym_net'][0], equal_nan=True)


def test_ts_component_icir_redundancy_and_duplicate_keys():
    from core.factor_eval import check_library_redundancy
    from core.factor_ops import preprocess_factor
    from factors.base import FactorContext

    market = _monotonic_trend_market(160)
    # Same factor with two distinct param sets must get unique corr_matrix keys & component ids.
    out = run_factor_evaluation(
        market,
        [
            {'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 5, 'slow': 20, 'vol_window': 10}},
            {'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 10, 'slow': 40, 'vol_window': 10}},
        ],
        mode='ts',
        horizons=(1, 5),
        rebalance_days=5,
        check_library_corr=True,
    )
    report = out['report']
    keys = report['corr_matrix']['keys']
    assert len(set(keys)) == 2
    ids = [c['id'] for c in report['component_stats']]
    assert ids == keys
    # TS component rank_icir must be daily-edge IR, not a copy of annualized Sharpe.
    for comp in report['component_stats']:
        assert comp['rank_icir'] is not None and comp['sharpe_ratio'] is not None
        assert comp['rank_icir'] != pytest.approx(comp['sharpe_ratio'])
    # Mode-incompatible CS-only factor (vol_compression) must not appear in TS redundancy check.
    lib_keys = {r['key'] for r in (report['library_corr'] or [])}
    assert 'vol_compression' not in lib_keys

    # Self-redundancy under rolling ts_rank must detect exact 1.0 correlation.
    ctx = FactorContext(market)
    raw = ctx.factor('vol_adj_momentum')
    sig = preprocess_factor(raw, mode='ts', method='ts_rank', ts_window=60)
    rows = check_library_redundancy(ctx, sig, exclude_keys=(), mode='ts', preprocess='ts_rank', ts_window=60)
    self_row = next(r for r in rows if r['key'] == 'vol_adj_momentum')
    assert self_row['signal_corr'] == pytest.approx(1.0, abs=1e-9)
    assert self_row['redundant'] is True


def test_newey_west_preserves_calendar_spacing_across_nan_gaps():
    arr = np.full(100, np.nan, dtype='float64')
    for k in range(0, 100, 10):
        arr[k] = 1.5 if (k // 10) % 2 == 0 else -0.5
    # With 10-bar spacing between non-NaN points, lag-1 autocovariance is identically zero.
    assert newey_west_tstat(arr, max_lag=1) == pytest.approx(newey_west_tstat(arr, max_lag=0), rel=1e-12)


def test_factor_evaluation_input_and_mode_guards():
    market = _monotonic_trend_market(120)
    with pytest.raises(ValueError, match='cost_bps'):
        run_factor_evaluation(market, [{'key': 'ewmac', 'weight': 1.0}], mode='ts', cost_bps=-5.0)
    with pytest.raises(ValueError, match='rebalance_days'):
        run_factor_evaluation(market, [{'key': 'ewmac', 'weight': 1.0}], mode='ts', rebalance_days=0)
    with pytest.raises(ValueError, match='buffer'):
        run_factor_evaluation(market, [{'key': 'ewmac', 'weight': 1.0}], mode='ts', buffer=0.8)
    with pytest.raises(ValueError, match='mode'):
        run_factor_evaluation(market, [{'key': 'vol_compression', 'weight': 1.0}], mode='ts')
    with pytest.raises(ValueError, match='Cross-sectional preprocess'):
        run_factor_evaluation(market, [{'key': 'ewmac', 'weight': 1.0}], mode='ts', preprocess='rank')

    single = build_market({'SA': market.products['SA']}, market.n_bars, start='2024-01-01')
    with pytest.raises(ValueError, match='at least 2 symbols'):
        run_factor_evaluation(single, [{'key': 'ewmac', 'weight': 1.0}], mode='cs')


def test_ts_composite_fdm_rescales_weakly_correlated_factors_causally():
    """Combining weakly correlated TS forecasts must apply a causal diversification
    multiplier so average |signal| stays near ~1.0 instead of shrinking as 1/sqrt(K)."""
    from core.factor_eval import _rescale_ts_composite

    rng = np.random.default_rng(7)
    # Average of 4 independent unit-avg-abs signals has avg |raw_comp| ~= 0.5
    raw_parts = [rng.choice([-1.0, 1.0], size=(3, 200)) for _ in range(4)]
    raw_comp = sum(raw_parts) / 4.0
    scaled = _rescale_ts_composite(raw_comp, preprocess='forecast', ts_window=60)

    # Strictly causal: perturbing the second half leaves the first half untouched.
    perturbed = raw_comp.copy()
    perturbed[:, 100:] *= 0.25
    scaled2 = _rescale_ts_composite(perturbed, preprocess='forecast', ts_window=60)
    np.testing.assert_allclose(scaled[:, :100], scaled2[:, :100], equal_nan=True)

    # Post-warmup avg |scaled| is restored near ~1.0 (much larger than unscaled ~0.5)
    raw_mag = float(np.mean(np.abs(raw_comp[:, 60:])))
    scaled_mag = float(np.mean(np.abs(scaled[:, 60:])))
    assert scaled_mag > raw_mag * 1.4
    assert np.nanmax(np.abs(scaled)) <= 2.0 + 1e-12


def test_newey_west_lag0_matches_ddof1_tstat_and_roll_mask_charges_roll_cost():
    from core.factor_eval import _simulate_ts_portfolio, compute_roll_mask

    sample = np.array([0.02, -0.01, 0.03, 0.01, -0.02, 0.04, 0.01, 0.02], dtype='float64')
    expected_t = float(np.mean(sample) / (np.std(sample, ddof=1) / np.sqrt(len(sample))))
    assert newey_west_tstat(sample, max_lag=0) == pytest.approx(expected_t, rel=1e-12)

    # Single symbol flat price rolling at bar 5 from SA2505 to SA2509.
    n_bars = 10
    c_a = {i: (100.0, 101.0, 99.0, 100.0, 100.0, 1000.0, 500.0) for i in range(6)}
    c_b = {i: (150.0, 151.0, 149.0, 150.0, 150.0, 2000.0, 500.0) for i in range(5, n_bars)}
    cbb = ['SA2505'] * 5 + ['SA2509'] * 5
    panel = build_panel('SA', n_bars, contracts={'SA2505': c_a, 'SA2509': c_b}, contract_by_bar=cbb)
    market = build_market({'SA': panel}, n_bars)

    rm = compute_roll_mask(market)
    assert rm.shape == (1, n_bars)
    assert np.where(rm[0])[0].tolist() == [5]

    r_oo = compute_open_to_open_returns(market)
    vol_mat = np.full((1, n_bars), 0.01, dtype='float64')
    sig = np.ones((1, n_bars), dtype='float64')
    sim = _simulate_ts_portfolio(
        sig, r_oo, vol_mat, rebalance_days=1, weighting='equal', cost_bps=10.0, buffer=0.0, roll_mask=rm,
    )
    # Bar 5 holds weight +1 across the roll -> closes 1 + opens 1 = 2x notional -> one-way to = 1.0.
    assert sim['turnover'][5] == pytest.approx(1.0)
    assert sim['net'][5] == pytest.approx(-2.0 * 10.0 * 1e-4)
    # Non-roll bar 4 holds weight +1 with zero turnover and zero cost.
    assert sim['turnover'][4] == pytest.approx(0.0)
    assert sim['net'][4] == pytest.approx(0.0)
