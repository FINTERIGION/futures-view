"""CTA futures factor mining engine: Template Grid, Strongly-Typed GP, and Hybrid.

Implements strict anti-overfitting safeguards tailored to commodity futures:
- Mandatory ``Train / Embargo / Val / Embargo / OOS`` holdout (or 3-fold
  expanding Walk-Forward validation + final untouched OOS), where
  ``embargo = horizon + 1`` eliminates forward-return label overlap.
- Direction sign (``+1`` / ``-1``) is frozen strictly on Train.
- Candidate ranking and diversity selection run strictly on Train/Val; OOS is
  evaluated once at the end, alongside Benjamini-Hochberg FDR q-values and
  redundancy checks against the existing ``factors/`` library.
- Vectorized pure-NumPy mid-rank RankIC, fast cost-adjusted portfolio proxy,
  and DAG subexpression memoization deliver thousands of candidate evaluations
  in seconds on CPU with zero third-party dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import math
import random
import time
from typing import Any, Callable, Dict, Literal, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from core.factor_eval import (
    REDUNDANCY_THRESHOLD,
    _bars_per_year,
    _curve_metrics,
    _safe_float,
    _safe_series,
    compute_forward_returns,
    compute_open_to_open_returns,
    compute_roll_mask,
    newey_west_tstat,
)
from core.factor_expr import (
    DEFAULT_WINDOWS,
    FEATURES,
    OPERATORS,
    ExprError,
    ExprEvalContext,
    ExprNode,
    FeatureNode,
    OpNode,
    ScalarNode,
    WindowNode,
    ast_to_dict,
    canonical_expr,
    explain_expr,
    expr_stats,
    format_expr,
    parse_expr,
    subtree_jaccard,
)
from core.factor_ops import preprocess_factor, ts_ewma_vol, ts_returns
from core.market import MarketData
from factors import discover_factors
from factors.base import FactorContext, describe_errors

__all__ = [
    'MineConfig',
    'TimeSplit',
    'build_time_splits',
    'FastFitnessEvaluator',
    'run_factor_mining',
    'evaluate_single_expression',
]

logger = logging.getLogger('core.factor_mine')

_SCALAR_CHOICES: Tuple[float, ...] = (0.5, 1.5, 2.0)

# Canonical formula equivalents of built-in CTA factors for GP warm-start seeding.
_BUILTIN_SEED_EXPRS: Tuple[str, ...] = (
    'div(ts_returns(close, 20), ts_std(ret1, 20))',
    'ts_ema(carry, 5)',
    'ts_sma(basis_ret, 20)',
    'ts_ir(basis_ret, 60)',
    'ts_ema(ts_resid(vwap_wedge, ret1, 60), 60)',
    '-ts_ema(ts_resid(overnight_ret, ret1, 60), 60)',
    'ts_ir(far_ret, 120)',
    'mul(sign(ts_returns(close, 20)), ts_zscore(oi, 60))',
    '-ts_skew(ret1, 60)',
    'div(ts_ema(close, 10) - ts_ema(close, 40), ts_std(ret1, 20) * close)',
    'div(ts_std(ret1, 10), ts_std(ret1, 60))',
)

# Dimensional analysis: (price_power, quantity_power) for cross-product stationarity.
# Valid mined factors must evaluate to dimension (0, 0) at the root so nominal
# price levels (e.g. copper 75000 vs corn 2400) or raw contract OI scales never
# masquerade as cross-sectional alpha or enter higher-order moment operators.
_FEATURE_DIMS: Dict[str, Tuple[int, int]] = {
    'open': (1, 0),
    'high': (1, 0),
    'low': (1, 0),
    'close': (1, 0),
    'settle': (1, 0),
    'volume': (0, 1),
    'oi': (0, 1),
}
_STATIONARIZING_UNARY_TS_OPS = frozenset({
    'ts_returns',
    'ts_zscore',
    'ts_rank_pct',
    'ts_argmax',
    'ts_argmin',
})
_HOMOGENEOUS_LINEAR_OPS = frozenset({
    'ts_sma',
    'ts_ema',
    'ts_decay_linear',
    'ts_delay',
    'ts_delta',
    'ts_slope',
    'ts_min',
    'ts_max',
    'ts_std',
    'abs',
    'neg',
})


def _infer_expr_dim(node: ExprNode) -> Optional[Tuple[int, int]]:
    """Infer ``(price_dim, qty_dim)`` of ``node``, or ``None`` if dimensionally inconsistent."""
    if isinstance(node, FeatureNode):
        return _FEATURE_DIMS.get(node.name, (0, 0))
    if isinstance(node, (WindowNode, ScalarNode)):
        return (0, 0)
    if isinstance(node, OpNode):
        op = node.op
        if op in _STATIONARIZING_UNARY_TS_OPS:
            d0 = _infer_expr_dim(node.args[0])
            return (0, 0) if d0 is not None else None
        if op in _HOMOGENEOUS_LINEAR_OPS:
            return _infer_expr_dim(node.args[0])
        if op in ('add', 'sub'):
            da = _infer_expr_dim(node.args[0])
            db = _infer_expr_dim(node.args[1])
            if da is None or db is None or da != db:
                return None
            return da
        if op == 'mul':
            da = _infer_expr_dim(node.args[0])
            db = _infer_expr_dim(node.args[1])
            if da is None or db is None:
                return None
            return (da[0] + db[0], da[1] + db[1])
        if op == 'div':
            da = _infer_expr_dim(node.args[0])
            db = _infer_expr_dim(node.args[1])
            if da is None or db is None:
                return None
            return (da[0] - db[0], da[1] - db[1])
        if op in ('ts_ir', 'ts_skew', 'cs_rank', 'cs_zscore', 'cs_demean', 'sign', 'signed_log', 'tanh', 'signed_power'):
            d0 = _infer_expr_dim(node.args[0])
            return (0, 0) if d0 == (0, 0) else None
        if op in ('ts_corr', 'ts_cov', 'ts_resid'):
            da = _infer_expr_dim(node.args[0])
            db = _infer_expr_dim(node.args[1])
            if da != (0, 0) or db != (0, 0):
                return None
            return (0, 0)
    return (0, 0)


def _is_dimensionally_sound(node: ExprNode) -> bool:
    """Return True iff ``node`` is internally consistent and root-dimensionless ``(0, 0)``."""
    return _infer_expr_dim(node) == (0, 0)


# Strictly positive base features suitable for logarithmic returns ``ts_returns(x, w)``.
_POSITIVE_FEATURES = frozenset({
    'open', 'high', 'low', 'close', 'settle',
    'volume', 'oi', 'hl_range', 'vol_oi_ratio', 'amihud',
})
_POSITIVE_PRESERVING_OPS = frozenset({
    'ts_sma', 'ts_ema', 'ts_decay_linear', 'ts_delay', 'ts_min', 'ts_max', 'abs', 'mul', 'div', 'add',
})
_IDEMPOTENT_UNARY_OPS = frozenset({
    'abs', 'sign', 'neg', 'cs_rank', 'cs_zscore', 'cs_demean',
})
_NO_SELF_NEST_TS_OPS = frozenset({
    'ts_sma', 'ts_ema', 'ts_zscore', 'ts_decay_linear', 'ts_rank_pct',
})
_NON_TRIVIAL_PAIR_OPS = frozenset({
    'sub', 'div', 'ts_corr', 'ts_cov', 'ts_resid',
})


def _is_positive_domain(node: ExprNode) -> bool:
    """Heuristic check whether ``node`` stays strictly non-negative/positive for ``ts_returns``."""
    if isinstance(node, FeatureNode):
        return node.name in _POSITIVE_FEATURES
    if isinstance(node, OpNode):
        if node.op == 'abs':
            return True
        if node.op in _POSITIVE_PRESERVING_OPS:
            panel_args = [a for a in node.args if a.expr_type == 'panel']
            return bool(panel_args) and all(_is_positive_domain(a) for a in panel_args)
    return False


def _is_structurally_clean(node: ExprNode, *, max_lookback: Optional[int] = None) -> bool:
    """Reject trivial tautologies, redundant double-nesting bloat, invalid log domains, and excessive warmup."""
    if max_lookback is not None and expr_stats(node)['max_lookback'] > max_lookback:
        return False

    def _check(n: ExprNode) -> bool:
        if not isinstance(n, OpNode):
            return True
        op = n.op
        if op == 'ts_returns' and not _is_positive_domain(n.args[0]):
            return False
        if op in _NON_TRIVIAL_PAIR_OPS and len(n.args) >= 2:
            if canonical_expr(n.args[0]) == canonical_expr(n.args[1]):
                return False
        if (op in _IDEMPOTENT_UNARY_OPS or op in _NO_SELF_NEST_TS_OPS) and isinstance(n.args[0], OpNode):
            if n.args[0].op == op:
                return False
        return all(_check(a) for a in n.args)

    return _check(node)


# ---------------------------------------------------------------------
# Configuration & temporal split definitions
# ---------------------------------------------------------------------

@dataclass
class MineConfig:
    mode: Literal['cs', 'ts'] = 'cs'
    method: Literal['template', 'gp', 'hybrid'] = 'hybrid'
    split_mode: Literal['holdout', 'walk_forward'] = 'holdout'
    train_ratio: float = 0.60
    val_ratio: float = 0.20
    val_start: Optional[str] = None
    oos_start: Optional[str] = None
    feature_groups: Tuple[str, ...] = ('ohlc', 'flow', 'term_structure')
    op_groups: Tuple[str, ...] = ('trend', 'extremes', 'volatility_corr', 'cross_section', 'math')
    windows: Tuple[int, ...] = DEFAULT_WINDOWS
    horizon: int = 5
    rebalance_days: int = 5
    preprocess: str = 'auto'
    cost_bps: float = 2.0
    vol_window: int = 20
    ts_threshold: float = 0.0
    objective: Literal['icir', 'sharpe', 'ic', 'composite'] = 'icir'
    max_corr: float = REDUNDANCY_THRESHOLD
    exclude_library_redundant: bool = True
    use_pool_orthogonal: bool = True
    max_depth: int = 4
    max_nodes: int = 20
    max_turnover: float = 40.0
    parsimony: float = 0.008
    population_size: int = 160
    generations: int = 15
    tournament_size: int = 5
    crossover_prob: float = 0.65
    mutation_prob: float = 0.30
    seed: int = 42
    top_k: int = 20
    custom_seeds: Tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class FoldSlice:
    train_start: int
    train_end: int
    val_start: int
    val_end: int


@dataclass(frozen=True)
class TimeSplit:
    split_mode: Literal['holdout', 'walk_forward']
    embargo: int
    train_start: int
    train_end: int
    val_start: int
    val_end: int
    oos_start: int
    oos_end: int
    folds: Tuple[FoldSlice, ...]
    dates_summary: Dict[str, Any]


def build_time_splits(
    dates: np.ndarray,
    *,
    horizon: int = 5,
    split_mode: Literal['holdout', 'walk_forward'] = 'holdout',
    train_ratio: float = 0.60,
    val_ratio: float = 0.20,
    val_start: Optional[str] = None,
    oos_start: Optional[str] = None,
) -> TimeSplit:
    """Partition ``dates`` into strictly non-overlapping Train / Val / OOS with Embargo.

    Guarantees ``val_start >= train_end + embargo`` and
    ``oos_start >= val_end + embargo`` where ``embargo = horizon + 1``, so the
    final forward return in Train/Val never overlaps the next segment.
    """
    n_bars = len(dates)
    embargo = max(1, int(horizon) + 1)
    min_seg = max(18, int(horizon) * 2 + 4)

    if n_bars < 3 * min_seg + 2 * embargo:
        raise ValueError(
            f'Insufficient bars ({n_bars}) for 3-way split with embargo={embargo}d; '
            f'need at least {3 * min_seg + 2 * embargo} trading days.'
        )

    if split_mode == 'holdout':
        if val_start and oos_start:
            v_idx = int(np.searchsorted(dates, np.datetime64(val_start, 'D')))
            o_idx = int(np.searchsorted(dates, np.datetime64(oos_start, 'D')))
            tr_end = v_idx - embargo
            va_start = v_idx
            va_end = o_idx - embargo
            oo_start = o_idx
        else:
            if not (0.2 <= train_ratio <= 0.8 and 0.1 <= val_ratio <= 0.5 and train_ratio + val_ratio <= 0.90):
                raise ValueError(
                    f'Invalid split ratios train={train_ratio}, val={val_ratio}; '
                    f'ensure train + val <= 0.90 and each >= 0.10.'
                )
            avail = n_bars - 2 * embargo
            n_train = max(min_seg, int(round(avail * train_ratio)))
            n_val = max(min_seg, int(round(avail * val_ratio)))
            n_oos = avail - n_train - n_val
            if n_oos < min_seg:
                deficit = min_seg - n_oos
                n_train = max(min_seg, n_train - deficit)
            tr_end = n_train
            va_start = tr_end + embargo
            va_end = va_start + n_val
            oo_start = va_end + embargo

        if tr_end < min_seg or (va_end - va_start) < min_seg or (n_bars - oo_start) < min_seg:
            raise ValueError(
                f'Split dates produce too few bars per segment '
                f'(train={tr_end}, val={va_end - va_start}, oos={n_bars - oo_start}, min={min_seg}).'
            )
        folds = (FoldSlice(0, tr_end, va_start, va_end),)
    elif split_mode == 'walk_forward':
        oos_ratio = max(0.15, min(0.35, 1.0 - train_ratio - val_ratio))
        n_oos = max(min_seg, int(round((n_bars - embargo) * oos_ratio)))
        oo_start = n_bars - n_oos
        pre_end = oo_start - embargo
        # 3 expanding validation folds inside [0, pre_end): 4 equal-ish chunks
        chunk = (pre_end - embargo) // 4
        if chunk < min_seg:
            raise ValueError(
                f'Insufficient pre-OOS bars ({pre_end}) for 3-fold Walk-Forward '
                f'with embargo={embargo}d.'
            )
        fold_list: list[FoldSlice] = []
        for k in range(3):
            f_val_start = (k + 1) * chunk + embargo
            f_val_end = (k + 2) * chunk + embargo if k < 2 else pre_end
            f_tr_end = f_val_start - embargo
            if f_tr_end >= min_seg and (f_val_end - f_val_start) >= min_seg:
                fold_list.append(FoldSlice(0, f_tr_end, f_val_start, f_val_end))
        if not fold_list:
            raise ValueError('Could not construct valid Walk-Forward folds for this date range.')
        folds = tuple(fold_list)
        tr_end = folds[-1].train_end
        va_start = folds[0].val_start
        va_end = folds[-1].val_end
    else:
        raise ValueError(f'Unsupported split_mode {split_mode!r}')

    dates_str = [str(d) for d in dates]
    summary = {
        'split_mode': split_mode,
        'embargo': embargo,
        'n_bars': n_bars,
        'train_bars': tr_end,
        'val_bars': va_end - va_start,
        'oos_bars': n_bars - oo_start,
        'train_start': dates_str[0],
        'train_end': dates_str[tr_end - 1],
        'val_start': dates_str[va_start],
        'val_end': dates_str[va_end - 1],
        'oos_start': dates_str[oo_start],
        'oos_end': dates_str[n_bars - 1],
        'folds': [
            {
                'fold': idx + 1,
                'train_start': dates_str[f.train_start],
                'train_end': dates_str[f.train_end - 1],
                'val_start': dates_str[f.val_start],
                'val_end': dates_str[f.val_end - 1],
            }
            for idx, f in enumerate(folds)
        ],
    }
    return TimeSplit(
        split_mode=split_mode,
        embargo=embargo,
        train_start=0,
        train_end=tr_end,
        val_start=va_start,
        val_end=va_end,
        oos_start=oo_start,
        oos_end=n_bars,
        folds=folds,
        dates_summary=summary,
    )


# ---------------------------------------------------------------------
# Vectorized exact mid-rank Spearman & fast correlation primitives
# ---------------------------------------------------------------------

def _rank_axis0_mid(mat: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Exact tie-averaged ranks along axis=0 (cross-sectional) in pure NumPy.

    Returns ``(ranks_in_0_1, finite_counts_per_col)``. Uses stable ascending +
    descending argsort averaging: mathematically identical to ``cs_rank_1d``
    with zero Python loops.
    """
    n_rows, n_cols = mat.shape
    finite = np.isfinite(mat)
    cnt = finite.sum(axis=0)
    if n_rows < 2 or n_cols == 0:
        return np.full_like(mat, np.nan, dtype='float64'), cnt

    asc_in = np.where(finite, mat, np.inf)
    desc_in = np.where(finite, -mat, np.inf)
    ord_asc = np.argsort(asc_in, axis=0, kind='mergesort')
    ord_desc = np.argsort(desc_in, axis=0, kind='mergesort')

    r_asc = np.empty_like(ord_asc)
    r_desc = np.empty_like(ord_desc)
    row_arange = np.arange(n_rows, dtype='int64')[:, None]
    col_arange = np.arange(n_cols, dtype='int64')[None, :]
    r_asc[ord_asc, col_arange] = row_arange
    r_desc[ord_desc, col_arange] = row_arange

    mid = 0.5 * (r_asc.astype('float64') + (cnt[None, :].astype('float64') - 1.0 - r_desc.astype('float64')))
    denom = np.maximum(cnt[None, :].astype('float64') - 1.0, 1.0)
    ranks = np.where(finite & (cnt[None, :] >= 2), mid / denom, np.nan)
    return ranks, cnt


def _rank_axis1_mid(mat: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Exact tie-averaged ranks along axis=1 (time-series) in pure NumPy."""
    ranks_t, cnt = _rank_axis0_mid(mat.T)
    return ranks_t.T, cnt


def _pearson_axis0(a: np.ndarray, b: np.ndarray, min_obs: int) -> np.ndarray:
    """Vectorized column-wise Pearson correlation along axis=0."""
    ok = np.isfinite(a) & np.isfinite(b)
    cnt = ok.sum(axis=0)
    n = np.maximum(cnt.astype('float64'), 1.0)
    ma = np.where(ok, a, 0.0).sum(axis=0) / n
    mb = np.where(ok, b, 0.0).sum(axis=0) / n
    da = np.where(ok, a - ma[None, :], 0.0)
    db = np.where(ok, b - mb[None, :], 0.0)
    va = (da * da).sum(axis=0)
    vb = (db * db).sum(axis=0)
    denom = np.sqrt(va * vb)
    good = (cnt >= min_obs) & (denom > 1e-18)
    with np.errstate(divide='ignore', invalid='ignore'):
        corr = np.where(good, (da * db).sum(axis=0) / np.where(good, denom, 1.0), np.nan)
    return np.clip(corr, -1.0, 1.0)


def _fast_cs_rank_ic_preranked(
    a: np.ndarray,
    ra: np.ndarray,
    fin_a: np.ndarray,
    b: np.ndarray,
    rb: np.ndarray,
    fin_b: np.ndarray,
    min_cs: int,
) -> np.ndarray:
    """Bit-exact fast path for ``_fast_cs_rank_ic_series`` reusing precomputed column ranks.

    On columns where ``fin_a[:, t] == fin_b[:, t]`` (typically >95% of bars),
    ``ra[:, t]`` and ``rb[:, t]`` are already identical to joint-masked mid-ranks;
    only mismatched warmup/dark columns are re-ranked on the fly.
    """
    n_cols = a.shape[1]
    if n_cols == 0:
        return np.empty(0, dtype='float64')
    same_mask = np.all(fin_a == fin_b, axis=0)
    if np.all(same_mask):
        return _pearson_axis0(ra, rb, min_obs=min_cs)
    out = np.full(n_cols, np.nan, dtype='float64')
    if np.any(same_mask):
        out[same_mask] = _pearson_axis0(ra[:, same_mask], rb[:, same_mask], min_obs=min_cs)
    diff_idx = np.where(~same_mask)[0]
    if len(diff_idx):
        out[diff_idx] = _fast_cs_rank_ic_series(a[:, diff_idx], b[:, diff_idx], min_cs=min_cs)
    return out


def _fast_cs_rank_ic_series(sig: np.ndarray, fwd: np.ndarray, min_cs: int) -> np.ndarray:
    """Vectorized daily cross-sectional Spearman RankIC series."""
    ok = np.isfinite(sig) & np.isfinite(fwd)
    s_masked = np.where(ok, sig, np.nan)
    f_masked = np.where(ok, fwd, np.nan)
    rs, _ = _rank_axis0_mid(s_masked)
    rf, _ = _rank_axis0_mid(f_masked)
    return _pearson_axis0(rs, rf, min_obs=min_cs)


def _fast_ts_rank_ics(sig: np.ndarray, fwd: np.ndarray, min_obs: int = 15) -> np.ndarray:
    """Vectorized per-symbol time-series Spearman RankIC."""
    ok = np.isfinite(sig) & np.isfinite(fwd)
    s_masked = np.where(ok, sig, np.nan)
    f_masked = np.where(ok, fwd, np.nan)
    rs, _ = _rank_axis1_mid(s_masked)
    rf, _ = _rank_axis1_mid(f_masked)
    return _pearson_axis0(rs.T, rf.T, min_obs=min_obs)


def _fast_signal_corr(
    a: np.ndarray,
    b: np.ndarray,
    *,
    mode: Literal['cs', 'ts'],
    min_cs: int = 3,
) -> float:
    """Fast vectorized mean Spearman signal correlation between two panels."""
    if mode == 'cs':
        c = _fast_cs_rank_ic_series(a, b, min_cs=min_cs)
        min_valid = min(max(5, a.shape[1] // 5), max(1, a.shape[1]))
    else:
        c = _fast_ts_rank_ics(a, b, min_obs=10)
        min_valid = 1
    ok = c[np.isfinite(c)]
    return float(np.mean(ok)) if len(ok) >= min_valid else math.nan


def _bh_fdr(p_values: Sequence[Optional[float]], total_hypotheses: int) -> list[Optional[float]]:
    """Conservative Benjamini-Hochberg FDR q-values over ``total_hypotheses`` tests."""
    m = max(1, int(total_hypotheses))
    indexed = [(i, float(p)) for i, p in enumerate(p_values) if p is not None and math.isfinite(p)]
    out: list[Optional[float]] = [None] * len(p_values)
    if not indexed:
        return out
    indexed.sort(key=lambda pair: pair[1])
    q_raw: list[float] = []
    for rank, (_, p) in enumerate(indexed, start=1):
        q_raw.append(min(1.0, p * float(m) / float(rank)))
    # Enforce monotonicity from right to left
    for k in range(len(q_raw) - 2, -1, -1):
        q_raw[k] = min(q_raw[k], q_raw[k + 1])
    for (orig_idx, _), q in zip(indexed, q_raw):
        out[orig_idx] = round(q, 5)
    return out


def _tstat_to_pvalue(tstat: Optional[float]) -> Optional[float]:
    """One-sided directional p-value against H0: mu_OOS <= 0 (direction frozen on Train)."""
    if tstat is None or not math.isfinite(tstat):
        return None
    return float(0.5 * math.erfc(float(tstat) / math.sqrt(2.0)))


# ---------------------------------------------------------------------
# Fast Vectorized Fitness Evaluator
# ---------------------------------------------------------------------

class FastFitnessEvaluator:
    """Precomputes market targets, volatility, and existing library signals once per run."""

    def __init__(
        self,
        market: MarketData,
        config: MineConfig,
        split: TimeSplit,
    ):
        self.market = market
        self.config = config
        self.split = split
        self.ctx = FactorContext(market)
        self.eval_ctx = ExprEvalContext(self.ctx)
        self.n_syms = self.ctx.n_symbols
        self.n_bars = self.ctx.n_bars
        self.bpy = _bars_per_year(market.dates)
        self.min_cs = max(2, min(4, self.n_syms))
        first_tr_len = max(1, split.folds[0].train_end - split.folds[0].train_start)
        max_cfg_win = max(config.windows) if config.windows else 60
        self.max_lookback = max(max_cfg_win, min(260, int(first_tr_len * 0.65)))
        self.dates_str = [str(d) for d in market.dates]
        self.years_arr = np.array([pd.Timestamp(d).year for d in market.dates], dtype='int64')

        self.r_oo = compute_open_to_open_returns(market)
        self.roll_mask = compute_roll_mask(market)
        self.fwd = compute_forward_returns(self.r_oo, config.horizon)
        self._fwd_fin = np.isfinite(self.fwd)
        self._fwd_rank, _ = _rank_axis0_mid(self.fwd) if config.mode == 'cs' else (self.fwd, np.zeros(self.n_bars, dtype='int64'))
        cc_ret = ts_returns(self.ctx.panel_adjusted('close'), 1, log=True)
        self.vol_mat = ts_ewma_vol(cc_ret, span=config.vol_window, annualize=False)

        # Precompute normalized signals of existing compatible factors in factors/
        self.library_signals: list[dict[str, Any]] = []
        self._load_library_signals()

    def _load_library_signals(self) -> None:
        registry = discover_factors(errors={})
        tr_s, tr_e = self.split.train_start, self.split.train_end
        for key, cls in sorted(registry.items()):
            if key == 'my_factor' or describe_errors(cls):
                continue
            if getattr(cls, 'mode', 'both') not in ('both', self.config.mode):
                continue
            try:
                raw = self.ctx.factor(key)
                sig = self._preprocess(raw)
                if not np.any(np.isfinite(sig)):
                    continue
                sig_tr = sig[:, tr_s:tr_e]
                fin_tr = np.isfinite(sig_tr)
                rank_tr = _rank_axis0_mid(sig_tr)[0] if self.config.mode == 'cs' else sig_tr
                self.library_signals.append({
                    'key': key,
                    'label': getattr(cls, 'label', '') or key.replace('_', ' ').upper(),
                    'category': getattr(cls, 'category', 'custom'),
                    'signal': sig,
                    'sig_tr': sig_tr,
                    'fin_tr': fin_tr,
                    'rank_tr': rank_tr,
                })
            except Exception as exc:  # noqa: BLE001
                logger.debug('Mining library baseline skipped %s: %s', key, exc)

    def _preprocess(self, raw: np.ndarray) -> np.ndarray:
        sig = preprocess_factor(raw, mode=self.config.mode, method=self.config.preprocess)
        if self.config.mode == 'ts' and self.config.ts_threshold > 0.0:
            sig = np.where(np.isfinite(sig), np.where(np.abs(sig) > self.config.ts_threshold, sig, 0.0), np.nan)
        return sig

    def _simulate_slice_returns(
        self,
        sig: np.ndarray,
        start: int,
        end: int,
    ) -> Tuple[np.ndarray, np.ndarray, float]:
        """Fast aligned net daily return & turnover proxy on ``[start, end)``."""
        sub_sig = sig[:, start:end]
        sub_r = self.r_oo[:, start:end]
        sub_v = self.vol_mat[:, start:end]
        sub_roll = self.roll_mask[:, start:end]
        n_syms, seg_bars = sub_sig.shape
        net_ret = np.full(seg_bars, np.nan, dtype='float64')
        gross_ret = np.full(seg_bars, np.nan, dtype='float64')
        to_arr = np.zeros(seg_bars, dtype='float64')
        if seg_bars < 3:
            return gross_ret, net_ret, 0.0

        reb = max(1, int(self.config.rebalance_days))
        cost_rate = float(self.config.cost_bps) * 1e-4

        # Build target weights matrix vectorized on rebalance bars then forward-fill
        weights = np.zeros((n_syms, seg_bars), dtype='float64')
        reb_idx = np.arange(0, seg_bars - 1, reb)
        s_reb = sub_sig[:, reb_idx]
        v_reb = sub_v[:, reb_idx]
        ok = np.isfinite(s_reb)

        if self.config.mode == 'cs':
            # Demeaned rank/signal weighted by inverse volatility, normalized to 0.5 long / 0.5 short
            cnt = ok.sum(axis=0)
            valid_col = cnt >= self.min_cs
            mu = np.where(ok, s_reb, 0.0).sum(axis=0) / np.maximum(cnt, 1)
            centered = np.where(ok & valid_col[None, :], s_reb - mu[None, :], 0.0)
            inv_v = np.where(np.isfinite(v_reb) & (v_reb > 1e-8), 1.0 / np.where(np.isfinite(v_reb) & (v_reb > 1e-8), v_reb, 1.0), 1.0)
            raw_w = centered * inv_v
            pos_s = np.where(raw_w > 0.0, raw_w, 0.0).sum(axis=0)
            neg_s = np.where(raw_w < 0.0, -raw_w, 0.0).sum(axis=0)
            w_reb = np.where(
                raw_w > 0.0,
                np.where(pos_s[None, :] > 1e-12, 0.5 * raw_w / np.where(pos_s[None, :] > 1e-12, pos_s[None, :], 1.0), 0.0),
                np.where(neg_s[None, :] > 1e-12, 0.5 * raw_w / np.where(neg_s[None, :] > 1e-12, neg_s[None, :], 1.0), 0.0),
            )
        else:
            # TS vol-targeted portfolio (target 15% annualized vol scaled by sqrt(active_cnt),
            # aligned with core.factor_eval._simulate_ts_portfolio and FactorPortfolioStrategy)
            target_daily_vol = 0.15 / math.sqrt(self.bpy)
            good_v = np.isfinite(v_reb) & (v_reb > 1e-8)
            clipped = np.where(ok, np.clip(s_reb, -2.0, 2.0), 0.0)
            active_cnt = np.maximum(ok.sum(axis=0).astype('float64'), 1.0)
            raw_w = np.where(
                ok & good_v,
                clipped * (target_daily_vol / np.where(good_v, v_reb, 1.0)) / np.sqrt(active_cnt)[None, :],
                0.0,
            )
            # Cap gross leverage at 3.0x to match realistic CTA risk caps
            gross_lev = np.abs(raw_w).sum(axis=0)
            scale = np.where(gross_lev > 3.0, 3.0 / np.maximum(gross_lev, 1e-12), 1.0)
            w_reb = raw_w * scale[None, :]

        # Forward-fill rebalance weights across holding intervals onto exec bars t+1
        w_sig = np.zeros((n_syms, seg_bars), dtype='float64')
        for k_idx, b_start in enumerate(reb_idx):
            b_end = reb_idx[k_idx + 1] if k_idx + 1 < len(reb_idx) else seg_bars - 1
            w_sig[:, b_start:b_end] = w_reb[:, k_idx:k_idx + 1]

        # Active weight on exec_bar = t + 1 comes from signal at bar t
        weights[:, 1:] = w_sig[:, :-1]
        prev_w = np.zeros_like(weights)
        prev_w[:, 1:] = weights[:, :-1]
        dw = np.where(sub_roll, np.abs(prev_w) + np.abs(weights), np.abs(weights - prev_w))
        to_arr = 0.5 * dw.sum(axis=0)

        r_ok = np.isfinite(sub_r)
        r_safe = np.where(r_ok, sub_r, 0.0)
        has_pos = (np.abs(weights).sum(axis=0) > 1e-12) | (to_arr > 1e-12)
        started = np.cumsum(has_pos) > 0
        eval_mask = started & (np.arange(seg_bars) >= 1) & (np.arange(seg_bars) < seg_bars - 1)

        g = (weights * r_safe).sum(axis=0)
        n = g - to_arr * 2.0 * cost_rate
        gross_ret = np.where(eval_mask, g, np.nan)
        net_ret = np.where(eval_mask, n, np.nan)
        active_to = to_arr[eval_mask]
        ann_to = float(np.mean(active_to) * self.bpy) if len(active_to) else 0.0
        return gross_ret, net_ret, ann_to

    def segment_metrics(
        self,
        sig: np.ndarray,
        start: int,
        end: int,
        *,
        full_curve: bool = False,
        precomputed_ic: Optional[np.ndarray] = None,
    ) -> dict[str, Any]:
        """Compute CS or TS factor metrics strictly on slice ``[start, end)``."""
        sub_sig = sig[:, start:end]
        sub_fwd = self.fwd[:, start:end]
        sub_vol = self.vol_mat[:, start:end]
        lag = max(1, int(self.config.horizon) - 1)

        seg_len = max(1, end - start)
        avail_fwd = max(2, seg_len - int(self.config.horizon) - 1)
        min_ic_bars = min(max(8, seg_len // 4), avail_fwd)

        if self.config.mode == 'cs':
            if precomputed_ic is not None:
                ic_series = precomputed_ic[start:end]
            else:
                sub_fin = np.isfinite(sub_sig)
                sub_rank, _ = _rank_axis0_mid(sub_sig)
                ic_series = _fast_cs_rank_ic_preranked(
                    sub_sig, sub_rank, sub_fin,
                    sub_fwd, self._fwd_rank[:, start:end], self._fwd_fin[:, start:end],
                    min_cs=self.min_cs,
                )
            ok = ic_series[np.isfinite(ic_series)]
            if len(ok) >= min_ic_bars:
                ic_mean = float(np.mean(ok))
                ic_std = float(np.std(ok, ddof=1)) if len(ok) > 1 else math.nan
                icir = (ic_mean / ic_std) if (math.isfinite(ic_std) and ic_std > 1e-12) else math.nan
                nw_t = newey_west_tstat(ic_series, max_lag=lag)
                win_rate = float(np.mean(ok > 0.0) * 100.0)
            else:
                ic_mean = ic_std = icir = nw_t = win_rate = math.nan
            coverage_pct = float(np.mean(np.isfinite(sub_sig))) * 100.0
        else:
            sym_ics = _fast_ts_rank_ics(sub_sig, sub_fwd, min_obs=12)
            ok_s = sym_ics[np.isfinite(sym_ics)]
            ic_mean = float(np.mean(ok_s)) if len(ok_s) else math.nan
            win_rate = float(np.mean(ok_s > 0.0) * 100.0) if len(ok_s) else math.nan
            # Daily cross-symbol vol-scaled directional edge for ICIR & NW t-stat
            active = np.isfinite(sub_sig) & (np.abs(sub_sig) > 1e-12) & np.isfinite(sub_fwd)
            inv_v = np.where(
                np.isfinite(sub_vol) & (sub_vol > 1e-8),
                1.0 / np.where(np.isfinite(sub_vol) & (sub_vol > 1e-8), sub_vol, 1.0),
                1.0,
            )
            edge_mat = np.where(active, np.sign(sub_sig) * sub_fwd * inv_v, np.nan)
            cnt_e = np.isfinite(edge_mat).sum(axis=0)
            edge_daily = np.where(
                cnt_e > 0,
                np.where(np.isfinite(edge_mat), edge_mat, 0.0).sum(axis=0) / np.maximum(cnt_e, 1),
                np.nan,
            )
            ok_e = edge_daily[np.isfinite(edge_daily)]
            if len(ok_e) >= min_ic_bars:
                e_std = float(np.std(ok_e, ddof=1)) if len(ok_e) > 1 else math.nan
                icir = (float(np.mean(ok_e)) / e_std) if (len(ok_e) > 1 and e_std > 1e-12) else math.nan
                nw_t = newey_west_tstat(edge_daily, max_lag=lag)
            else:
                icir = nw_t = math.nan
            coverage_pct = float(np.mean(np.isfinite(sub_sig))) * 100.0

        gross_ret, net_ret, ann_to = self._simulate_slice_returns(sig, start, end)
        pm = _curve_metrics(net_ret, self.bpy, span_bars=end - start)

        res: dict[str, Any] = {
            'rank_ic_mean': _safe_float(ic_mean),
            'rank_icir': _safe_float(icir),
            'nw_tstat': _safe_float(nw_t),
            'win_rate': _safe_float(win_rate),
            'net_sharpe': _safe_float(pm['sharpe_ratio']),
            'ann_return': _safe_float(pm['annualized_return']),
            'max_drawdown': _safe_float(pm['max_drawdown']),
            'ann_turnover': _safe_float(ann_to),
            'coverage_pct': round(coverage_pct, 1),
        }
        if full_curve:
            res['net_daily'] = net_ret
            res['gross_daily'] = gross_ret
        return res

    def score_candidate(
        self,
        node: ExprNode,
        *,
        pool_signals: Sequence[np.ndarray] = (),
    ) -> Optional[dict[str, Any]]:
        """Evaluate ``node`` strictly on Train & Val (never OOS) for search ranking."""
        if not _is_dimensionally_sound(node) or not _is_structurally_clean(node, max_lookback=self.max_lookback):
            return None
        try:
            raw = self.eval_ctx.evaluate(node)
        except Exception:  # noqa: BLE001
            return None

        # Reject near-empty or constant panels early using Fold 1 Train (strictly pre-Val)
        first_f = self.split.folds[0]
        tr_slice = raw[:, first_f.train_start:first_f.train_end]
        tr_ok = tr_slice[np.isfinite(tr_slice)]
        if len(tr_ok) < max(30, int(tr_slice.size * 0.15)):
            return None
        if float(np.std(tr_ok)) <= 1e-12:
            return None

        sig_pos = self._preprocess(raw)

        # In CS mode, precompute daily RankIC once over [0, val_end) so multi-fold slicing
        # avoids repeating cross-sectional mergesorts across overlapping expanding folds.
        ic_in_pos: Optional[np.ndarray] = None
        if self.config.mode == 'cs':
            va_end = self.split.val_end
            sub_in = sig_pos[:, :va_end]
            sub_in_fin = np.isfinite(sub_in)
            sub_in_rank, _ = _rank_axis0_mid(sub_in)
            ic_in_pos = _fast_cs_rank_ic_preranked(
                sub_in, sub_in_rank, sub_in_fin,
                self.fwd[:, :va_end], self._fwd_rank[:, :va_end], self._fwd_fin[:, :va_end],
                min_cs=self.min_cs,
            )

        # Freeze direction strictly on Fold 1 Train (strictly separated from Fold 1 Val by embargo)
        tr_m_pos = self.segment_metrics(
            sig_pos, first_f.train_start, first_f.train_end, precomputed_ic=ic_in_pos,
        )
        tr_ic = tr_m_pos['rank_ic_mean']
        if tr_ic is None or abs(tr_ic) < 1e-6 or tr_m_pos['rank_icir'] is None:
            return None
        direction = 1 if tr_ic >= 0.0 else -1
        sig = sig_pos if direction == 1 else -sig_pos
        ic_in = (ic_in_pos if direction == 1 else -ic_in_pos) if ic_in_pos is not None else None

        # Compute Train & Val metrics (averaged across Walk-Forward folds if enabled)
        if self.split.split_mode == 'walk_forward' and len(self.split.folds) > 1:
            tr_folds = [
                self.segment_metrics(sig, f.train_start, f.train_end, precomputed_ic=ic_in)
                for f in self.split.folds
            ]
            va_folds = [
                self.segment_metrics(sig, f.val_start, f.val_end, precomputed_ic=ic_in)
                for f in self.split.folds
            ]
            if any(f['rank_icir'] is None for f in tr_folds) or any(f['rank_icir'] is None for f in va_folds):
                return None
            tr_m = _aggregate_fold_metrics(tr_folds)
            va_m = _aggregate_fold_metrics(va_folds)
        else:
            tr_m = tr_m_pos if direction == 1 else self.segment_metrics(
                sig, first_f.train_start, first_f.train_end, precomputed_ic=ic_in,
            )
            va_m = self.segment_metrics(sig, self.split.val_start, self.split.val_end, precomputed_ic=ic_in)
        if tr_m['rank_icir'] is None or va_m['rank_icir'] is None:
            return None
        if (tr_m['rank_ic_mean'] or 0.0) <= 0.0:
            return None

        # Optional pool-level & library redundancy correlation (strictly on Train, zero OOS/Val label leak)
        sig_tr = sig[:, self.split.train_start:self.split.train_end]
        use_fast_rank_pearson = self.config.mode == 'cs' and self.config.preprocess in ('auto', 'rank')
        min_vc = min(max(5, sig_tr.shape[1] // 5), max(1, sig_tr.shape[1]))
        sig_tr_fin = np.isfinite(sig_tr) if (self.config.mode == 'cs' and not use_fast_rank_pearson) else None
        sig_tr_rank = _rank_axis0_mid(sig_tr)[0] if (self.config.mode == 'cs' and not use_fast_rank_pearson) else None

        pool_max_corr = 0.0
        if pool_signals:
            for pm in pool_signals:
                pm_tr = pm[:, self.split.train_start:self.split.train_end]
                if use_fast_rank_pearson:
                    cs_c = _pearson_axis0(sig_tr, pm_tr, min_obs=self.min_cs)
                    ok_c = cs_c[np.isfinite(cs_c)]
                    c = float(np.mean(ok_c)) if len(ok_c) >= min_vc else math.nan
                elif self.config.mode == 'cs':
                    pm_fin = np.isfinite(pm_tr)
                    pm_rank, _ = _rank_axis0_mid(pm_tr)
                    cs_c = _fast_cs_rank_ic_preranked(
                        sig_tr, sig_tr_rank, sig_tr_fin, pm_tr, pm_rank, pm_fin, min_cs=self.min_cs,
                    )
                    ok_c = cs_c[np.isfinite(cs_c)]
                    c = float(np.mean(ok_c)) if len(ok_c) >= min_vc else math.nan
                else:
                    c = _fast_signal_corr(sig_tr, pm_tr, mode=self.config.mode, min_cs=self.min_cs)
                if math.isfinite(c) and abs(c) > pool_max_corr:
                    pool_max_corr = abs(c)

        lib_max_corr = 0.0
        if self.config.exclude_library_redundant and self.library_signals:
            for lib in self.library_signals:
                if use_fast_rank_pearson:
                    cs_c = _pearson_axis0(sig_tr, lib['sig_tr'], min_obs=self.min_cs)
                    ok_c = cs_c[np.isfinite(cs_c)]
                    c = float(np.mean(ok_c)) if len(ok_c) >= min_vc else math.nan
                elif self.config.mode == 'cs':
                    cs_c = _fast_cs_rank_ic_preranked(
                        sig_tr, sig_tr_rank, sig_tr_fin,
                        lib['sig_tr'], lib['rank_tr'], lib['fin_tr'],
                        min_cs=self.min_cs,
                    )
                    ok_c = cs_c[np.isfinite(cs_c)]
                    c = float(np.mean(ok_c)) if len(ok_c) >= min_vc else math.nan
                else:
                    c = _fast_signal_corr(sig_tr, lib['sig_tr'], mode=self.config.mode, min_cs=self.min_cs)
                if math.isfinite(c) and abs(c) > lib_max_corr:
                    lib_max_corr = abs(c)

        stats = expr_stats(node)
        train_fitness = self._compute_fitness(
            tr_m, stats['nodes'], max(pool_max_corr, lib_max_corr if self.config.exclude_library_redundant else 0.0),
        )
        val_fitness = self._compute_fitness(va_m, stats['nodes'], 0.0)

        return {
            'node': node,
            'expr': format_expr(node),
            'canonical': canonical_expr(node),
            'direction': direction,
            'stats': stats,
            'train': tr_m,
            'val': va_m,
            'train_fitness': train_fitness,
            'val_fitness': val_fitness,
            'signal': sig,
        }

    def _compute_fitness(self, m: dict[str, Any], nodes: int, max_corr: float) -> float:
        obj = self.config.objective
        ic = m['rank_ic_mean'] or 0.0
        icir = m['rank_icir'] or 0.0
        sharpe = m['net_sharpe'] or 0.0
        to = m['ann_turnover'] or 0.0

        if obj == 'icir':
            base = icir
        elif obj == 'sharpe':
            base = sharpe * 0.25
        elif obj == 'ic':
            base = ic * 8.0
        else:  # composite
            base = 0.55 * icir + 0.45 * (sharpe * 0.25)

        # Penalize excessive turnover, bloat, and high correlation above threshold
        to_excess = max(0.0, to - float(self.config.max_turnover)) / max(10.0, float(self.config.max_turnover))
        corr_excess = max(0.0, max_corr - float(self.config.max_corr))
        corr_pen = (1.5 * corr_excess) if self.config.use_pool_orthogonal else (0.5 * corr_excess)
        return float(base - 0.15 * to_excess - float(self.config.parsimony) * nodes - corr_pen)

    def full_candidate_audit(
        self,
        cand: dict[str, Any],
        *,
        cand_id: str,
        rank: int,
        source: str,
        fdr_q: Optional[float] = None,
        status_override: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run one-shot OOS evaluation, by-year breakdown, full 3-phase equity, and top-3 library corr."""
        node: ExprNode = cand['node']
        sig: np.ndarray = cand['signal']
        val_folds_summary: list[dict[str, Any]] = []
        if self.split.split_mode == 'walk_forward' and len(self.split.folds) > 1:
            tr_folds = [self.segment_metrics(sig, f.train_start, f.train_end) for f in self.split.folds]
            va_folds = [self.segment_metrics(sig, f.val_start, f.val_end) for f in self.split.folds]
            tr = _aggregate_fold_metrics(tr_folds)
            va = _aggregate_fold_metrics(va_folds)
            val_folds_summary = [
                {
                    'fold': idx + 1,
                    'rank_ic_mean': f.get('rank_ic_mean'),
                    'rank_icir': f.get('rank_icir'),
                    'net_sharpe': f.get('net_sharpe'),
                }
                for idx, f in enumerate(va_folds)
            ]
        else:
            tr = self.segment_metrics(sig, self.split.train_start, self.split.train_end, full_curve=True)
            va = self.segment_metrics(sig, self.split.val_start, self.split.val_end, full_curve=True)
        oo = self.segment_metrics(sig, self.split.oos_start, self.split.oos_end, full_curve=True)

        # Full chronological equity curve across [0, n_bars)
        _, full_net, _ = self._simulate_slice_returns(sig, 0, self.n_bars)
        full_eq = _daily_to_equity(full_net)

        # By-year summary across full window
        by_year = self._by_year_summary(sig, full_net)

        # Library similarity (top 3 most similar existing factors, evaluated on Train+Val+OOS)
        lib_matches: list[dict[str, Any]] = []
        max_lib_corr = 0.0
        max_lib_key: Optional[str] = None
        for lib in self.library_signals:
            sc = _fast_signal_corr(sig, lib['signal'], mode=self.config.mode, min_cs=self.min_cs)
            if not math.isfinite(sc):
                continue
            abs_sc = abs(sc)
            if abs_sc > max_lib_corr:
                max_lib_corr = abs_sc
                max_lib_key = lib['key']
            lib_matches.append({
                'key': lib['key'],
                'label': lib['label'],
                'category': lib['category'],
                'signal_corr': round(sc, 4),
                'redundant': bool(abs_sc >= self.config.max_corr),
            })
        lib_matches.sort(key=lambda r: abs(r['signal_corr']), reverse=True)

        # Determine OOS retention & honest status badge
        tr_icir = tr['rank_icir'] or 0.0
        oo_icir = oo['rank_icir']
        oo_ic = oo['rank_ic_mean']
        oo_to = oo['ann_turnover'] or 0.0
        oos_retention = (oo_icir / tr_icir) if (oo_icir is not None and abs(tr_icir) > 1e-6) else None

        if status_override:
            status = status_override
        elif self.config.exclude_library_redundant and max_lib_corr >= self.config.max_corr:
            status = 'high_corr'
        elif oo_to > self.config.max_turnover * 1.25:
            status = 'high_turnover'
        elif oo_ic is None or oo_ic <= 0.0 or (oo_icir is not None and oo_icir < 0.05):
            status = 'oos_decay'
        else:
            status = 'passed'

        tr_clean = {k: v for k, v in tr.items() if k not in ('net_daily', 'gross_daily')}
        va_clean = {k: v for k, v in va.items() if k not in ('net_daily', 'gross_daily')}
        oo_clean = {k: v for k, v in oo.items() if k not in ('net_daily', 'gross_daily')}

        return {
            'id': cand_id,
            'rank': rank,
            'expr': cand['expr'],
            'direction': cand['direction'],
            'source': source,
            'status': status,
            'explanation_zh': explain_expr(node, lang='zh'),
            'explanation_en': explain_expr(node, lang='en'),
            'ast': ast_to_dict(node),
            'stats': cand['stats'],
            'train': tr_clean,
            'val': va_clean,
            'val_folds': val_folds_summary,
            'oos': oo_clean,
            'oos_retention': _safe_float(oos_retention) if oos_retention is not None else None,
            'fdr_q': fdr_q,
            'max_lib_corr': round(max_lib_corr, 4),
            'max_lib_key': max_lib_key,
            'most_similar_lib': lib_matches[:3],
            'equity': _safe_series(full_eq),
            'by_year': by_year,
        }

    def _by_year_summary(self, sig: np.ndarray, full_net: np.ndarray) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.config.mode == 'cs':
            ic_all = _fast_cs_rank_ic_series(sig, self.fwd, min_cs=self.min_cs)
        else:
            ic_all = None

        for yr in sorted(set(int(y) for y in self.years_arr)):
            ym = self.years_arr == yr
            n_b = int(np.sum(ym))
            if n_b < 5:
                continue
            if self.config.mode == 'cs' and ic_all is not None:
                y_ic = ic_all[ym]
                ok = y_ic[np.isfinite(y_ic)]
                ic_m = float(np.mean(ok)) if len(ok) else math.nan
                ic_sd = float(np.std(ok, ddof=1)) if len(ok) > 1 else math.nan
                icir = (ic_m / ic_sd) if (math.isfinite(ic_sd) and ic_sd > 1e-12) else math.nan
            else:
                s_ics = _fast_ts_rank_ics(sig[:, ym], self.fwd[:, ym], min_obs=8)
                ok = s_ics[np.isfinite(s_ics)]
                ic_m = float(np.mean(ok)) if len(ok) else math.nan
                icir = math.nan
            pm = _curve_metrics(full_net[ym], self.bpy, span_bars=n_b)
            out.append({
                'year': yr,
                'rank_ic_mean': _safe_float(ic_m),
                'rank_icir': _safe_float(icir),
                'ann_return': _safe_float(pm['annualized_return']),
                'sharpe_ratio': _safe_float(pm['sharpe_ratio']),
            })
        return out


def _aggregate_fold_metrics(folds: Sequence[dict[str, Any]]) -> dict[str, Any]:
    keys = ('rank_ic_mean', 'rank_icir', 'nw_tstat', 'win_rate', 'net_sharpe', 'ann_return', 'max_drawdown', 'ann_turnover', 'coverage_pct')
    out: dict[str, Any] = {}
    for k in keys:
        vals = [f[k] for f in folds if f.get(k) is not None and math.isfinite(f[k])]
        if not vals:
            out[k] = None
        elif k in ('rank_icir', 'net_sharpe'):
            # Slight conservative blend of mean and worst fold to reward regime stability
            out[k] = float(0.75 * np.mean(vals) + 0.25 * np.min(vals))
        else:
            out[k] = float(np.mean(vals))
    return out


def _daily_to_equity(daily_ret: np.ndarray) -> np.ndarray:
    active = np.isfinite(daily_ret)
    if not np.any(active):
        return np.full_like(daily_ret, np.nan, dtype='float64')
    safe = np.where(active, np.clip(daily_ret, -0.999999, None), 0.0)
    eq = np.cumprod(1.0 + safe)
    first_idx = int(np.argmax(active))
    out = np.full_like(daily_ret, np.nan, dtype='float64')
    out[first_idx:] = eq[first_idx:]
    return out


# ---------------------------------------------------------------------
# Search space resolution & Template Grid generator
# ---------------------------------------------------------------------

def _resolve_search_space(config: MineConfig) -> Tuple[list[str], list[str], list[int]]:
    f_groups = set(config.feature_groups)
    o_groups = set(config.op_groups)
    if config.mode == 'ts':
        o_groups.discard('cross_section')

    features = [name for name, spec in FEATURES.items() if spec.group in f_groups]
    if not features:
        raise ValueError('At least one valid feature group must be selected')

    ops = [
        name for name, spec in OPERATORS.items()
        if spec.group in o_groups and not (spec.cs_only and config.mode == 'ts')
    ]
    if not ops:
        raise ValueError('At least one valid operator group must be selected')

    windows = sorted({int(w) for w in config.windows if 2 <= int(w) <= 252})
    if not windows:
        windows = list(DEFAULT_WINDOWS)
    return features, ops, windows


def _generate_templates(
    features: Sequence[str],
    ops: Sequence[str],
    windows: Sequence[int],
    mode: Literal['cs', 'ts'],
) -> list[ExprNode]:
    """Generate curated 1st- and 2nd-order CTA templates within the active search space."""
    fset = set(features)
    oset = set(ops)
    exprs: list[str] = []

    def _add(text: str) -> None:
        exprs.append(text)

    # 1. Price momentum, trend, breakout, vol compression, skewness
    if 'close' in fset:
        for w in windows:
            if 'ts_returns' in oset:
                _add(f'ts_returns(close, {w})')
            if 'ts_zscore' in oset and w >= 5:
                _add(f'ts_zscore(close, {w})')
            if 'ts_rank_pct' in oset and w >= 5:
                _add(f'ts_rank_pct(close, {w})')
            if {'ts_slope', 'div'}.issubset(oset) and w >= 5:
                _add(f'div(ts_slope(close, {w}), close)')
            if {'ts_sma', 'ts_std', 'sub', 'div'}.issubset(oset) and w >= 5:
                _add(f'div(close - ts_sma(close, {w}), ts_std(close, {w}))')
            if {'ts_returns', 'ts_std', 'div'}.issubset(oset) and 'ret1' in fset and w >= 5:
                _add(f'div(ts_returns(close, {w}), ts_std(ret1, {w}))')
            if {'ts_min', 'ts_max', 'sub', 'div'}.issubset(oset) and 'high' in fset and 'low' in fset and w >= 5:
                _add(f'div(close - ts_min(low, {w}), ts_max(high, {w}) - ts_min(low, {w}))')
            if {'ts_argmax', 'ts_argmin', 'sub'}.issubset(oset) and 'high' in fset and 'low' in fset and w >= 5:
                _add(f'ts_argmax(high, {w}) - ts_argmin(low, {w})')

        # Dual-window EWMAC & Vol compression pairs
        for i, w1 in enumerate(windows):
            for w2 in windows[i + 1:]:
                if w2 < w1 * 2:
                    continue
                if {'ts_ema', 'sub', 'div', 'ts_std', 'mul'}.issubset(oset) and 'ret1' in fset:
                    _add(f'div(ts_ema(close, {w1}) - ts_ema(close, {w2}), ts_std(ret1, {w2}) * close)')
                if {'ts_std', 'div'}.issubset(oset) and 'ret1' in fset and w1 >= 5:
                    _add(f'div(ts_std(ret1, {w1}), ts_std(ret1, {w2}))')

    if 'ret1' in fset:
        for w in windows:
            if 'ts_skew' in oset and w >= 10:
                _add(f'-ts_skew(ret1, {w})')
            if 'ts_ir' in oset and w >= 10:
                _add(f'ts_ir(ret1, {w})')
            if 'ts_decay_linear' in oset and w >= 5:
                _add(f'ts_decay_linear(ret1, {w})')
            if 'ts_ema' in oset and w >= 5:
                _add(f'ts_ema(ret1, {w})')
            if {'tanh', 'ts_zscore', 'ts_sma'}.issubset(oset) and w >= 10:
                _add(f'ts_sma(tanh(ts_zscore(ret1, 20)), {w})')

    if 'vwap_wedge' in fset:
        for w in windows:
            if 'ts_ema' in oset and w >= 10:
                _add(f'ts_ema(vwap_wedge, {w})')
            if 'ts_ir' in oset and w >= 10:
                _add(f'ts_ir(vwap_wedge, {w})')
            if {'ts_resid', 'ts_ema'}.issubset(oset) and 'ret1' in fset and w >= 10:
                _add(f'ts_ema(ts_resid(vwap_wedge, ret1, {max(20, w)}), {w})')
            if {'div', 'ts_ema'}.issubset(oset) and 'hl_range' in fset and w >= 10:
                _add(f'ts_ema(div(vwap_wedge, ts_ema(hl_range, 20)), {w})')

    if 'overnight_ret' in fset:
        for w in windows:
            if 'ts_sma' in oset and w >= 10:
                _add(f'-ts_sma(overnight_ret, {w})')
            if {'ts_resid', 'ts_ema'}.issubset(oset) and 'ret1' in fset and w >= 10:
                _add(f'-ts_ema(ts_resid(overnight_ret, ret1, {max(20, w)}), {w})')

    if 'close_pos' in fset:
        for w in windows:
            if 'ts_sma' in oset:
                _add(f'ts_sma(close_pos, {w})')
            if 'ts_ema' in oset:
                _add(f'ts_ema(close_pos, {w})')

    if 'hl_range' in fset:
        for w in windows:
            if 'ts_zscore' in oset and w >= 5:
                _add(f'ts_zscore(hl_range, {w})')

    # 2. Volume & Open Interest flow
    if 'oi' in fset:
        for w in windows:
            if 'ts_zscore' in oset and w >= 5:
                _add(f'ts_zscore(oi, {w})')
            if {'sign', 'ts_returns', 'ts_zscore', 'mul'}.issubset(oset) and 'close' in fset and w >= 5:
                _add(f'mul(sign(ts_returns(close, {w})), ts_zscore(oi, {w}))')
    if 'oi_chg' in fset:
        for w in windows:
            if 'ts_sma' in oset:
                _add(f'ts_sma(oi_chg, {w})')
            if 'ts_corr' in oset and 'ret1' in fset and w >= 10:
                _add(f'ts_corr(ret1, oi_chg, {w})')
    if 'vol_chg' in fset:
        for w in windows:
            if 'ts_corr' in oset and 'ret1' in fset and w >= 10:
                _add(f'ts_corr(ret1, vol_chg, {w})')
    if 'vol_oi_ratio' in fset:
        for w in windows:
            if 'ts_zscore' in oset and w >= 5:
                _add(f'ts_zscore(vol_oi_ratio, {w})')
            if 'ts_corr' in oset and 'close_pos' in fset and w >= 10:
                _add(f'ts_corr(close_pos, vol_oi_ratio, {w})')
    if 'amihud' in fset:
        for w in windows:
            if 'ts_zscore' in oset and w >= 10:
                _add(f'ts_zscore(amihud, {w})')
            if 'ts_sma' in oset and w >= 10:
                _add(f'ts_sma(amihud, {w})')

    # 3. Term structure (carry, basis_ret, far_ret)
    if 'carry' in fset:
        _add('carry')
        for w in windows:
            if 'ts_ema' in oset:
                _add(f'ts_ema(carry, {w})')
            if 'ts_zscore' in oset and w >= 5:
                _add(f'ts_zscore(carry, {w})')
            if 'ts_ir' in oset and w >= 20:
                _add(f'ts_ir(carry, {w})')
            if 'ts_delta' in oset:
                _add(f'ts_delta(carry, {w})')
            if 'ts_decay_linear' in oset:
                _add(f'ts_decay_linear(carry, {w})')
            if {'div', 'ts_std'}.issubset(oset) and 'ret1' in fset and w >= 5:
                _add(f'div(carry, ts_std(ret1, {w}))')
            if mode == 'cs' and {'cs_rank', 'add', 'ts_returns'}.issubset(oset) and 'close' in fset:
                _add(f'cs_rank(carry) + cs_rank(ts_returns(close, {w}))')
    if 'basis_ret' in fset:
        for w in windows:
            if 'ts_sma' in oset:
                _add(f'ts_sma(basis_ret, {w})')
            if 'ts_ema' in oset:
                _add(f'ts_ema(basis_ret, {w})')
            if 'ts_ir' in oset and w >= 10:
                _add(f'ts_ir(basis_ret, {w})')
            if 'ts_decay_linear' in oset:
                _add(f'ts_decay_linear(basis_ret, {w})')
            if 'ts_zscore' in oset and w >= 5:
                _add(f'ts_zscore(basis_ret, {w})')
    if 'far_ret' in fset:
        for w in windows:
            if 'ts_ir' in oset and w >= 10:
                _add(f'ts_ir(far_ret, {w})')
            if {'ts_resid', 'ts_ir'}.issubset(oset) and 'basis_ret' in fset and w >= 20:
                _add(f'ts_ir(ts_resid(far_ret, basis_ret, {w}), {w})')

    # Parse, validate, and deduplicate by canonical string
    seen: set[str] = set()
    nodes: list[ExprNode] = []
    for text in exprs:
        try:
            node = parse_expr(text, mode=mode)
        except ExprError:
            continue
        if not _is_dimensionally_sound(node) or not _is_structurally_clean(node):
            continue
        c = canonical_expr(node)
        if c not in seen:
            seen.add(c)
            nodes.append(node)
    return nodes


# ---------------------------------------------------------------------
# Strongly-Typed Genetic Programming engine (pure Python)
# ---------------------------------------------------------------------

def _valid_windows_for(op_name: str, windows: Sequence[int]) -> list[int]:
    spec = OPERATORS[op_name]
    valid = [w for w in windows if spec.min_window <= w <= spec.max_window]
    if not valid:
        valid = [max(spec.min_window, min(spec.max_window, windows[0]))]
    return valid


def _stationary_features(features: Sequence[str]) -> list[str]:
    stat = [f for f in features if _FEATURE_DIMS.get(f, (0, 0)) == (0, 0)]
    return stat if stat else list(features)


def _random_typed_tree(
    rng: random.Random,
    features: Sequence[str],
    ops: Sequence[str],
    windows: Sequence[int],
    max_depth: int,
    *,
    grow: bool = True,
    allow_raw_levels: bool = False,
    positive_only: bool = False,
) -> ExprNode:
    stat_feats = _stationary_features(features)
    if max_depth <= 1 or (grow and rng.random() < 0.25):
        if positive_only:
            pos = [f for f in features if f in _POSITIVE_FEATURES]
            pool = pos if pos else list(features)
        else:
            pool = features if allow_raw_levels else stat_feats
        return FeatureNode(rng.choice(pool))

    op_name = rng.choice(ops)
    spec = OPERATORS[op_name]
    child_allow_raw = op_name in _STATIONARIZING_UNARY_TS_OPS
    child_pos_only = op_name == 'ts_returns'
    args: list[ExprNode] = []
    for idx, arg_t in enumerate(spec.arg_types):
        if arg_t == 'panel':
            if child_pos_only and idx == 0:
                pos = [f for f in features if f in _POSITIVE_FEATURES]
                args.append(FeatureNode(rng.choice(pos if pos else list(features))))
            else:
                args.append(
                    _random_typed_tree(
                        rng,
                        features,
                        ops,
                        windows,
                        max_depth - 1,
                        grow=grow,
                        allow_raw_levels=(child_allow_raw and idx == 0),
                    )
                )
        elif arg_t == 'window':
            args.append(WindowNode(rng.choice(_valid_windows_for(op_name, windows))))
        elif arg_t == 'scalar':
            args.append(ScalarNode(rng.choice(_SCALAR_CHOICES)))
    return OpNode(op_name, tuple(args))


def _panel_paths(node: ExprNode) -> list[Tuple[int, ...]]:
    """Return index paths to every panel-typed node in ``node``."""
    paths: list[Tuple[int, ...]] = []

    def _walk(n: ExprNode, path: Tuple[int, ...]) -> None:
        if n.expr_type == 'panel':
            paths.append(path)
        if isinstance(n, OpNode):
            for idx, a in enumerate(n.args):
                _walk(a, path + (idx,))

    _walk(node, ())
    return paths


def _get_at(node: ExprNode, path: Tuple[int, ...]) -> ExprNode:
    cur = node
    for idx in path:
        assert isinstance(cur, OpNode)
        cur = cur.args[idx]
    return cur


def _replace_at(node: ExprNode, path: Tuple[int, ...], replacement: ExprNode) -> ExprNode:
    if not path:
        return replacement
    assert isinstance(node, OpNode)
    idx = path[0]
    new_args = list(node.args)
    new_args[idx] = _replace_at(node.args[idx], path[1:], replacement)
    return OpNode(node.op, tuple(new_args))


def _crossover(
    rng: random.Random,
    parent_a: ExprNode,
    parent_b: ExprNode,
    max_depth: int,
    max_nodes: int,
    *,
    max_lookback: Optional[int] = None,
) -> ExprNode:
    pa = _panel_paths(parent_a)
    pb = _panel_paths(parent_b)
    if not pa or not pb:
        return parent_a
    for _ in range(8):
        path_a = rng.choice(pa)
        sub_b = _get_at(parent_b, rng.choice(pb))
        child = _replace_at(parent_a, path_a, sub_b)
        st = expr_stats(child)
        if (
            st['depth'] <= max_depth
            and st['nodes'] <= max_nodes
            and _is_dimensionally_sound(child)
            and _is_structurally_clean(child, max_lookback=max_lookback)
        ):
            return child
    return parent_a


def _mutate(
    rng: random.Random,
    node: ExprNode,
    features: Sequence[str],
    ops: Sequence[str],
    windows: Sequence[int],
    max_depth: int,
    max_nodes: int,
    *,
    max_lookback: Optional[int] = None,
) -> ExprNode:
    roll = rng.random()
    # 1. Window perturbation (40%): shift an existing window to a nearby value
    if roll < 0.40:
        win_locs: list[Tuple[Tuple[int, ...], str, int]] = []

        def _find_wins(n: ExprNode, path: Tuple[int, ...], parent_op: Optional[str]) -> None:
            if isinstance(n, WindowNode) and parent_op is not None:
                win_locs.append((path, parent_op, n.value))
            elif isinstance(n, OpNode):
                for idx, a in enumerate(n.args):
                    _find_wins(a, path + (idx,), n.op)

        _find_wins(node, (), None)
        if win_locs:
            path, parent_op, cur_w = rng.choice(win_locs)
            valid = _valid_windows_for(parent_op, windows)
            others = [w for w in valid if w != cur_w]
            if others:
                cand_w = _replace_at(node, path, WindowNode(rng.choice(others)))
                if _is_structurally_clean(cand_w, max_lookback=max_lookback):
                    return cand_w

    # 2. Point operator / feature replacement (30%): preserve exact arity & arg_types
    if roll < 0.70:
        paths = _panel_paths(node)
        if paths:
            path = rng.choice(paths)
            target = _get_at(node, path)
            if isinstance(target, FeatureNode):
                t_dim = _FEATURE_DIMS.get(target.name, (0, 0))
                same_dim = [f for f in features if f != target.name and _FEATURE_DIMS.get(f, (0, 0)) == t_dim]
                others = same_dim if same_dim else [f for f in _stationary_features(features) if f != target.name]
                if others:
                    cand_m = _replace_at(node, path, FeatureNode(rng.choice(others)))
                    if _is_dimensionally_sound(cand_m) and _is_structurally_clean(cand_m, max_lookback=max_lookback):
                        return cand_m
            elif isinstance(target, OpNode):
                t_spec = OPERATORS[target.op]
                same_sig = [
                    o for o in ops
                    if o != target.op and OPERATORS[o].arg_types == t_spec.arg_types
                ]
                if same_sig:
                    new_op = rng.choice(same_sig)
                    new_spec = OPERATORS[new_op]
                    new_args = list(target.args)
                    for idx, a in enumerate(new_args):
                        if isinstance(a, WindowNode) and not (new_spec.min_window <= a.value <= new_spec.max_window):
                            new_args[idx] = WindowNode(rng.choice(_valid_windows_for(new_op, windows)))
                    cand_m = _replace_at(node, path, OpNode(new_op, tuple(new_args)))
                    if _is_dimensionally_sound(cand_m) and _is_structurally_clean(cand_m, max_lookback=max_lookback):
                        return cand_m

    # 3. Subtree mutation (30%): replace random panel subtree within depth budget
    paths = _panel_paths(node)
    if not paths:
        return node
    for _ in range(8):
        path = rng.choice(paths)
        rem_depth = max(1, max_depth - len(path))
        sub = _random_typed_tree(rng, features, ops, windows, min(rem_depth, 3), grow=True)
        child = _replace_at(node, path, sub)
        st = expr_stats(child)
        if (
            st['depth'] <= max_depth
            and st['nodes'] <= max_nodes
            and _is_dimensionally_sound(child)
            and _is_structurally_clean(child, max_lookback=max_lookback)
        ):
            return child
    return node


# ---------------------------------------------------------------------
# Pool selection & composite equity builder
# ---------------------------------------------------------------------

def _select_diverse_pool(
    candidates: list[dict[str, Any]],
    evaluator: FastFitnessEvaluator,
    *,
    top_k: int,
    max_corr: float,
    exclude_library_redundant: bool,
) -> list[dict[str, Any]]:
    """Select Top-K candidates strictly on Val fitness with correlation & structural diversity."""
    # Sort strictly by Val fitness (tie-break by Train fitness, then shorter tree)
    ranked = sorted(
        candidates,
        key=lambda c: (
            c['val_fitness'],
            c['train_fitness'],
            -c['stats']['nodes'],
        ),
        reverse=True,
    )

    selected: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    tr_va_end = evaluator.split.val_end

    for cand in ranked:
        if len(selected) >= top_k:
            break
        # Reject clearly broken Val signals (wrong sign on Val)
        va_ic = cand['val']['rank_ic_mean']
        if va_ic is None or va_ic <= 0.0:
            overflow.append({**cand, '_status_hint': 'oos_decay'})
            continue

        # Structural near-duplicate check against already selected pool
        too_similar_ast = any(subtree_jaccard(cand['node'], s['node']) >= 0.85 for s in selected)
        if too_similar_ast:
            continue

        # Behavioral correlation check strictly on Train+Val (zero OOS peeking!)
        sig_in = cand['signal'][:, :tr_va_end]
        redundant_pool = False
        for s in selected:
            c = _fast_signal_corr(
                sig_in, s['signal'][:, :tr_va_end], mode=evaluator.config.mode, min_cs=evaluator.min_cs,
            )
            if math.isfinite(c) and abs(c) >= max_corr:
                redundant_pool = True
                break
        if redundant_pool:
            continue

        redundant_lib = False
        if exclude_library_redundant and evaluator.library_signals:
            for lib in evaluator.library_signals:
                c = _fast_signal_corr(
                    sig_in, lib['signal'][:, :tr_va_end], mode=evaluator.config.mode, min_cs=evaluator.min_cs,
                )
                if math.isfinite(c) and abs(c) >= max_corr:
                    redundant_lib = True
                    break
        if redundant_lib:
            overflow.append({**cand, '_status_hint': 'high_corr'})
            continue

        selected.append(cand)

    # If strict filter yields fewer than top_k, fill remaining slots with clearly tagged borderline items
    # so the researcher can see why candidates were flagged instead of getting an empty table.
    if len(selected) < min(top_k, 8) and overflow:
        for cand in overflow:
            if len(selected) >= min(top_k, 8):
                break
            if any(cand['canonical'] == s['canonical'] for s in selected):
                continue
            selected.append(cand)

    return selected


def _build_pool_composite(
    selected_cands: list[dict[str, Any]],
    audited: list[dict[str, Any]],
    evaluator: FastFitnessEvaluator,
) -> dict[str, Any]:
    """Compute equal-weighted composite signal & 3-phase equity for OOS-passing pool factors."""
    passed_sigs = [
        cand['signal']
        for cand, aud in zip(selected_cands, audited)
        if aud['status'] == 'passed'
    ]
    if not passed_sigs and selected_cands:
        passed_sigs = [selected_cands[0]['signal']]

    if not passed_sigs:
        return {
            'n_factors': 0,
            'dates': evaluator.dates_str,
            'equity': [None] * evaluator.n_bars,
            'train': {},
            'val': {},
            'oos': {},
        }

    stack = np.stack(passed_sigs, axis=0)
    finite = np.isfinite(stack)
    cnt = finite.sum(axis=0)
    comp = np.where(cnt > 0, np.where(finite, stack, 0.0).sum(axis=0) / np.maximum(cnt, 1), np.nan)

    if evaluator.split.split_mode == 'walk_forward' and len(evaluator.split.folds) > 1:
        tr = _aggregate_fold_metrics([
            evaluator.segment_metrics(comp, f.train_start, f.train_end) for f in evaluator.split.folds
        ])
        va = _aggregate_fold_metrics([
            evaluator.segment_metrics(comp, f.val_start, f.val_end) for f in evaluator.split.folds
        ])
    else:
        tr = evaluator.segment_metrics(comp, evaluator.split.train_start, evaluator.split.train_end)
        va = evaluator.segment_metrics(comp, evaluator.split.val_start, evaluator.split.val_end)
    oo = evaluator.segment_metrics(comp, evaluator.split.oos_start, evaluator.split.oos_end)
    _, full_net, _ = evaluator._simulate_slice_returns(comp, 0, evaluator.n_bars)
    full_eq = _daily_to_equity(full_net)
    return {
        'n_factors': len(passed_sigs),
        'dates': evaluator.dates_str,
        'equity': _safe_series(full_eq),
        'train': tr,
        'val': va,
        'oos': oo,
    }


def _build_pool_corr_matrices(
    selected_cands: list[dict[str, Any]],
    audited: list[dict[str, Any]],
    evaluator: FastFitnessEvaluator,
) -> dict[str, Any]:
    """Build pool-vs-pool and pool-vs-library signal correlation heatmaps."""
    labels = [f'#{a["rank"]}' for a in audited]
    k = len(selected_cands)
    pool_mat = np.full((k, k), np.nan, dtype='float64')
    for i in range(k):
        pool_mat[i, i] = 1.0
        for j in range(i + 1, k):
            c = _fast_signal_corr(
                selected_cands[i]['signal'],
                selected_cands[j]['signal'],
                mode=evaluator.config.mode,
                min_cs=evaluator.min_cs,
            )
            pool_mat[i, j] = pool_mat[j, i] = c

    lib_keys = [lib['key'] for lib in evaluator.library_signals]
    cross_mat = np.full((k, len(lib_keys)), np.nan, dtype='float64')
    for i in range(k):
        for j, lib in enumerate(evaluator.library_signals):
            cross_mat[i, j] = _fast_signal_corr(
                selected_cands[i]['signal'],
                lib['signal'],
                mode=evaluator.config.mode,
                min_cs=evaluator.min_cs,
            )

    return {
        'pool_keys': labels,
        'pool_corr': [[_safe_float(v) for v in row] for row in pool_mat],
        'library_keys': lib_keys,
        'library_corr': [[_safe_float(v) for v in row] for row in cross_mat],
    }


# ---------------------------------------------------------------------
# Unified Mining Entry Point
# ---------------------------------------------------------------------

def run_factor_mining(
    market: MarketData,
    config: MineConfig,
    *,
    progress_cb: Optional[Callable[[float, str, Optional[dict[str, Any]]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Execute Template Grid, Strongly-Typed GP, or Hybrid factor mining on ``market``."""
    t0 = time.perf_counter()
    if config.mode == 'cs' and len(market.symbols) < 2:
        raise ValueError('Cross-sectional (cs) mining requires at least 2 symbols')

    features, ops, windows = _resolve_search_space(config)
    split = build_time_splits(
        market.dates,
        horizon=config.horizon,
        split_mode=config.split_mode,
        train_ratio=config.train_ratio,
        val_ratio=config.val_ratio,
        val_start=config.val_start,
        oos_start=config.oos_start,
    )
    evaluator = FastFitnessEvaluator(market, config, split)
    rng = random.Random(int(config.seed))

    def _is_cancelled() -> bool:
        return bool(cancel_check and cancel_check())

    def _emit(pct: float, msg: str, snap: Optional[dict[str, Any]] = None) -> None:
        if progress_cb is not None:
            progress_cb(max(0.0, min(1.0, pct)), msg, snap)

    evaluated_by_canon: Dict[str, dict[str, Any]] = {}
    evolution: list[dict[str, Any]] = []
    early_stopped = False
    total_attempts = 0

    def _eval_node(node: ExprNode, source: str, pool_sigs: Sequence[np.ndarray] = ()) -> Optional[dict[str, Any]]:
        nonlocal total_attempts
        canon = canonical_expr(node)
        existing = evaluated_by_canon.get(canon)
        if existing is not None:
            return existing
        total_attempts += 1
        scored = evaluator.score_candidate(node, pool_signals=pool_sigs)
        if scored is not None:
            scored['source'] = source
            evaluated_by_canon[canon] = scored
        return scored

    # ---- Stage A: Template Grid (for 'template' and 'hybrid') ----
    template_results: list[dict[str, Any]] = []
    if config.method in ('template', 'hybrid'):
        templates = _generate_templates(features, ops, windows, config.mode)
        _emit(0.08, f'Evaluating {len(templates)} CTA templates')
        for idx, node in enumerate(templates):
            if _is_cancelled():
                early_stopped = True
                break
            res = _eval_node(node, 'template')
            if res is not None:
                template_results.append(res)
            if idx % 25 == 0 and templates:
                span = 0.72 if config.method == 'template' else 0.18
                _emit(0.08 + span * (idx / len(templates)), f'Template scan {idx + 1}/{len(templates)}')

        if template_results:
            tr_vals = [c['train']['rank_icir'] for c in template_results if c['train']['rank_icir'] is not None]
            va_vals = [c['val']['rank_icir'] for c in template_results if c['val']['rank_icir'] is not None]
            evolution.append({
                'gen': 0,
                'label': 'Templates',
                'evaluated': len(evaluated_by_canon),
                'cache_hit_rate': round(evaluator.eval_ctx.cache_hit_rate * 100.0, 1),
                'train_best': _safe_float(max(tr_vals)) if tr_vals else None,
                'val_best': _safe_float(max(va_vals)) if va_vals else None,
                'val_median': _safe_float(float(np.median(va_vals))) if va_vals else None,
            })

    # ---- Stage B: Strongly-Typed GP (for 'gp' and 'hybrid') ----
    if config.method in ('gp', 'hybrid') and not early_stopped:
        pop_size = max(20, int(config.population_size))
        n_gens = max(1, int(config.generations))
        max_depth = max(2, int(config.max_depth))
        max_nodes = max(6, int(config.max_nodes))
        tourn_k = max(2, min(int(config.tournament_size), pop_size))

        # Seed initial population with custom seeds, built-in CTA seeds, and top templates
        seed_nodes: list[Tuple[ExprNode, str]] = []
        for raw_seed in config.custom_seeds:
            try:
                seed_nodes.append((parse_expr(raw_seed, mode=config.mode), 'seed'))
            except ExprError:
                continue
        for raw_seed in _BUILTIN_SEED_EXPRS:
            try:
                n = parse_expr(raw_seed, mode=config.mode)
                st = expr_stats(n)
                if set(st['features']).issubset(features) and set(st['ops']).issubset(ops):
                    seed_nodes.append((n, 'seed'))
            except ExprError:
                continue
        if template_results:
            top_tpl = sorted(template_results, key=lambda c: c['train_fitness'], reverse=True)[: max(8, pop_size // 5)]
            for c in top_tpl:
                seed_nodes.append((c['node'], 'template'))

        population: list[dict[str, Any]] = []
        seen_pop: set[str] = set()
        for n, src in seed_nodes:
            if len(population) >= pop_size:
                break
            res = _eval_node(n, src)
            if res is not None and res['canonical'] not in seen_pop:
                seen_pop.add(res['canonical'])
                population.append(res)

        # Fill rest with Ramped Half-and-Half typed trees
        attempts = 0
        while len(population) < pop_size and attempts < pop_size * 6:
            attempts += 1
            if _is_cancelled():
                early_stopped = True
                break
            d = rng.randint(2, max_depth)
            n = _random_typed_tree(rng, features, ops, windows, d, grow=(attempts % 2 == 0))
            if expr_stats(n)['nodes'] > max_nodes:
                continue
            res = _eval_node(n, 'gp')
            if res is not None and res['canonical'] not in seen_pop:
                seen_pop.add(res['canonical'])
                population.append(res)

        base_pct = 0.28 if config.method == 'hybrid' else 0.10
        gp_span = 0.85 - base_pct

        # Maintain an active orthogonal reference pool from top train performers
        elite_count = max(2, int(pop_size * 0.12))

        def _tournament(pop: list[dict[str, Any]]) -> dict[str, Any]:
            k = min(tourn_k, len(pop))
            contenders = rng.sample(pop, k)
            return max(contenders, key=lambda item: item['train_fitness'])

        for gen in range(1, n_gens + 1):
            if _is_cancelled():
                early_stopped = True
                logger.info('Mining cancelled at generation %d/%d; preserving discovered pool.', gen, n_gens)
                break
            if not population:
                break

            population.sort(key=lambda c: c['train_fitness'], reverse=True)
            pool_sigs = [c['signal'] for c in population[: min(6, len(population))]] if config.use_pool_orthogonal else []

            next_pop: list[dict[str, Any]] = []
            seen_next: set[str] = set()
            for elite in population[:elite_count]:
                if elite['canonical'] not in seen_next:
                    seen_next.add(elite['canonical'])
                    next_pop.append(elite)

            gen_attempts = 0
            while len(next_pop) < pop_size and gen_attempts < pop_size * 4:
                gen_attempts += 1
                if gen_attempts % 16 == 0 and _is_cancelled():
                    early_stopped = True
                    break
                p1 = _tournament(population)['node']
                r = rng.random()
                if r < config.crossover_prob and len(population) >= 2:
                    p2 = _tournament(population)['node']
                    child = _crossover(rng, p1, p2, max_depth, max_nodes, max_lookback=evaluator.max_lookback)
                elif r < config.crossover_prob + config.mutation_prob:
                    child = _mutate(rng, p1, features, ops, windows, max_depth, max_nodes, max_lookback=evaluator.max_lookback)
                else:
                    child = _random_typed_tree(rng, features, ops, windows, rng.randint(2, max_depth), grow=True)

                if gen_attempts < pop_size * 2 and any(
                    subtree_jaccard(child, el['node']) >= 0.85 for el in next_pop[:elite_count]
                ):
                    continue
                res = _eval_node(child, 'gp', pool_sigs=pool_sigs)
                if res is not None and res['canonical'] not in seen_next:
                    seen_next.add(res['canonical'])
                    next_pop.append(res)

            if early_stopped:
                logger.info('Mining cancelled during generation %d/%d; preserving discovered pool.', gen, n_gens)
                break

            population = next_pop
            tr_ics = [c['train']['rank_icir'] for c in population if c['train']['rank_icir'] is not None]
            va_ics = [c['val']['rank_icir'] for c in population if c['val']['rank_icir'] is not None]
            top_va = sorted(va_ics, reverse=True)
            snap = {
                'gen': gen,
                'label': f'Gen {gen}',
                'evaluated': len(evaluated_by_canon),
                'cache_hit_rate': round(evaluator.eval_ctx.cache_hit_rate * 100.0, 1),
                'train_best': _safe_float(max(tr_ics)) if tr_ics else None,
                'val_best': _safe_float(top_va[0]) if top_va else None,
                'val_top5': _safe_float(float(np.mean(top_va[:5]))) if top_va else None,
                'val_median': _safe_float(float(np.median(va_ics))) if va_ics else None,
            }
            evolution.append(snap)
            best_v_str = f'{snap["val_best"]:.3f}' if snap['val_best'] is not None else '—'
            msg = (
                f'Gen {gen}/{n_gens} · {len(evaluated_by_canon)} unique exprs · '
                f'CSE cache {snap["cache_hit_rate"]:.0f}% · Val best ICIR {best_v_str}'
            )
            logger.info('%s', msg)
            _emit(base_pct + gp_span * (gen / n_gens), msg, snap)

    # ---- Stage C: Val Selection, One-Shot OOS Audit & BH-FDR ----
    _emit(0.90, 'Selecting diverse Top-K pool and running one-shot OOS audit')
    all_cands = list(evaluated_by_canon.values())
    selected = _select_diverse_pool(
        all_cands,
        evaluator,
        top_k=max(1, int(config.top_k)),
        max_corr=float(config.max_corr),
        exclude_library_redundant=bool(config.exclude_library_redundant),
    )

    # One-shot OOS audit
    raw_audited = [
        evaluator.full_candidate_audit(
            cand,
            cand_id=f'c{idx + 1}',
            rank=idx + 1,
            source=cand.get('source', config.method),
            status_override=cand.get('_status_hint'),
        )
        for idx, cand in enumerate(selected)
    ]

    # Compute one-sided BH-FDR across the Val-selected hypotheses tested on untouched OOS
    pvals = [_tstat_to_pvalue(a['oos'].get('nw_tstat')) for a in raw_audited]
    fdr_qs = _bh_fdr(pvals, total_hypotheses=max(1, len(raw_audited)))
    for a, q in zip(raw_audited, fdr_qs):
        a['fdr_q'] = q

    pool_composite = _build_pool_composite(selected, raw_audited, evaluator)
    corr_matrices = _build_pool_corr_matrices(selected, raw_audited, evaluator)

    passed_list = [a for a in raw_audited if a['status'] == 'passed']
    fdr_passed = sum(1 for a in passed_list if a['fdr_q'] is not None and a['fdr_q'] < 0.05)
    oos_icirs = [a['oos']['rank_icir'] for a in raw_audited if a['oos'].get('rank_icir') is not None]
    oos_sharpes = [a['oos']['net_sharpe'] for a in raw_audited if a['oos'].get('net_sharpe') is not None]
    retentions = [a['oos_retention'] for a in passed_list if a['oos_retention'] is not None]
    elapsed = round(time.perf_counter() - t0, 2)

    summary = {
        'mode': config.mode,
        'method': config.method,
        'split_mode': config.split_mode,
        'early_stopped': early_stopped,
        'candidates_count': len(raw_audited),
        'passed_count': len(passed_list),
        'fdr_passed_count': fdr_passed,
        'evaluated_unique': len(evaluated_by_canon),
        'total_attempts': total_attempts,
        'cache_hit_rate': round(evaluator.eval_ctx.cache_hit_rate * 100.0, 1),
        'elapsed_sec': elapsed,
        'best_oos_icir': _safe_float(max(oos_icirs)) if oos_icirs else None,
        'best_oos_sharpe': _safe_float(max(oos_sharpes)) if oos_sharpes else None,
        'pool_oos_sharpe': pool_composite['oos'].get('net_sharpe'),
        'pool_oos_icir': pool_composite['oos'].get('rank_icir'),
        'avg_oos_retention': _safe_float(float(np.mean(retentions))) if retentions else None,
        'max_corr': float(config.max_corr),
        'embargo': split.embargo,
    }

    report = {
        'mode': config.mode,
        'method': config.method,
        'horizon': int(config.horizon),
        'rebalance_days': int(config.rebalance_days),
        'preprocess': config.preprocess,
        'cost_bps': float(config.cost_bps),
        'ts_threshold': float(config.ts_threshold if config.mode == 'ts' else 0.0),
        'objective': config.objective,
        'max_corr': float(config.max_corr),
        'splits': split.dates_summary,
        'summary': summary,
        'evolution': evolution,
        'candidates': raw_audited,
        'pool_composite': pool_composite,
        'corr_matrices': corr_matrices,
    }
    _emit(1.0, 'Factor mining complete')
    return {'summary': summary, 'report': report}


# ---------------------------------------------------------------------
# Single-Expression Sandbox & Lazy Chart Preview Evaluation
# ---------------------------------------------------------------------

def evaluate_single_expression(
    market: MarketData,
    expr: str,
    *,
    mode: Literal['cs', 'ts'] = 'cs',
    split_mode: Literal['holdout', 'walk_forward'] = 'holdout',
    train_ratio: float = 0.60,
    val_ratio: float = 0.20,
    val_start: Optional[str] = None,
    oos_start: Optional[str] = None,
    horizon: int = 5,
    rebalance_days: int = 5,
    preprocess: str = 'auto',
    cost_bps: float = 2.0,
    vol_window: int = 20,
    ts_threshold: float = 0.0,
    direction_override: Optional[int] = None,
    preview_symbol: Optional[str] = None,
) -> dict[str, Any]:
    """Parse, validate, and evaluate one expression on Train/Val/OOS + optional symbol series."""
    if mode == 'cs' and len(market.symbols) < 2:
        raise ValueError('Cross-sectional (cs) evaluation requires at least 2 symbols')

    node = parse_expr(expr, mode=mode)
    cfg = MineConfig(
        mode=mode,
        method='template',
        split_mode=split_mode,
        train_ratio=train_ratio,
        val_ratio=val_ratio,
        val_start=val_start,
        oos_start=oos_start,
        horizon=horizon,
        rebalance_days=rebalance_days,
        preprocess=preprocess,
        cost_bps=cost_bps,
        vol_window=vol_window,
        ts_threshold=ts_threshold if mode == 'ts' else 0.0,
        exclude_library_redundant=False,
    )
    split = build_time_splits(
        market.dates,
        horizon=horizon,
        split_mode=split_mode,
        train_ratio=train_ratio,
        val_ratio=val_ratio,
        val_start=val_start,
        oos_start=oos_start,
    )
    evaluator = FastFitnessEvaluator(market, cfg, split)
    raw = evaluator.eval_ctx.evaluate(node).copy()
    sig_pos = evaluator._preprocess(raw)

    if direction_override in (1, -1):
        direction = int(direction_override)
    else:
        first_f = split.folds[0]
        tr_m = evaluator.segment_metrics(sig_pos, first_f.train_start, first_f.train_end)
        tr_ic = tr_m['rank_ic_mean']
        direction = 1 if (tr_ic is None or tr_ic >= 0.0) else -1

    raw_dir = raw if direction == 1 else -raw
    sig_dir = sig_pos if direction == 1 else -sig_pos
    cand = {
        'node': node,
        'expr': format_expr(node),
        'canonical': canonical_expr(node),
        'direction': direction,
        'stats': expr_stats(node),
        'signal': sig_dir,
    }
    audit = evaluator.full_candidate_audit(cand, cand_id='sandbox', rank=1, source='sandbox')
    out: dict[str, Any] = {
        'splits': split.dates_summary,
        'dates': evaluator.dates_str,
        'candidate': audit,
    }
    if preview_symbol:
        sym = preview_symbol.upper()
        if sym in evaluator.ctx.symbols:
            si = evaluator.ctx.symbol_index(sym)
            out['preview_series'] = {
                'symbol': sym,
                'dates': evaluator.dates_str,
                'raw': _safe_series(raw_dir[si]),
                'signal': _safe_series(sig_dir[si]),
            }
    return out
