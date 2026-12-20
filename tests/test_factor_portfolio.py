"""Tests for SetupContext.factor() bridge and FactorPortfolioStrategy."""

from __future__ import annotations

import numpy as np
import pytest

from core.backtest import run_single_backtest
from core.params import Str, validated_overrides
from strategies import Strategy, load_registered_strategy
from strategies.factor_portfolio import FactorPortfolioStrategy
from tests.test_factor_eval import _monotonic_trend_market


def test_setup_context_factor_bridge_matches_direct_factor():
    market = _monotonic_trend_market(120)
    captured = {}

    class _CheckStrategy(Strategy):
        def setup(self, ctx):
            captured['mat'] = ctx.factor('vol_adj_momentum', lookback=15, skip=0, vol_window=10)
            captured['sa'] = ctx.factor_for('vol_adj_momentum', 'SA', lookback=15, skip=0, vol_window=10)

        def on_bar(self, ctx):
            pass

    run_single_backtest(market, _CheckStrategy, {}, cash=200_000.0)
    assert captured['mat'].shape == (6, 120)
    np.testing.assert_allclose(captured['mat'][0], captured['sa'], equal_nan=True)
    assert np.isfinite(captured['sa']).any()


@pytest.mark.parametrize('mode', ['cs', 'ts'])
def test_factor_portfolio_strategy_executes_and_respects_margin(mode):
    market = _monotonic_trend_market(140)
    cls = load_registered_strategy('factor_portfolio')
    assert cls is FactorPortfolioStrategy

    params = validated_overrides(cls, {
        'factor_spec': '[{"key":"vol_adj_momentum","weight":1,"params":{"lookback":20,"skip":0,"vol_window":10}},'
                       '{"key":"term_structure_carry","weight":1,"params":{"smooth":3}}]',
        'mode': mode,
        'rebalance_days': 5,
        'top_pct': 0.34,
        'target_vol': 0.20,
        'turnover_buffer': 0.10,
        'max_gross_margin': 0.65,
        'max_slot_margin': 0.25,
        'min_universe': 4,
    })
    out = run_single_backtest(market, cls, params, cash=500_000.0)
    res = out['result']
    assert not res['blown_up']
    assert len(res['signal_log']) > 0
    assert res['liquidation_count'] == 0
    # In this deterministic trending market, momentum+carry should be profitable
    assert out['metrics']['final_equity'] > 500_000.0


def test_factor_portfolio_rejects_invalid_factor_spec():
    with pytest.raises(ValueError, match='violate'):
        validated_overrides(FactorPortfolioStrategy, {'factor_spec': 'not_a_real_factor'})
    with pytest.raises(ValueError, match='empty'):
        validated_overrides(FactorPortfolioStrategy, {'factor_spec': '   '})
    # Mode-incompatible factor (vol_compression is CS-only) & CS preprocess in TS mode are refused
    with pytest.raises(ValueError, match='violate'):
        validated_overrides(FactorPortfolioStrategy, {'factor_spec': 'vol_compression', 'mode': 'ts'})
    with pytest.raises(ValueError, match='violate'):
        validated_overrides(FactorPortfolioStrategy, {'factor_spec': 'ewmac', 'mode': 'ts', 'preprocess': 'rank'})
    assert isinstance(FactorPortfolioStrategy.space['factor_spec'], Str)


def test_factor_portfolio_inv_vol_sizing_uses_single_vol_divisor_and_ts_ready_count():
    """Verify CS inv_vol scales notional as 1/vol (not 1/vol^2) and TS scales by sqrt(n_ready)."""
    class _StubCtx:
        i = 0
        equity = 1_000_000.0

        def position(self, _sym):
            return 0

    ctx = _StubCtx()

    # CS + inv_vol: vol(A)=10%, vol(B)=30% -> target notional ratio must be 3:1 (equal risk).
    strat_cs = FactorPortfolioStrategy(
        mode='cs', weighting='inv_vol', target_vol=0.15, top_pct=0.5, min_universe=4, max_slot_margin=0.50,
    )
    strat_cs._sym_idx = {'A': 0, 'B': 1, 'C': 2, 'D': 3}
    strat_cs._signal = np.array([[2.0], [1.5], [-1.5], [-2.0]])
    strat_cs._ann_vol = np.array([[0.10], [0.30], [0.10], [0.30]])
    strat_cs._real_close = np.array([[100.0], [100.0], [100.0], [100.0]])
    strat_cs._mult = {'A': 1.0, 'B': 1.0, 'C': 1.0, 'D': 1.0}
    strat_cs._mrate = {'A': 0.1, 'B': 0.1, 'C': 0.1, 'D': 0.1}
    weights_cs, n_scale_cs = strat_cs._compute_target_weights(ctx, ['A', 'B', 'C', 'D'])
    lots_a, _ = strat_cs._raw_lots_for(ctx, 'A', weights_cs['A'], n_scale_cs)
    lots_b, _ = strat_cs._raw_lots_for(ctx, 'B', weights_cs['B'], n_scale_cs)
    assert lots_a == 7500
    assert lots_b == 2500
    assert lots_a / lots_b == pytest.approx(3.0)

    # TS + inv_vol with deadzone: 1 active out of 16 ready symbols gets 1/sqrt(16)=1/4 vol budget.
    syms = [f'S{k}' for k in range(16)]
    strat_ts = FactorPortfolioStrategy(
        mode='ts', weighting='inv_vol', target_vol=0.15, ts_threshold=0.8, max_slot_margin=0.50,
    )
    strat_ts._sym_idx = {s: k for k, s in enumerate(syms)}
    sig = np.zeros((16, 1))
    sig[0, 0] = 1.0
    strat_ts._signal = sig
    strat_ts._ann_vol = np.full((16, 1), 0.20)
    strat_ts._real_close = np.full((16, 1), 100.0)
    strat_ts._mult = {s: 1.0 for s in syms}
    strat_ts._mrate = {s: 0.1 for s in syms}
    weights_ts, n_scale_ts = strat_ts._compute_target_weights(ctx, syms)
    assert n_scale_ts == 16
    lots_0, _ = strat_ts._raw_lots_for(ctx, 'S0', weights_ts['S0'], n_scale_ts)
    assert lots_0 == 1875
