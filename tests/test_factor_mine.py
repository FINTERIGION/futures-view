"""Tests for ``core.factor_mine``: embargo splits, template/GP/hybrid mining, early stop."""

from __future__ import annotations

import numpy as np
import pytest

from core.factor_mine import (
    MineConfig,
    _is_dimensionally_sound,
    _is_structurally_clean,
    build_time_splits,
    evaluate_single_expression,
    run_factor_mining,
)
from core.factor_expr import parse_expr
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


def test_dimensional_soundness_rejects_nonstationary_price_or_oi_levels():
    # Valid dimensionless formulas
    assert _is_dimensionally_sound(parse_expr('ts_returns(close, 20)'))
    assert _is_dimensionally_sound(parse_expr('div(close - ts_sma(close, 20), ts_std(close, 20))'))
    assert _is_dimensionally_sound(parse_expr('div(ts_ema(close, 10) - ts_ema(close, 40), ts_std(ret1, 20) * close)'))
    assert _is_dimensionally_sound(parse_expr('ts_zscore(oi, 60)'))
    assert _is_dimensionally_sound(parse_expr('ts_ir(basis_ret, 60)'))
    assert _is_dimensionally_sound(parse_expr('ts_ema(ts_resid(vwap_wedge, ret1, 40), 40)'))

    # Invalid non-stationary or cross-dimension formulas
    assert not _is_dimensionally_sound(parse_expr('ts_delay(ts_skew(close, 120), 40)'))
    assert not _is_dimensionally_sound(parse_expr('cs_rank(close)', mode='cs'))
    assert not _is_dimensionally_sound(parse_expr('ts_sma(oi, 20)'))
    assert not _is_dimensionally_sound(parse_expr('close + carry'))
    assert not _is_dimensionally_sound(parse_expr('ts_slope(close, 20)'))


def test_degenerate_constant_cross_section_rejected_not_spurious_high_icir():
    market = _monotonic_trend_market(220)
    sp = build_time_splits(market.dates, horizon=5)
    from core.factor_mine import FastFitnessEvaluator

    ev = FastFitnessEvaluator(market, MineConfig(mode='cs', horizon=5), sp)
    # Near-constant panel (+1 everywhere except 2 bars with variation) must not get spurious ICIR
    deg = np.ones((len(market.symbols), market.n_bars), dtype='float64')
    deg[0, 20] = 0.0
    deg[0, 25] = 0.0
    m = ev.segment_metrics(deg, sp.train_start, sp.train_end)
    assert m['rank_icir'] is None


def test_structural_hygiene_rejects_bloat_tautologies_bad_log_domain_and_excess_lookback():
    # Valid formulas
    assert _is_structurally_clean(parse_expr('ts_returns(close, 20)'), max_lookback=60)
    assert _is_structurally_clean(parse_expr('ts_corr(ret1, vol_oi_ratio, 90)'), max_lookback=120)
    assert _is_structurally_clean(parse_expr('ts_ema(ts_resid(vwap_wedge, ret1, 60), 60)'), max_lookback=180)

    # Tautologies
    assert not _is_structurally_clean(parse_expr('carry - carry'))
    assert not _is_structurally_clean(parse_expr('ts_corr(ret1, ret1, 20)'))
    assert not _is_structurally_clean(parse_expr('ts_resid(ret1, ret1, 20)'))

    # Redundant self-nesting bloat
    assert not _is_structurally_clean(parse_expr('ts_sma(ts_sma(ret1, 20), 40)'))
    assert not _is_structurally_clean(parse_expr('cs_rank(cs_rank(carry))', mode='cs'))
    assert not _is_structurally_clean(parse_expr('abs(abs(ret1))'))

    # Invalid signed domain for log ts_returns
    assert not _is_structurally_clean(parse_expr('ts_returns(ret1, 20)'))
    assert not _is_structurally_clean(parse_expr('ts_returns(carry, 20)'))

    # Excessive cumulative lookback budget
    deep = parse_expr('ts_ir(ts_zscore(ts_ir(carry, 180), 120), 180)')
    assert not _is_structurally_clean(deep, max_lookback=260)


def test_walk_forward_direction_freezes_strictly_on_first_fold_without_val_leakage():
    market = _monotonic_trend_market(320)
    # Build a signal that is NEGATIVE on Fold 1 Train, then flips strongly POSITIVE on Fold 1+2 Val
    # (which lie inside [0 : split.train_end] = [0 : folds[-1].train_end]).
    # Direction MUST freeze strictly on folds[0] -> direction == -1, never leaking Fold 1/2 Val!
    sp = build_time_splits(market.dates, horizon=5, split_mode='walk_forward')
    from core.factor_mine import FastFitnessEvaluator

    ev = FastFitnessEvaluator(market, MineConfig(mode='cs', horizon=5, split_mode='walk_forward'), sp)
    f0 = sp.folds[0]
    n_syms, n_bars = len(market.symbols), market.n_bars
    base = np.broadcast_to(np.arange(n_syms, dtype='float64')[:, None], (n_syms, n_bars)).copy()
    # On _monotonic_trend_market, symbol 0 has the highest drift (descending by index),
    # so +base gives -1.0 IC and -base gives +1.0 IC.
    # Make Fold 1 Train strictly negative (+base) and all subsequent bars strongly positive (-base).
    sig = -base.copy()
    sig[:, :f0.train_end] = base[:, :f0.train_end]

    # Inject this synthetic panel into eval_ctx cache via a simple feature expression check
    node = parse_expr('ret1', mode='cs')
    ev.eval_ctx._feature_cache['ret1'] = sig

    # Verify Fold 1 Train IC is negative while full expanding train [0:sp.train_end] would be positive!
    m_f0 = ev.segment_metrics(ev._preprocess(sig), f0.train_start, f0.train_end)
    m_all_tr = ev.segment_metrics(ev._preprocess(sig), sp.train_start, sp.train_end)
    assert m_f0['rank_ic_mean'] < -0.5
    assert m_all_tr['rank_ic_mean'] > 0.2

    # In evaluate_single_expression (via FastFitnessEvaluator): direction must freeze on f0 -> -1!
    ev.eval_ctx._feature_cache['ret1'] = sig
    # Also verify full_candidate_audit populates per-fold val_folds in walk_forward mode
    cand = {
        'node': node,
        'expr': 'ret1',
        'canonical': 'ret1',
        'direction': -1,
        'stats': {'nodes': 1, 'depth': 1, 'max_lookback': 1, 'features': ['ret1'], 'ops': []},
        'signal': -ev._preprocess(sig),
    }
    audit = ev.full_candidate_audit(cand, cand_id='wf1', rank=1, source='gp')
    assert len(audit['val_folds']) == len(sp.folds)
    # Direction frozen strictly on f0 gives negative Val IC across all 3 folds (no cheating from Val!)
    assert audit['val']['rank_ic_mean'] < 0.0
    # And score_candidate rejects it because flipped-sign factor fails expanding train consistency
    assert ev.score_candidate(node) is None


def test_mining_pvalue_is_one_sided_so_inverted_oos_never_passes_fdr():
    from core.factor_mine import _bh_fdr, _tstat_to_pvalue

    p_pos = _tstat_to_pvalue(3.5)
    p_zero = _tstat_to_pvalue(0.0)
    p_neg = _tstat_to_pvalue(-3.5)
    assert p_pos is not None and p_pos < 0.001
    assert p_zero == pytest.approx(0.5)
    assert p_neg is not None and p_neg > 0.999

    qs = _bh_fdr([p_pos, p_neg], total_hypotheses=2)
    assert qs[0] is not None and qs[0] < 0.05
    assert qs[1] is not None and qs[1] > 0.99
