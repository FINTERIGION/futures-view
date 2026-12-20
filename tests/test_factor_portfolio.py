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
    assert isinstance(FactorPortfolioStrategy.space['factor_spec'], Str)
