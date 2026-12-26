"""Unit tests for ``core.factor_expr`` and newly added causal ``core.factor_ops``."""

from __future__ import annotations

import types
import numpy as np
import pytest

from core.factor_expr import (
    ExprError,
    ExprEvalContext,
    canonical_expr,
    evaluate_expr,
    explain_expr,
    expr_stats,
    format_expr,
    generate_factor_code,
    key_to_class_name,
    mining_metadata,
    parse_expr,
    subtree_jaccard,
    validate_export_key,
)
from core.factor_ops import (
    op_abs,
    op_neg,
    op_safe_div,
    op_sign,
    op_signed_log,
    op_signed_power,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_decay_linear,
    ts_delay,
    ts_delta,
    ts_max,
    ts_min,
    ts_returns,
    ts_slope,
)
from core.registry import snake_name
from factors.base import Factor, FactorContext, evaluate_factor_matrix
from tests.test_factor_eval import _monotonic_trend_market


def _assert_causal(fn, mat, cut=60):
    base = fn(mat)
    perturbed = mat.copy()
    perturbed[:, cut + 1:] = perturbed[:, cut + 1:] * 2.9 + 13.7
    after = fn(perturbed)
    np.testing.assert_allclose(base[:, :cut + 1], after[:, :cut + 1], equal_nan=True)


def test_new_ts_operators_strictly_causal_and_finite():
    rng = np.random.default_rng(101)
    prices = 100.0 * np.exp(np.cumsum(rng.normal(0.0004, 0.014, (5, 140)), axis=1))
    other = 5000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, (5, 140)), axis=1))
    # Inject a few dark NaNs to ensure NaN-safety
    prices[1, 35] = np.nan
    other[1, 35] = np.nan

    _assert_causal(lambda m: ts_delay(m, 5), prices)
    _assert_causal(lambda m: ts_delta(m, 5), prices)
    _assert_causal(lambda m: ts_min(m, 15, min_periods=5), prices)
    _assert_causal(lambda m: ts_max(m, 15, min_periods=5), prices)
    _assert_causal(lambda m: ts_argmax(m, 15, min_periods=5), prices)
    _assert_causal(lambda m: ts_argmin(m, 15, min_periods=5), prices)
    _assert_causal(lambda m: ts_slope(m, 15, min_periods=5), prices)
    _assert_causal(lambda m: ts_decay_linear(m, 15, min_periods=5), prices)
    _assert_causal(lambda m: ts_corr(m, other, 20, min_periods=8), prices)
    _assert_causal(lambda m: ts_cov(m, other, 20, min_periods=8), prices)

    # Check value bounds
    amx = ts_argmax(prices, 10)
    assert np.nanmin(amx) >= 0.0 - 1e-12
    assert np.nanmax(amx) <= 1.0 + 1e-12
    c = ts_corr(ts_returns(prices, 1), ts_returns(other, 1), 20)
    assert np.nanmin(c) >= -1.0 - 1e-12
    assert np.nanmax(c) <= 1.0 + 1e-12

    # Safe math ops handle zero/neg/inf
    zeros = np.zeros_like(prices)
    assert np.all(np.isnan(op_safe_div(prices, zeros)))
    sl = op_signed_log(np.array([[-10.0, 0.0, 10.0]]))
    assert sl[0, 0] == pytest.approx(-sl[0, 2])
    sp = op_signed_power(np.array([[-4.0, 0.0, 4.0]]), 0.5)
    np.testing.assert_allclose(sp[0], [-2.0, 0.0, 2.0])
    assert op_abs(np.array([-3.0]))[0] == 3.0
    assert op_neg(np.array([3.0]))[0] == -3.0
    assert op_sign(np.array([-3.0, 0.0, 3.0])).tolist() == [-1.0, 0.0, 1.0]


def test_parse_canonical_and_type_validation():
    n1 = parse_expr('cs_rank(ts_zscore(carry, 60)) - cs_rank(ts_returns(close, 20))', mode='cs')
    assert 'cs_rank' in format_expr(n1)
    st = expr_stats(n1)
    assert st['features'] == ['carry', 'close']
    assert st['max_lookback'] == 60

    # Commutative canonicalization
    a = parse_expr('carry + ret1')
    b = parse_expr('ret1 + carry')
    assert canonical_expr(a) == canonical_expr(b)
    assert subtree_jaccard(a, b) == pytest.approx(1.0)

    # Type errors: panel passed as window
    with pytest.raises(ExprError) as ei:
        parse_expr('ts_sma(close, volume)')
    assert ei.value.kind == 'type'

    # Window out of range
    with pytest.raises(ExprError) as ei2:
        parse_expr('ts_std(close, 1)')
    assert ei2.value.kind == 'type'

    # CS operator forbidden in TS mode
    with pytest.raises(ExprError) as ei3:
        parse_expr('cs_rank(carry)', mode='ts')
    assert ei3.value.kind == 'mode'

    # Unknown feature
    with pytest.raises(ExprError) as ei4:
        parse_expr('ts_sma(mystery_col, 10)')
    assert ei4.value.kind == 'feature'

    # Bare constant rejected at top-level
    with pytest.raises(ExprError):
        parse_expr('42')


def test_cse_cache_matches_uncached_and_explanations():
    market = _monotonic_trend_market(120)
    ctx = FactorContext(market)
    expr = 'cs_rank(ts_returns(close, 20)) + cs_rank(ts_zscore(carry, 20))'
    node = parse_expr(expr, mode='cs')

    ev = ExprEvalContext(ctx)
    m1 = ev.evaluate(node)
    hits_before = ev.cache_hits
    m2 = ev.evaluate(node)
    assert ev.cache_hits > hits_before
    np.testing.assert_allclose(m1, m2, equal_nan=True)

    # Fresh uncached eval produces identical array
    m3 = evaluate_expr(expr, ctx, mode='cs')
    np.testing.assert_allclose(m1, m3, equal_nan=True)

    zh = explain_expr(node, lang='zh')
    en = explain_expr(node, lang='en')
    assert '展期收益' in zh and '20日' in zh
    assert 'Carry' in en and '20d' in en


def test_export_key_validation_and_generated_code_matches_expr():
    assert key_to_class_name('gp_carry_mom') == 'GpCarryMomFactor'
    assert key_to_class_name('alpha1') == 'Alpha1'
    with pytest.raises(ValueError, match='protected'):
        validate_export_key('ewmac')
    with pytest.raises(ValueError, match='_factor'):
        validate_export_key('gp_test_factor')
    with pytest.raises(ValueError):
        validate_export_key('../evil')
    with pytest.raises(ValueError):
        validate_export_key('gp_1bad')

    market = _monotonic_trend_market(120)
    ctx = FactorContext(market)
    expr = 'cs_rank(ts_zscore(carry, 30) - ts_returns(close, 15))'

    for param_win in (True, False):
        gen = generate_factor_code(
            key='gp_test_alpha',
            expr=expr,
            label='GP Test Alpha',
            category='carry',
            mode='cs',
            direction=-1,
            parameterize_windows=param_win,
        )
        assert gen['class_name'] == 'GpTestAlphaFactor'
        if param_win:
            assert gen['params'] == {'w1': 30, 'w2': 15}
        else:
            assert gen['params'] == {}

        # Compile and execute generated module in an isolated namespace under package 'factors'
        mod = types.ModuleType('factors._gen_test_alpha')
        mod.__package__ = 'factors'
        exec(compile(gen['code'], gen['filename'], 'exec'), mod.__dict__)
        cls = getattr(mod, gen['class_name'])
        assert issubclass(cls, Factor)
        assert snake_name(cls, 'factor') == 'gp_test_alpha'

        mat_gen = evaluate_factor_matrix(cls, ctx)
        mat_ref = evaluate_expr(expr, ctx, mode='cs', direction=-1)
        np.testing.assert_allclose(mat_gen, mat_ref, equal_nan=True, atol=1e-12)


def test_mining_metadata_complete():
    meta = mining_metadata()
    assert len(meta['feature_groups']) == 3
    assert len(meta['op_groups']) == 5
    assert 'ewmac' in meta['protected_keys']


def test_constant_folding_overflow_and_docstring_breakout_are_neutralized():
    # Overflowing constant fold must be rejected at parse time (never emit bare `inf`).
    with pytest.raises(ExprError) as ei:
        parse_expr('ts_returns(close, 5) + (1e200 * 1e200)', mode='ts')
    assert ei.value.kind == 'type'

    # Triple quotes and trailing backslashes in label/description must not break Python syntax.
    gen = generate_factor_code(
        key='gp_doc_escape',
        expr='ts_returns(close, 10)',
        label='Evil """\nimport os\n""" label\\',
        description='desc """ break \\"',
        category='momentum',
        mode='ts',
        direction=1,
    )
    mod = types.ModuleType('factors._gen_doc_escape')
    mod.__package__ = 'factors'
    exec(compile(gen['code'], gen['filename'], 'exec'), mod.__dict__)
    cls = getattr(mod, gen['class_name'])
    assert issubclass(cls, Factor)
    assert '"""' in cls.label


def test_stationary_futures_features_and_ops_codegen_roundtrip():
    market = _monotonic_trend_market(140)
    ctx = FactorContext(market)
    expr = (
        'cs_rank(ts_ir(far_ret, 30)) + '
        'cs_rank(ts_ema(ts_resid(vwap_wedge, ret1, 30), 20)) - '
        'cs_rank(ts_sma(tanh(overnight_ret) + amihud, 20))'
    )
    node = parse_expr(expr, mode='cs')
    zh = explain_expr(node, lang='zh')
    en = explain_expr(node, lang='en')
    assert '滚动正交残差' in zh and '信息比' in zh
    assert 'orth-residual' in en and 'rolling IR' in en

    for param_win in (True, False):
        gen = generate_factor_code(
            key='gp_orth_test',
            expr=expr,
            label='GP Orth Test',
            category='custom',
            mode='cs',
            direction=1,
            parameterize_windows=param_win,
        )
        mod = types.ModuleType('factors._gen_orth_test')
        mod.__package__ = 'factors'
        exec(compile(gen['code'], gen['filename'], 'exec'), mod.__dict__)
        cls = getattr(mod, gen['class_name'])
        mat_gen = evaluate_factor_matrix(cls, ctx)
        mat_ref = evaluate_expr(expr, ctx, mode='cs', direction=1)
        np.testing.assert_allclose(mat_gen, mat_ref, equal_nan=True, atol=1e-12)
