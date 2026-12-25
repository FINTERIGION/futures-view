"""Tests for ``core.factor_mine``: embargo splits, template/GP/hybrid mining, early stop."""

from __future__ import annotations

import numpy as np
import pytest

from core.factor_mine import (
    MineConfig,
    build_time_splits,
    evaluate_single_expression,
    run_factor_mining,
)
from tests.test_factor_eval import _monotonic_trend_market


def test_build_time_splits_enforces_embargo_and_walk_forward():
    dates = np.arange('2020-01-01', '2021-06-01', dtype='datetime64[D]')
    sp = build_time_splits(dates, horizon=5, split_mode='holdout', train_ratio=0.60, val_ratio=0.20)
    assert sp.embargo == 6
    # Train last bar's forward return ends at train_end + horizon, strictly before val_start
    assert sp.val_start >= sp.train_end + sp.embargo
    assert sp.oos_start >= sp.val_end + sp.embargo
    assert sp.oos_end == len(dates)

    # Walk-Forward 3 folds + final OOS
    wf = build_time_splits(dates, horizon=5, split_mode='walk_forward', train_ratio=0.60, val_ratio=0.20)
    assert len(wf.folds) == 3
    for fold in wf.folds:
        assert fold.val_start >= fold.train_end + wf.embargo
    assert wf.oos_start >= wf.folds[-1].val_end + wf.embargo

    # Too short fails clearly
    with pytest.raises(ValueError, match='Insufficient bars'):
        build_time_splits(dates[:40], horizon=5)


def test_template_mining_discovers_strong_signal_and_checks_redundancy():
    market = _monotonic_trend_market(220)
    cfg = MineConfig(
        mode='cs',
        method='template',
        horizon=5,
        rebalance_days=5,
        windows=(5, 10, 20),
        exclude_library_redundant=False,
        top_k=10,
    )
    out = run_factor_mining(market, cfg)
    summary = out['summary']
    report = out['report']
    assert summary['candidates_count'] >= 1
    assert summary['passed_count'] >= 1
    assert summary['best_oos_icir'] is not None and summary['best_oos_icir'] > 0.5
    assert report['pool_composite']['n_factors'] >= 1
    assert len(report['pool_composite']['equity']) == market.n_bars

    top = report['candidates'][0]
    assert top['oos']['rank_ic_mean'] > 0.5
    assert top['explanation_zh']
    assert top['explanation_en']
    assert top['ast']['kind'] in ('op', 'feature')
    assert top['fdr_q'] is not None


def test_gp_and_hybrid_deterministic_and_supports_ts_mode():
    market = _monotonic_trend_market(220)
    cfg = MineConfig(
        mode='ts',
        method='hybrid',
        horizon=5,
        rebalance_days=5,
        windows=(5, 10, 20),
        population_size=24,
        generations=3,
        seed=7,
        exclude_library_redundant=False,
        top_k=6,
    )
    out1 = run_factor_mining(market, cfg)
    out2 = run_factor_mining(market, cfg)

    exprs1 = [c['expr'] for c in out1['report']['candidates']]
    exprs2 = [c['expr'] for c in out2['report']['candidates']]
    assert exprs1 == exprs2
    assert len(out1['report']['evolution']) >= 2
    assert out1['summary']['cache_hit_rate'] > 0.0
    # TS mode must never emit cs_* operators
    for e in exprs1:
        assert 'cs_' not in e


def test_gp_graceful_early_stop_preserves_partial_pool():
    market = _monotonic_trend_market(220)
    state = {'cancel': False}

    def on_progress(_pct, _msg, snap):
        if snap and snap.get('gen', 0) >= 2:
            state['cancel'] = True

    cfg = MineConfig(
        mode='cs',
        method='gp',
        horizon=5,
        windows=(5, 10, 20),
        population_size=24,
        generations=10,
        seed=11,
        exclude_library_redundant=False,
        top_k=5,
    )
    out = run_factor_mining(
        market,
        cfg,
        progress_cb=on_progress,
        cancel_check=lambda: state['cancel'],
    )
    assert out['summary']['early_stopped'] is True
    assert len(out['report']['evolution']) == 2
    assert out['summary']['candidates_count'] >= 1


def test_evaluate_single_expression_with_preview_series():
    market = _monotonic_trend_market(200)
    res = evaluate_single_expression(
        market,
        'cs_rank(ts_returns(close, 10))',
        mode='cs',
        horizon=5,
        preview_symbol='SA',
    )
    assert res['candidate']['oos']['rank_ic_mean'] > 0.5
    ps = res['preview_series']
    assert ps['symbol'] == 'SA'
    assert len(ps['dates']) == market.n_bars
    assert len(ps['signal']) == market.n_bars
    assert any(v is not None for v in ps['signal'])
