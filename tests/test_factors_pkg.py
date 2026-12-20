"""Registry, spec validation, and causality tests for the ``factors`` package."""

from __future__ import annotations

import numpy as np
import pytest

from core.params import resolve_space, validated_overrides
from factors import (
    discover_factors,
    format_factor_spec,
    load_registered_factor,
    parse_factor_spec,
    validate_factor_spec,
)
from factors.base import FactorContext, describe_errors, evaluate_factor_matrix
from tests.conftest import build_market, build_panel


EXPECTED_FACTORS = {
    'basis_momentum',
    'ewmac',
    'my_factor',
    'oi_inflow',
    'return_skewness',
    'term_structure_carry',
    'vol_adj_momentum',
    'vol_compression',
}


def _build_multi_contract_market(symbols=('SA', 'CF', 'FG', 'RB', 'HC'), n_bars=200):
    """Synthetic market with both near and deferred contracts so carry factors are finite."""
    products = {}
    for offset, sym in enumerate(symbols):
        rng = np.random.default_rng(100 + offset)
        t = np.arange(n_bars, dtype='float64')
        near = 100.0 * np.exp(0.001 * (offset - 2) * t + np.cumsum(rng.normal(0, 0.01, n_bars)))
        # Carry slope differs systematically across symbols
        carry_spread = 0.05 * (offset - 2)
        far = near * np.exp(-carry_spread * (4.0 / 12.0))
        oi_near = 5000.0 + 10.0 * t + rng.uniform(-100, 100, n_bars)
        oi_far = 3000.0 + rng.uniform(-50, 50, n_bars)
        vol = rng.uniform(1000, 2000, n_bars)

        weighted = {
            'open': near, 'high': near * 1.01, 'low': near * 0.99, 'close': near,
            'settle': near, 'oi': oi_near + oi_far, 'volume': vol,
            'session': np.ones(n_bars),
        }
        c_near = f'{sym}2505'
        c_far = f'{sym}2509'
        contracts = {
            c_near: {i: (near[i], near[i] * 1.01, near[i] * 0.99, near[i], near[i], oi_near[i], vol[i]) for i in range(n_bars)},
            c_far: {i: (far[i], far[i] * 1.01, far[i] * 0.99, far[i], far[i], oi_far[i], vol[i] * 0.5) for i in range(n_bars)},
        }
        products[sym] = build_panel(
            sym, n_bars, weighted=weighted, contracts=contracts,
            contract_by_bar=[c_near] * n_bars, first_bar=0,
        )
    return build_market(products, n_bars, start='2024-01-01')


def test_discover_factors_finds_all_bundled():
    found = discover_factors()
    assert EXPECTED_FACTORS.issubset(found.keys())
    for cls in found.values():
        assert describe_errors(cls) == []
        space = resolve_space(cls)
        for pkey in space:
            assert pkey in cls.params


@pytest.mark.parametrize('key', sorted(EXPECTED_FACTORS))
def test_every_builtin_factor_computes_and_is_causal(key):
    market = _build_multi_contract_market(n_bars=180)
    cls = load_registered_factor(key)
    ctx = FactorContext(market)
    mat = evaluate_factor_matrix(cls, ctx)
    assert mat.shape == (len(market.symbols), market.n_bars)
    assert np.isfinite(mat).any(), f'{key} produced all-NaN on synthetic multi-contract market'

    # Causality check: truncate market to first 130 bars and ensure bar <= 129 matches exactly
    cut = 130
    sub_products = {}
    for sym, panel in market.products.items():
        w_sub = {k: v[:cut].copy() for k, v in panel.weighted.items()}
        c_sub = {}
        for code, cs in panel.contracts.items():
            keep = cs.live_bars < cut
            c_sub[code] = {int(cs.live_bars[j]): tuple(cs.ohlcv[j]) for j in np.where(keep)[0]}
        sub_products[sym] = build_panel(
            sym, cut, weighted=w_sub, contracts=c_sub,
            contract_by_bar=list(panel.contract_by_bar[:cut]), first_bar=panel.first_bar,
        )
    sub_market = build_market(sub_products, cut, start='2024-01-01')
    mat_sub = evaluate_factor_matrix(cls, FactorContext(sub_market))
    np.testing.assert_allclose(mat[:, :cut], mat_sub, rtol=1e-10, atol=1e-12, equal_nan=True)


def test_ewmac_is_strictly_causal_during_slow_warmup():
    """Truncating inside the slow-EMA warmup (< slow) must never emit a leaky final bar."""
    full_market = _build_multi_contract_market(n_bars=80)
    cls = load_registered_factor('ewmac')
    mat_full = evaluate_factor_matrix(cls, FactorContext(full_market))
    assert np.all(np.isnan(mat_full[:, :63]))

    for cut in (20, 30, 63):
        sub_products = {}
        for sym, panel in full_market.products.items():
            w_sub = {k: v[:cut].copy() for k, v in panel.weighted.items()}
            c_sub = {}
            for code, cs in panel.contracts.items():
                keep = cs.live_bars < cut
                c_sub[code] = {int(cs.live_bars[j]): tuple(cs.ohlcv[j]) for j in np.where(keep)[0]}
            sub_products[sym] = build_panel(
                sym, cut, weighted=w_sub, contracts=c_sub,
                contract_by_bar=list(panel.contract_by_bar[:cut]), first_bar=panel.first_bar,
            )
        sub_market = build_market(sub_products, cut, start='2024-01-01')
        mat_sub = evaluate_factor_matrix(cls, FactorContext(sub_market))
        assert np.all(np.isnan(mat_sub)), f'Ewmac leaked finite warmup values at cut={cut}'
        np.testing.assert_allclose(mat_full[:, :cut], mat_sub, equal_nan=True)


def test_basis_momentum_has_zero_roll_jump_and_tracks_near_over_far_excess():
    """Rolling near/far contracts on flat prices must yield 0.0 (no seasonal carry jump)."""
    n_bars = 40
    c05 = {i: (100.0, 100.0, 100.0, 100.0, 100.0, 5000.0, 1000.0) for i in range(25)}
    c09 = {i: (95.0, 95.0, 95.0, 95.0, 95.0, 4000.0, 1000.0) for i in range(n_bars)}
    c01 = {i: (105.0, 105.0, 105.0, 105.0, 105.0, 3000.0, 1000.0) for i in range(15, n_bars)}
    cbb = ['SA2505'] * 20 + ['SA2509'] * 20
    panel = build_panel('SA', n_bars, contracts={'SA2505': c05, 'SA2509': c09, 'SA2601': c01}, contract_by_bar=cbb)
    market = build_market({'SA': panel}, n_bars, start='2025-01-01')
    cls = load_registered_factor('basis_momentum')
    flat_out = evaluate_factor_matrix(cls, FactorContext(market), {'lookback': 10, 'smooth': 1})
    np.testing.assert_allclose(flat_out[0, 10:], 0.0, atol=1e-12)

    # When near rises 1%/bar while far stays flat across the same roll, trailing 10d excess is +0.10.
    c05_r = {i: (100.0 * np.exp(0.01 * i),) * 5 + (5000.0, 1000.0) for i in range(25)}
    c09_r = {i: (95.0 * (np.exp(0.01 * (i - 19)) if i >= 20 else 1.0),) * 5 + (4000.0, 1000.0) for i in range(n_bars)}
    c01_r = {i: (105.0,) * 5 + (3000.0, 1000.0) for i in range(15, n_bars)}
    panel_r = build_panel('SA', n_bars, contracts={'SA2505': c05_r, 'SA2509': c09_r, 'SA2601': c01_r}, contract_by_bar=cbb)
    market_r = build_market({'SA': panel_r}, n_bars, start='2025-01-01')
    trend_out = evaluate_factor_matrix(cls, FactorContext(market_r), {'lookback': 10, 'smooth': 1})
    np.testing.assert_allclose(trend_out[0, 10:], 0.10, atol=1e-12)


def test_factor_spec_parsing_and_validation():
    items = parse_factor_spec('vol_adj_momentum:1.5, term_structure_carry:-0.5')
    assert items == [
        {'key': 'vol_adj_momentum', 'weight': 1.5, 'params': {}},
        {'key': 'term_structure_carry', 'weight': -0.5, 'params': {}},
    ]
    validated = validate_factor_spec(items)
    assert len(validated) == 2

    formatted = format_factor_spec([{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 8, 'slow': 32}}])
    reparsed = validate_factor_spec(formatted)
    assert reparsed == [{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 8, 'slow': 32}}]

    # Security: HTTP-safe validation refuses out-of-tree module:Class and invalid params
    with pytest.raises(ValueError, match='Invalid weight'):
        validate_factor_spec('os:system')
    with pytest.raises(ValueError, match='Unknown factor'):
        validate_factor_spec([{'key': 'os:system', 'weight': 1.0}])
    with pytest.raises(ValueError, match='violate'):
        validate_factor_spec([{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 64, 'slow': 16}}])
    with pytest.raises(ValueError, match='outside its declared range'):
        validated_overrides(load_registered_factor('ewmac'), {'fast': 9999})
