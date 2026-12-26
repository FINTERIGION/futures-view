"""Unit and strict-causality tests for ``core.factor_ops``."""

from __future__ import annotations

import numpy as np
import pytest

from core.factor_ops import (
    cs_demean,
    cs_rank_1d,
    cs_winsorize,
    cs_zscore,
    preprocess_factor,
    op_tanh,
    ts_corr,
    ts_cov,
    ts_decay_linear,
    ts_ema,
    ts_ewma_vol,
    ts_forecast_scale,
    ts_ir,
    ts_rank_pct,
    ts_resid,
    ts_returns,
    ts_skew,
    ts_slope,
    ts_sma,
    ts_std,
    ts_zscore,
)


def _assert_causal(fn, mat, cut=60):
    """Mutating bars > cut must never alter outputs at bars <= cut."""
    base = fn(mat)
    perturbed = mat.copy()
    perturbed[:, cut + 1:] = perturbed[:, cut + 1:] * 3.7 + 19.3
    after = fn(perturbed)
    np.testing.assert_allclose(base[:, :cut + 1], after[:, :cut + 1], equal_nan=True)


def test_ts_operators_are_strictly_causal():
    rng = np.random.default_rng(42)
    prices = 100.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, (4, 150)), axis=1))
    rets = ts_returns(prices, 1, log=True)

    _assert_causal(lambda m: ts_returns(m, 10, log=True), prices)
    _assert_causal(lambda m: ts_sma(m, 20), prices)
    _assert_causal(lambda m: ts_ema(m, 15), prices)
    _assert_causal(lambda m: ts_std(m, 20), prices)
    _assert_causal(lambda m: ts_ewma_vol(m, span=20, annualize=False), rets)
    _assert_causal(lambda m: ts_zscore(m, window=30), prices)
    _assert_causal(lambda m: ts_rank_pct(m, window=40), prices)
    _assert_causal(lambda m: ts_skew(m, window=30), rets)
    _assert_causal(lambda m: ts_forecast_scale(m, window=60, min_periods=15), rets)


def test_cs_rank_handles_ties_and_nans():
    vals = np.array([10.0, np.nan, 20.0, 20.0, 30.0])
    r = cs_rank_1d(vals, center=False)
    assert np.isnan(r[1])
    np.testing.assert_allclose(r[[0, 2, 3, 4]], [0.0, 0.5, 0.5, 1.0])

    rc = cs_rank_1d(vals, center=True)
    np.testing.assert_allclose(rc[[0, 2, 3, 4]], [-1.0, 0.0, 0.0, 1.0])


def test_cs_winsorize_and_zscore_and_demean():
    mat = np.array([
        [1.0, 1.0],
        [2.0, 2.0],
        [3.0, 3.0],
        [4.0, 4.0],
        [1000.0, np.nan],
    ])
    w = cs_winsorize(mat, method='mad', k=3.0)
    assert w[4, 0] < 50.0
    assert np.isnan(w[4, 1])

    z = cs_zscore(mat, winsorize_k=3.0, clip=3.0)
    assert np.isclose(np.nanmean(z[:, 1]), 0.0, atol=1e-12)
    assert np.isclose(np.nanstd(z[:, 1]), 1.0, atol=1e-12)

    dm = cs_demean(mat)
    assert np.isclose(np.nanmean(dm[:, 0]), 0.0, atol=1e-12)


def test_preprocess_factor_modes():
    rng = np.random.default_rng(7)
    mat = rng.normal(0.0, 1.0, (6, 120))
    cs_out = preprocess_factor(mat, mode='cs', method='auto')
    assert np.nanmin(cs_out) >= -1.0 - 1e-12
    assert np.nanmax(cs_out) <= 1.0 + 1e-12

    ts_out = preprocess_factor(mat, mode='ts', method='auto', ts_window=20)
    assert np.nanmin(ts_out) >= -2.0 - 1e-12
    assert np.nanmax(ts_out) <= 2.0 + 1e-12

    with pytest.raises(ValueError, match='Unsupported preprocess'):
        preprocess_factor(mat, mode='cs', method='bogus')
    with pytest.raises(ValueError, match='Cross-sectional preprocess'):
        preprocess_factor(mat, mode='ts', method='rank')
    with pytest.raises(ValueError, match='Cross-sectional preprocess'):
        preprocess_factor(mat, mode='ts', method='zscore')


def test_ts_skew_honors_min_periods_warmup_and_causality():
    rng = np.random.default_rng(123)
    rets = rng.normal(0.0, 0.02, (2, 50))
    # Window exceeds series length (60 > 50), but min_periods=15 should emit bars 14..49.
    sk = ts_skew(rets, window=60, min_periods=15)
    assert np.all(np.isnan(sk[:, :14]))
    assert np.all(np.isfinite(sk[:, 14:]))
    _assert_causal(lambda m: ts_skew(m, window=60, min_periods=15), rets, cut=30)


def test_ts_returns_bridges_internal_dark_bar_causally():
    prices = np.array([[100.0, 102.0, np.nan, 110.0, 112.0]], dtype='float64')
    r1 = ts_returns(prices, 1, log=True)
    assert np.isnan(r1[0, 0])
    assert r1[0, 1] == pytest.approx(np.log(102.0 / 100.0))
    assert np.isnan(r1[0, 2])
    # Recovery bar captures full move from last valid print (102 -> 110) without dropping it.
    assert r1[0, 3] == pytest.approx(np.log(110.0 / 102.0))
    assert r1[0, 4] == pytest.approx(np.log(112.0 / 110.0))
    # Leading unlisted NaNs stay NaN until after listing + periods.
    listed_late = np.array([[np.nan, np.nan, 100.0, 105.0]], dtype='float64')
    r_late = ts_returns(listed_late, 1, log=True)
    assert np.all(np.isnan(r_late[0, :3]))
    assert r_late[0, 3] == pytest.approx(np.log(105.0 / 100.0))


def test_ts_forecast_scale_preserves_neutral_zero_zone_without_diluting_scale():
    # Ternary signal {-1, 0, +1} with 75% flat (0.0) bars; active bars should stay +/-1.0
    # and long runs of 0.0 after warmup must stay 0.0 (never turning into NaN).
    sig = np.zeros((2, 160), dtype='float64')
    sig[0, 10:15] = 1.0
    sig[0, 40:45] = -1.0
    sig[0, 130:135] = 1.0
    sig[1, 20:25] = 2.0
    sig[1, 100:105] = -2.0

    scaled = ts_forecast_scale(sig, window=40, min_periods=10, cap=2.0)
    # Warmup bars (< min_periods) remain NaN
    assert np.all(np.isnan(scaled[:, :9]))
    # Long consecutive 0.0 stretch after warmup stays 0.0
    np.testing.assert_allclose(scaled[0, 50:130], 0.0, atol=1e-12)
    # Active bars keep unit active scale instead of blowing up to cap=2.0
    np.testing.assert_allclose(scaled[0, 40:45], -1.0, atol=1e-12)
    np.testing.assert_allclose(scaled[0, 130:135], 1.0, atol=1e-12)
    np.testing.assert_allclose(scaled[1, 100:105], -1.0, atol=1e-12)

    # Strict causality still holds with sparse/neutral signals
    _assert_causal(lambda m: ts_forecast_scale(m, window=40, min_periods=10, cap=2.0), sig, cut=70)


def test_ts_ir_ts_resid_and_op_tanh_causality_and_orthogonality():
    rng = np.random.default_rng(2026)
    x = rng.normal(0.0, 0.02, (4, 140))
    # y has a persistent positive drift alpha=0.004 plus linear beta=1.8 * x + idiosyncratic noise
    y = 0.004 + 1.8 * x + rng.normal(0.0, 0.005, (4, 140))
    x[1, 30] = np.nan
    y[1, 30] = np.nan

    _assert_causal(lambda m: ts_ir(m, window=30, min_periods=10), y, cut=65)
    _assert_causal(lambda m: ts_resid(m, x, window=40, min_periods=15), y, cut=65)
    _assert_causal(op_tanh, y * 50.0, cut=65)

    res = ts_resid(y, x, window=40, min_periods=15)
    # Orthogonalized residual must preserve positive alpha drift (~0.004) while stripping x
    valid_slice = res[0, 45:]
    assert np.nanmean(valid_slice) == pytest.approx(0.004, abs=0.002)
    # Scale invariance: scaling x by 100x must produce identical residual
    res_scaled = ts_resid(y, x * 100.0, window=40, min_periods=15)
    np.testing.assert_allclose(res, res_scaled, equal_nan=True, atol=1e-11)

    th = op_tanh(np.array([[-100.0, 0.0, 100.0, np.nan]]))
    assert th[0, 0] == pytest.approx(-1.0)
    assert th[0, 1] == pytest.approx(0.0)
    assert th[0, 2] == pytest.approx(1.0)
    assert np.isnan(th[0, 3])


def test_o_n_prefix_ops_match_naive_reference_with_nans_and_large_offsets():
    rng = np.random.default_rng(314)
    # Large price-like offset (1e6 + small noise) tests causal-anchor numerical stability.
    a = 1e6 + rng.normal(0.0, 0.5, (3, 90))
    b = -5e5 + 0.6 * (a - 1e6) + rng.normal(0.0, 0.4, (3, 90))
    a[0, [5, 19, 44]] = np.nan
    b[0, [5, 22, 44]] = np.nan
    a[1, :8] = np.nan
    b[1, :8] = np.nan

    w = 20
    req = 8
    std_fast = ts_std(a, w, min_periods=req)
    cov_fast = ts_cov(a, b, w, min_periods=req)
    corr_fast = ts_corr(a, b, w, min_periods=req)
    slope_fast = ts_slope(a, w, min_periods=req)
    decay_fast = ts_decay_linear(a, w, min_periods=req)

    # Naive exact reference over each window
    for s in range(3):
        for t in range(90):
            lo = max(0, t - w + 1)
            sa = a[s, lo:t + 1]
            sb = b[s, lo:t + 1]
            va = np.isfinite(sa)
            if np.isfinite(a[s, t]) and va.sum() >= req:
                assert std_fast[s, t] == pytest.approx(float(np.std(sa[va], ddof=1)), rel=1e-7, abs=1e-7)
                idx = np.arange(len(sa), dtype='float64')[va]
                xm, ym = idx.mean(), sa[va].mean()
                ref_slope = float(np.dot(idx - xm, sa[va] - ym) / np.dot(idx - xm, idx - xm))
                assert slope_fast[s, t] == pytest.approx(ref_slope, rel=1e-7, abs=1e-7)
                wt = np.arange(1, len(sa) + 1, dtype='float64')[va]
                ref_decay = float(np.dot(wt, sa[va]) / wt.sum())
                assert decay_fast[s, t] == pytest.approx(ref_decay, rel=1e-9, abs=1e-7)
            else:
                assert np.isnan(std_fast[s, t])
                assert np.isnan(slope_fast[s, t])
                assert np.isnan(decay_fast[s, t])

            vg = np.isfinite(sa) & np.isfinite(sb)
            if np.isfinite(a[s, t]) and np.isfinite(b[s, t]) and vg.sum() >= req:
                aa, bb = sa[vg], sb[vg]
                ref_cov = float(np.cov(aa, bb, ddof=1)[0, 1])
                ref_corr = float(np.corrcoef(aa, bb)[0, 1])
                assert cov_fast[s, t] == pytest.approx(ref_cov, rel=1e-7, abs=1e-7)
                assert corr_fast[s, t] == pytest.approx(ref_corr, rel=1e-7, abs=1e-7)
            else:
                assert np.isnan(cov_fast[s, t])
                assert np.isnan(corr_fast[s, t])

    # Strict causality under future perturbation
    _assert_causal(lambda m: ts_std(m, w, min_periods=req), a, cut=45)
    _assert_causal(lambda m: ts_cov(m, b, w, min_periods=req), a, cut=45)
    _assert_causal(lambda m: ts_corr(m, b, w, min_periods=req), a, cut=45)
    _assert_causal(lambda m: ts_slope(m, w, min_periods=req), a, cut=45)
    _assert_causal(lambda m: ts_decay_linear(m, w, min_periods=req), a, cut=45)
