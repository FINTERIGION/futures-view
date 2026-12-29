"""Vectorized CTA factor evaluation engine (CS + TS, synthesis, correlation, redundancy).

Evaluates single or composite factors directly on ``MarketData`` without
integer-lot or margin distortion, while aligning forward returns to
``core.engine.Engine``'s exact execution timing:

- Signals are computed after bar ``t`` close (strictly causal).
- Positions enter at bar ``t + 1`` OPEN on the active physical contract.
- Daily returns ``r_oo[:, k]`` measure physical within-contract open-to-open
  returns from bar ``k`` OPEN to bar ``k + 1`` OPEN (zero roll-gap bias,
  matching ``Engine``'s roll-at-open accounting).
"""

from __future__ import annotations

import logging
import math
from typing import Any, Callable, Literal, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from core.factor_ops import (
    cs_rank,
    cs_rank_1d,
    preprocess_factor,
    ts_ewma_vol,
    ts_rank_pct,
    ts_returns,
)
from core.market import MarketData
from core.params import validated_overrides
from factors import discover_factors, load_registered_factor, parse_factor_spec
from factors.base import FactorContext, describe_errors, evaluate_factor_matrix

__all__ = [
    'DEFAULT_HORIZONS',
    'REDUNDANCY_THRESHOLD',
    'compute_open_to_open_returns',
    'compute_roll_mask',
    'compute_forward_returns',
    'newey_west_tstat',
    'spearman_1d',
    'pearson_1d',
    'synthesize_factors',
    'compute_correlation_matrix',
    'check_library_redundancy',
    'run_factor_evaluation',
]

logger = logging.getLogger('core.factor_eval')

DEFAULT_HORIZONS: Tuple[int, ...] = (1, 5, 10, 20)
REDUNDANCY_THRESHOLD: float = 0.70


# ---------------------------------------------------------------------
# Physical within-contract open-to-open returns & forward returns
# ---------------------------------------------------------------------

def compute_open_to_open_returns(market: MarketData) -> np.ndarray:
    """Exact physical-contract daily open-to-open return ``r_oo[s, k]``.

    ``r_oo[s, k]`` is the simple return earned by entering product ``s``'s
    active contract at bar ``k`` OPEN and exiting/rolling it at bar ``k + 1``
    OPEN. Matches ``core.engine.Engine``'s roll-at-open execution:
    - Same contract prints on bar ``k + 1`` -> ``open[k+1] / open[k] - 1``.
    - Contract does not print on ``k + 1`` (dark / delisted) -> stranded-roll
      fallback ``settle[k] / open[k] - 1`` (or ``close[k] / open[k] - 1``).
    - Final bar ``n_bars - 1`` -> ``NaN`` (no next open yet).
    """
    n_syms = len(market.symbols)
    n_bars = market.n_bars
    r_oo = np.full((n_syms, n_bars), np.nan, dtype='float64')
    if n_syms == 0 or n_bars < 2:
        return r_oo

    for si, sym in enumerate(market.symbols):
        panel = market.products[sym]
        cbb = panel.contract_by_bar
        for k in range(n_bars - 1):
            code = cbb[k]
            if not code:
                continue
            cs = panel.contracts.get(code)
            if cs is None or not len(cs.live_bars):
                continue
            pos = int(np.searchsorted(cs.live_bars, k))
            if pos >= len(cs.live_bars) or cs.live_bars[pos] != k:
                continue
            open_k = float(cs.ohlcv[pos, 0])
            if not (math.isfinite(open_k) and open_k > 0.0):
                continue
            # Prefer exact next-bar open on the SAME physical contract.
            if pos + 1 < len(cs.live_bars):
                next_bar = int(cs.live_bars[pos + 1])
                next_open = float(cs.ohlcv[pos + 1, 0])
                if math.isfinite(next_open) and next_open > 0.0:
                    if next_bar == k + 1:
                        r_oo[si, k] = next_open / open_k - 1.0
                        continue
                    # Product was dark on intermediate union-calendar bar(s) before
                    # resuming on the same physical contract: preserve the full
                    # open-to-open move across the gap without double-counting.
                    if next_bar > k + 1 and all(not cbb[j] for j in range(k + 1, next_bar)):
                        r_oo[si, k] = next_open / open_k - 1.0
                        continue
            # Fallback if contract went dark/expired while another leg took over.
            settle_k = float(cs.ohlcv[pos, 4])
            if not (math.isfinite(settle_k) and settle_k > 0.0):
                settle_k = float(cs.ohlcv[pos, 3])
            if math.isfinite(settle_k) and settle_k > 0.0:
                r_oo[si, k] = settle_k / open_k - 1.0
    return r_oo


def compute_roll_mask(market: MarketData) -> np.ndarray:
    """Boolean mask ``roll_mask[s, k]`` marking bars where active contract switched.

    True on bar ``k`` iff product ``s`` has a non-empty active contract on ``k``
    that differs from its most recent prior non-empty active contract. On those
    bars, maintaining an existing position requires closing the outgoing leg and
    opening the incoming leg at ``k`` OPEN.
    """
    n_syms = len(market.symbols)
    n_bars = market.n_bars
    mask = np.zeros((n_syms, n_bars), dtype=bool)
    if n_syms == 0 or n_bars < 2:
        return mask
    for si, sym in enumerate(market.symbols):
        cbb = market.products[sym].contract_by_bar
        prev_live = ''
        for k in range(n_bars):
            code = cbb[k]
            if not code:
                continue
            if prev_live and code != prev_live:
                mask[si, k] = True
            prev_live = code
    return mask


def compute_forward_returns(r_oo: np.ndarray, horizon: int) -> np.ndarray:
    """Compounded ``horizon``-bar forward return aligned to signal bar ``t``.

    At signal bar ``t``, entry is at bar ``t + 1`` OPEN and exit is at bar
    ``t + 1 + horizon`` OPEN: ``prod_{k=t+1..t+horizon} (1 + r_oo[s, k]) - 1``.
    Requires ``r_oo[s, t + 1]`` to be finite (cannot enter on a dark bar);
    internal missing days within the holding window are treated as 0% flat
    carry, and if fewer than half the holding bars printed the forward return
    is masked ``NaN``.
    """
    if horizon <= 0:
        raise ValueError(f'horizon must be positive, got {horizon}')
    n_syms, n_bars = r_oo.shape
    fwd = np.full((n_syms, n_bars), np.nan, dtype='float64')
    if n_bars <= horizon + 1:
        return fwd

    valid = np.isfinite(r_oo) & (r_oo > -0.999999)
    log1p = np.where(valid, np.log1p(np.where(valid, r_oo, 0.0)), 0.0)
    csum = np.concatenate(
        [np.zeros((n_syms, 1), dtype='float64'), np.cumsum(log1p, axis=1)],
        axis=1,
    )
    ccnt = np.concatenate(
        [np.zeros((n_syms, 1), dtype='int64'), np.cumsum(valid.astype('int64'), axis=1)],
        axis=1,
    )

    max_t = n_bars - horizon - 1
    # Window for signal bar t is k in [t+1, t+1+horizon)
    win_log = csum[:, 1 + horizon:1 + horizon + max_t] - csum[:, 1:1 + max_t]
    win_cnt = ccnt[:, 1 + horizon:1 + horizon + max_t] - ccnt[:, 1:1 + max_t]
    entry_ok = valid[:, 1:1 + max_t]
    min_req = max(1, (horizon + 1) // 2)
    ok = entry_ok & (win_cnt >= min_req)
    fwd[:, :max_t] = np.where(ok, np.expm1(win_log), np.nan)
    return fwd


# ---------------------------------------------------------------------
# Statistical primitives (Spearman, Pearson, Newey-West, curve metrics)
# ---------------------------------------------------------------------

def pearson_1d(a: np.ndarray, b: np.ndarray, *, min_obs: int = 3) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    n = int(ok.sum())
    if n < min_obs:
        return math.nan
    xa = a[ok] - float(np.mean(a[ok]))
    xb = b[ok] - float(np.mean(b[ok]))
    denom = math.sqrt(float(np.dot(xa, xa) * np.dot(xb, xb)))
    if denom <= 1e-18:
        return math.nan
    return float(np.dot(xa, xb) / denom)


def spearman_1d(a: np.ndarray, b: np.ndarray, *, min_obs: int = 3) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    n = int(ok.sum())
    if n < min_obs:
        return math.nan
    ra = cs_rank_1d(a[ok], center=False)
    rb = cs_rank_1d(b[ok], center=False)
    return pearson_1d(ra, rb, min_obs=min_obs)


def newey_west_tstat(series: np.ndarray, max_lag: int = 0) -> float:
    """Autocorrelation-consistent Newey-West t-statistic (Bartlett kernel).

    Preserves original calendar index spacing when computing lag-``l``
    autocovariances so internal ``NaN`` gaps (e.g. flat/neutral days) are never
    stitched into spurious lag-1 pairs.
    """
    arr = np.asarray(series, dtype='float64')
    valid = np.isfinite(arr)
    n = int(valid.sum())
    if n < 3:
        return math.nan
    mu = float(np.mean(arr[valid]))
    e = np.where(valid, arr - mu, 0.0)
    gamma0 = float(np.dot(e, e) / n)
    if gamma0 <= 1e-18:
        return math.nan
    lag = min(max(0, int(max_lag)), len(arr) - 1, n - 2)
    lrv = gamma0
    for l in range(1, lag + 1):
        w = 1.0 - float(l) / float(lag + 1)
        gamma_l = float(np.dot(e[l:], e[:-l]) / n)
        lrv += 2.0 * w * gamma_l
    if lrv <= 1e-18:
        lrv = gamma0
    # Finite-sample degrees-of-freedom adjustment so max_lag=0 equals the exact
    # ddof=1 one-sample Student t-statistic while preserving positive semi-definiteness.
    lrv *= float(n) / float(n - 1)
    se = math.sqrt(lrv / n)
    return float(mu / se) if se > 1e-18 else math.nan


def _bars_per_year(dates: np.ndarray) -> float:
    if len(dates) < 2:
        return 252.0
    span_days = float((pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days)
    if span_days < 30.0:
        return 252.0
    bpy = len(dates) / (span_days / 365.25)
    return float(min(365.0, max(100.0, bpy)))


def _curve_metrics(
    daily_ret: np.ndarray,
    bpy: float,
    *,
    span_bars: Optional[int] = None,
) -> dict[str, Optional[float]]:
    """Compute excess-return CTA metrics (rf=0) for a daily simple return array."""
    r = np.asarray(daily_ret, dtype='float64')
    finite = np.isfinite(r)
    if not np.any(finite):
        return {
            'total_return': None,
            'annualized_return': None,
            'annualized_volatility': None,
            'sharpe_ratio': None,
            'sortino_ratio': None,
            'max_drawdown': None,
            'calmar_ratio': None,
            'win_rate': None,
        }
    active = r[finite]
    n = len(active)
    clipped = np.clip(active, -0.999999, None)
    eq = np.cumprod(1.0 + clipped)
    total_ret = float(eq[-1] - 1.0)
    eff_bars = max(n, int(span_bars)) if span_bars is not None else n
    years = eff_bars / bpy if bpy > 0 else 1.0
    if eff_bars < 20:
        ann_ret = total_ret
    else:
        ann_ret = float(eq[-1] ** (1.0 / years) - 1.0) if (years > 0 and eq[-1] > 0) else -1.0

    std = float(np.std(active, ddof=1)) if n > 1 else 0.0
    ann_vol = std * math.sqrt(bpy)
    mean_r = float(np.mean(active))
    sharpe = (mean_r / std * math.sqrt(bpy)) if std > 1e-12 else None

    down = active[active < 0.0]
    down_std = math.sqrt(float(np.mean(down * down))) if len(down) > 0 else 0.0
    sortino = (mean_r / down_std * math.sqrt(bpy)) if down_std > 1e-12 else None

    running_max = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = (eq - running_max) / np.maximum(running_max, 1e-12)
    max_dd = float(abs(np.min(dd))) if len(dd) else 0.0
    calmar = (ann_ret / max_dd) if max_dd > 1e-12 else None

    nz = active[active != 0.0]
    win_rate = float(np.mean(nz > 0.0) * 100.0) if len(nz) > 0 else None

    return {
        'total_return': total_ret * 100.0,
        'annualized_return': ann_ret * 100.0,
        'annualized_volatility': ann_vol * 100.0,
        'sharpe_ratio': sharpe,
        'sortino_ratio': sortino,
        'max_drawdown': max_dd * 100.0,
        'calmar_ratio': calmar,
        'win_rate': win_rate,
    }


def _safe_float(v: float) -> Optional[float]:
    return float(v) if (v is not None and math.isfinite(v)) else None


def _safe_series(arr: np.ndarray) -> list[Optional[float]]:
    return [float(v) if math.isfinite(v) else None for v in arr]


def _cs_pearson_ic_series(mat: np.ndarray, fwd: np.ndarray, min_cs: int) -> np.ndarray:
    """Vectorized daily cross-sectional Pearson IC along axis=0."""
    ok = np.isfinite(mat) & np.isfinite(fwd)
    cnt = ok.sum(axis=0)
    n = np.maximum(cnt.astype('float64'), 1.0)
    ma = np.where(ok, mat, 0.0).sum(axis=0) / n
    mb = np.where(ok, fwd, 0.0).sum(axis=0) / n
    da = np.where(ok, mat - ma[None, :], 0.0)
    db = np.where(ok, fwd - mb[None, :], 0.0)
    denom = np.sqrt((da * da).sum(axis=0) * (db * db).sum(axis=0))
    good = (cnt >= min_cs) & (denom > 1e-18)
    with np.errstate(divide='ignore', invalid='ignore'):
        out = np.where(good, (da * db).sum(axis=0) / np.where(good, denom, 1.0), np.nan)
    return np.clip(out, -1.0, 1.0)


def _cs_rank_ic_series(mat: np.ndarray, fwd: np.ndarray, min_cs: int) -> np.ndarray:
    """Vectorized daily cross-sectional Spearman RankIC along axis=0."""
    ok = np.isfinite(mat) & np.isfinite(fwd)
    ra = cs_rank(np.where(ok, mat, np.nan), center=False)
    rb = cs_rank(np.where(ok, fwd, np.nan), center=False)
    return _cs_pearson_ic_series(ra, rb, min_cs=min_cs)


# ---------------------------------------------------------------------
# Multi-factor synthesis (weighted / causal icir_weighted / orthogonal)
# ---------------------------------------------------------------------

def _orthogonalize_cs(mats: list[np.ndarray]) -> list[np.ndarray]:
    """Sequential Modified Gram-Schmidt per bar across symbols (strictly causal)."""
    k = len(mats)
    if k <= 1:
        return [m.copy() for m in mats]
    n_syms, n_bars = mats[0].shape
    out = [np.full((n_syms, n_bars), np.nan, dtype='float64') for _ in range(k)]

    for t in range(n_bars):
        # Gather valid columns for bar t; require at least 2 symbols finite on all factors
        cols = np.column_stack([m[:, t] for m in mats])
        ok = np.all(np.isfinite(cols), axis=1)
        if int(ok.sum()) < max(3, k + 1):
            for idx in range(k):
                out[idx][:, t] = mats[idx][:, t]
            continue
        X = cols[ok].copy()
        # Demean each factor before Gram-Schmidt
        X -= X.mean(axis=0, keepdims=True)
        basis: list[np.ndarray] = []
        for idx in range(k):
            v = X[:, idx].copy()
            for b in basis:
                denom = float(np.dot(b, b))
                if denom > 1e-18:
                    v = v - (float(np.dot(v, b)) / denom) * b
            sd = float(np.std(v, ddof=0))
            if sd > 1e-12:
                v_norm = v / sd
                basis.append(v_norm)
                out[idx][ok, t] = v_norm
            else:
                out[idx][ok, t] = 0.0
    return out


def _orthogonalize_ts(mats: list[np.ndarray], min_obs: int = 30) -> list[np.ndarray]:
    """Strictly causal expanding Gram-Schmidt per symbol along the time axis."""
    k = len(mats)
    if k <= 1:
        return [m.copy() for m in mats]
    n_syms, n_bars = mats[0].shape
    out = [np.full((n_syms, n_bars), np.nan, dtype='float64') for _ in range(k)]

    for s in range(n_syms):
        # Incremental sufficient statistics for causal expanding orthogonalization:
        # Maintain cumulative count, sum vector (k,), and sum-of-outer-products (k, k).
        cnt = 0
        s_vec = np.zeros(k, dtype='float64')
        s_xx = np.zeros((k, k), dtype='float64')
        for t in range(n_bars):
            x = np.array([mats[idx][s, t] for idx in range(k)], dtype='float64')
            if not np.all(np.isfinite(x)):
                for idx in range(k):
                    if math.isfinite(x[idx]):
                        out[idx][s, t] = x[idx]
                continue
            cnt += 1
            s_vec += x
            s_xx += np.outer(x, x)
            if cnt < max(min_obs, k + 2):
                for idx in range(k):
                    out[idx][s, t] = x[idx]
                continue
            mean = s_vec / cnt
            cov = s_xx / cnt - np.outer(mean, mean)
            xc = x - mean
            # Sequential Gram-Schmidt using causal covariance matrix `cov`
            # Build lower-triangular transform L such that y = L @ xc has diagonal covariance
            # and unit variance (strictly causal).
            L = np.eye(k, dtype='float64')
            var_y = np.zeros(k, dtype='float64')
            for i in range(k):
                row_i = L[i].copy()
                for j in range(i):
                    if var_y[j] > 1e-12:
                        cov_ij = float(row_i @ cov @ L[j])
                        row_i = row_i - (cov_ij / var_y[j]) * L[j]
                v_i = float(row_i @ cov @ row_i)
                if v_i > 1e-12:
                    L[i] = row_i / math.sqrt(v_i)
                    var_y[i] = 1.0
                else:
                    L[i] = 0.0
                    var_y[i] = 0.0
            y = L @ xc
            for idx in range(k):
                out[idx][s, t] = float(np.clip(y[idx], -3.0, 3.0))
    return out


def _component_display_identities(components: list[dict[str, Any]]) -> None:
    """Assign unique ``id`` / ``display_label`` on components when a key repeats."""
    counts: dict[str, int] = {}
    for comp in components:
        counts[comp['key']] = counts.get(comp['key'], 0) + 1
    seen_ids: set[str] = set()
    occ: dict[str, int] = {}
    for comp in components:
        key = comp['key']
        base_label = comp['label']
        if counts[key] == 1:
            comp['id'] = key
            comp['display_label'] = base_label
            seen_ids.add(key)
            continue
        occ[key] = occ.get(key, 0) + 1
        params = comp.get('params') or {}
        if params:
            summary = ','.join(f'{k}={params[k]}' for k in sorted(params))
            cand_id = f'{key}({summary})'
            cand_label = f'{base_label} ({summary})'
        else:
            cand_id = f'{key}#{occ[key]}'
            cand_label = f'{base_label} #{occ[key]}'
        if cand_id in seen_ids:
            cand_id = f'{cand_id}#{occ[key]}'
            cand_label = f'{cand_label} #{occ[key]}'
        seen_ids.add(cand_id)
        comp['id'] = cand_id
        comp['display_label'] = cand_label


def synthesize_factors(
    ctx: FactorContext,
    factor_items: Sequence[dict[str, Any]],
    *,
    mode: Literal['cs', 'ts'] = 'cs',
    preprocess: str = 'auto',
    combine_method: Literal['weighted', 'icir_weighted', 'orthogonal'] = 'weighted',
    r_oo: Optional[np.ndarray] = None,
    horizon: int = 5,
    ic_window: int = 120,
    min_cs: int = 4,
    ts_window: int = 60,
) -> dict[str, Any]:
    """Compute individual factor matrices and synthesize them into one composite matrix.

    Returns ``{'raw_composite', 'signal', 'components': [{id, key, weight, params, raw, norm}]}``.
    """
    if not factor_items:
        raise ValueError('At least one factor item is required')
    if mode not in ('cs', 'ts'):
        raise ValueError(f"mode must be 'cs' or 'ts', got {mode!r}")

    components: list[dict[str, Any]] = []
    for item in factor_items:
        key = str(item['key'])
        weight = float(item.get('weight', 1.0))
        params = dict(item.get('params') or {})
        cls = load_registered_factor(key)
        decl_errs = describe_errors(cls)
        if decl_errs:
            raise ValueError('; '.join(decl_errs))
        fac_mode = getattr(cls, 'mode', 'both')
        if fac_mode not in ('both', mode):
            raise ValueError(
                f"Factor {key!r} declares mode={fac_mode!r} and cannot be run in {mode!r} mode"
            )
        clean_params = validated_overrides(cls, params) if params else {}
        raw = evaluate_factor_matrix(cls, ctx, clean_params)
        norm = preprocess_factor(raw, mode=mode, method=preprocess, ts_window=ts_window)
        components.append({
            'key': key,
            'label': getattr(cls, 'label', '') or key.replace('_', ' ').upper(),
            'weight': weight,
            'params': clean_params,
            'raw': raw,
            'norm': norm,
        })
    _component_display_identities(components)

    if len(components) == 1:
        w0 = components[0]['weight']
        sign0 = 1.0 if w0 >= 0 else -1.0
        raw_comp = components[0]['raw'] * sign0
        sig_comp = components[0]['norm'] * sign0
        return {
            'raw_composite': raw_comp,
            'signal': sig_comp,
            'components': components,
            'dynamic_weights': None,
        }

    k = len(components)
    n_syms, n_bars = ctx.n_symbols, ctx.n_bars
    base_weights = np.array([c['weight'] for c in components], dtype='float64')
    norm_mats = [c['norm'] for c in components]

    if combine_method == 'orthogonal':
        work_mats = _orthogonalize_cs(norm_mats) if mode == 'cs' else _orthogonalize_ts(norm_mats)
        w_mat = np.broadcast_to(base_weights[:, None], (k, n_bars)).copy()
    elif combine_method == 'icir_weighted':
        work_mats = norm_mats
        if r_oo is None:
            r_oo = compute_open_to_open_returns(ctx.market)
        fwd = compute_forward_returns(r_oo, horizon)
        # Compute daily IC proxy series per component factor
        ic_series = np.full((k, n_bars), np.nan, dtype='float64')
        for idx in range(k):
            if mode == 'cs':
                ic_series[idx] = _cs_rank_ic_series(work_mats[idx], fwd, min_cs=min(min_cs, max(2, n_syms)))
            else:
                # TS daily cross-symbol average of signed normalized signal * forward return
                prod = work_mats[idx] * fwd
                cnt = np.isfinite(prod).sum(axis=0)
                ic_series[idx] = np.where(
                    cnt > 0,
                    np.where(np.isfinite(prod), prod, 0.0).sum(axis=0) / np.maximum(cnt, 1),
                    np.nan,
                )
        # Strictly causal lag: at bar t, only bars u <= t - horizon - 1 have realized fwd_ret
        w_mat = np.zeros((k, n_bars), dtype='float64')
        lag = horizon + 1
        min_obs = 20
        base_norm = base_weights / max(float(np.sum(np.abs(base_weights))), 1e-12)
        for t in range(n_bars):
            end_u = t - lag + 1
            if end_u < min_obs:
                w_mat[:, t] = base_norm
                continue
            start_u = max(0, end_u - ic_window)
            scores = np.zeros(k, dtype='float64')
            for idx in range(k):
                sl = ic_series[idx, start_u:end_u]
                ok = sl[np.isfinite(sl)]
                if len(ok) < min_obs:
                    continue
                sd = float(np.std(ok, ddof=1))
                if sd > 1e-12:
                    icir = float(np.mean(ok)) / sd
                    sgn = 1.0 if base_weights[idx] >= 0 else -1.0
                    # Keep aligned positive ICIR contribution
                    scores[idx] = sgn * max(0.0, sgn * icir) * abs(base_weights[idx])
            tot = float(np.sum(np.abs(scores)))
            w_mat[:, t] = (scores / tot) if tot > 1e-12 else base_norm
    elif combine_method == 'weighted':
        work_mats = norm_mats
        w_mat = np.broadcast_to(base_weights[:, None], (k, n_bars)).copy()
    else:
        raise ValueError(f'Unsupported combine_method {combine_method!r}')

    num = np.zeros((n_syms, n_bars), dtype='float64')
    den = np.zeros((n_syms, n_bars), dtype='float64')
    for idx in range(k):
        m = work_mats[idx]
        w_row = w_mat[idx][None, :]
        ok = np.isfinite(m)
        num = np.where(ok, num + m * w_row, num)
        den = np.where(ok, den + np.abs(w_row), den)
    with np.errstate(divide='ignore', invalid='ignore'):
        raw_comp = np.where(den > 1e-12, num / den, np.nan)

    # Re-apply final light causal normalization:
    # - CS rank: re-rank composite so cross-sectional scale stays uniform in [-1, 1].
    # - TS forecast / ts_zscore: apply a causal Forecast Diversification Multiplier
    #   (FDM, capped at [1.0, 2.5]) so combining K weakly-correlated factors does
    #   not shrink composite forecast magnitude by ~1/sqrt(K), without adding extra warmup.
    if mode == 'cs':
        sig_comp = preprocess_factor(
            raw_comp, mode=mode, method='rank' if preprocess in ('auto', 'rank') else 'raw',
        )
    elif preprocess in ('auto', 'forecast', 'ts_zscore'):
        sig_comp = _rescale_ts_composite(raw_comp, preprocess=preprocess, ts_window=ts_window)
    else:
        sig_comp = raw_comp
    return {
        'raw_composite': raw_comp,
        'signal': sig_comp,
        'components': components,
        'dynamic_weights': w_mat if combine_method == 'icir_weighted' else None,
    }


def _rescale_ts_composite(
    raw_comp: np.ndarray,
    *,
    preprocess: str,
    ts_window: int,
    max_fdm: float = 2.5,
) -> np.ndarray:
    """Strictly causal diversification rescaling (Carver FDM) for multi-factor TS composites."""
    finite = np.isfinite(raw_comp)
    if not finite.any():
        return raw_comp.copy()
    is_z = preprocess == 'ts_zscore'
    cap = 3.0 if is_z else 2.0
    window = max(20, int(ts_window)) if is_z else max(60, int(ts_window) * 4)
    min_obs = min(15, max(5, int(ts_window) // 4))

    abs_arr = np.where(finite, np.abs(raw_comp), 0.0)
    nz = finite & (abs_arr > 1e-12)
    nz_csum = np.cumsum(nz.astype('int64'), axis=1)
    metric_vals = np.where(nz, raw_comp * raw_comp if is_z else abs_arr, 0.0)
    metric_csum = np.cumsum(metric_vals, axis=1)

    win_nz = nz_csum.copy()
    win_m = metric_csum.copy()
    n_bars = raw_comp.shape[1]
    if n_bars > window:
        win_nz[:, window:] -= nz_csum[:, :-window]
        win_m[:, window:] -= metric_csum[:, :-window]

    ready = nz & (win_nz >= min_obs)
    with np.errstate(divide='ignore', invalid='ignore'):
        denom = np.where(
            ready,
            np.sqrt(win_m / np.maximum(win_nz, 1)) if is_z else (win_m / np.maximum(win_nz, 1)),
            1.0,
        )
        fdm = np.where(ready & (denom > 1e-12), np.clip(1.0 / denom, 1.0, float(max_fdm)), 1.0)
        scaled = np.where(finite, np.clip(raw_comp * fdm, -cap, cap), np.nan)
    return scaled


# ---------------------------------------------------------------------
# Correlation matrix & library redundancy check
# ---------------------------------------------------------------------

def _pairwise_signal_corr(
    a: np.ndarray, b: np.ndarray, *, mode: Literal['cs', 'ts'], min_cs: int = 3,
) -> float:
    if mode == 'cs':
        c = _cs_rank_ic_series(a, b, min_cs=min_cs)
        ok = c[np.isfinite(c)]
        return float(np.mean(ok)) if len(ok) else math.nan
    ok_ab = np.isfinite(a) & np.isfinite(b)
    ra = cs_rank(np.where(ok_ab, a, np.nan).T, center=False)
    rb = cs_rank(np.where(ok_ab, b, np.nan).T, center=False)
    c = _cs_pearson_ic_series(ra, rb, min_cs=10)
    ok = c[np.isfinite(c)]
    return float(np.mean(ok)) if len(ok) else math.nan


def compute_correlation_matrix(
    entries: Sequence[tuple[str, np.ndarray]],
    *,
    mode: Literal['cs', 'ts'] = 'cs',
    fwd_ret: Optional[np.ndarray] = None,
    min_cs: int = 3,
) -> dict[str, Any]:
    """Compute pairwise signal correlation and (optional) daily IC correlation matrices."""
    keys = [k for k, _ in entries]
    k = len(entries)
    sig_mat = np.full((k, k), np.nan, dtype='float64')
    ic_mat = np.full((k, k), np.nan, dtype='float64')

    ic_series_list: list[Optional[np.ndarray]] = []
    if fwd_ret is not None:
        for _, m in entries:
            if mode == 'cs':
                ic_series_list.append(_cs_rank_ic_series(m, fwd_ret, min_cs=min_cs))
            else:
                prod = m * fwd_ret
                cnt = np.isfinite(prod).sum(axis=0)
                ic_series_list.append(
                    np.where(cnt > 0, np.where(np.isfinite(prod), prod, 0.0).sum(axis=0) / np.maximum(cnt, 1), np.nan)
                )
    else:
        ic_series_list = [None] * k

    for i in range(k):
        sig_mat[i, i] = 1.0
        ic_mat[i, i] = 1.0
        for j in range(i + 1, k):
            sc = _pairwise_signal_corr(entries[i][1], entries[j][1], mode=mode, min_cs=min_cs)
            sig_mat[i, j] = sig_mat[j, i] = sc
            if ic_series_list[i] is not None and ic_series_list[j] is not None:
                ic_c = pearson_1d(ic_series_list[i], ic_series_list[j], min_obs=10)
                ic_mat[i, j] = ic_mat[j, i] = ic_c

    return {
        'keys': keys,
        'signal_corr': [[_safe_float(v) for v in row] for row in sig_mat],
        'ic_corr': [[_safe_float(v) for v in row] for row in ic_mat],
    }


def check_library_redundancy(
    ctx: FactorContext,
    target_mat: np.ndarray,
    *,
    exclude_keys: Sequence[str] = (),
    mode: Literal['cs', 'ts'] = 'cs',
    fwd_ret: Optional[np.ndarray] = None,
    min_cs: int = 3,
    threshold: float = REDUNDANCY_THRESHOLD,
    preprocess: str = 'auto',
    ts_window: int = 60,
    ts_threshold: float = 0.0,
) -> list[dict[str, Any]]:
    """Compare ``target_mat`` against every registered healthy compatible factor in ``factors/``."""
    excluded = set(exclude_keys)
    registry = discover_factors(errors={})
    target_ic = None
    if fwd_ret is not None:
        if mode == 'cs':
            target_ic = _cs_rank_ic_series(target_mat, fwd_ret, min_cs=min_cs)
        else:
            prod = target_mat * fwd_ret
            cnt = np.isfinite(prod).sum(axis=0)
            target_ic = np.where(
                cnt > 0, np.where(np.isfinite(prod), prod, 0.0).sum(axis=0) / np.maximum(cnt, 1), np.nan
            )

    rows: list[dict[str, Any]] = []
    for key, cls in sorted(registry.items()):
        if key in excluded or key == 'my_factor':
            continue
        if describe_errors(cls):
            continue
        if getattr(cls, 'mode', 'both') not in ('both', mode):
            continue
        try:
            other_raw = ctx.factor(key)
            other_sig = preprocess_factor(other_raw, mode=mode, method=preprocess, ts_window=ts_window)
            if mode == 'ts' and ts_threshold > 0.0:
                other_sig = _apply_ts_threshold(other_sig, ts_threshold)
        except Exception as exc:  # noqa: BLE001
            logger.debug('Library corr skipped %s: %s', key, exc)
            continue
        sig_corr = _pairwise_signal_corr(target_mat, other_sig, mode=mode, min_cs=min_cs)
        ic_corr = math.nan
        if target_ic is not None and fwd_ret is not None:
            if mode == 'cs':
                other_ic = _cs_rank_ic_series(other_sig, fwd_ret, min_cs=min_cs)
            else:
                p2 = other_sig * fwd_ret
                c2 = np.isfinite(p2).sum(axis=0)
                other_ic = np.where(c2 > 0, np.where(np.isfinite(p2), p2, 0.0).sum(axis=0) / np.maximum(c2, 1), np.nan)
            ic_corr = pearson_1d(target_ic, other_ic, min_obs=10)
        if not math.isfinite(sig_corr):
            continue
        rows.append({
            'key': key,
            'label': getattr(cls, 'label', '') or key.replace('_', ' ').upper(),
            'category': getattr(cls, 'category', 'custom'),
            'signal_corr': _safe_float(sig_corr),
            'ic_corr': _safe_float(ic_corr),
            'redundant': bool(abs(sig_corr) >= threshold),
        })
    rows.sort(key=lambda r: abs(r['signal_corr'] or 0.0), reverse=True)
    return rows


# ---------------------------------------------------------------------
# Cross-sectional evaluation (CS mode)
# ---------------------------------------------------------------------

def _simulate_cs_quantiles(
    signal: np.ndarray,
    r_oo: np.ndarray,
    vol_mat: np.ndarray,
    *,
    n_quantiles: int,
    rebalance_days: int,
    weighting: Literal['inv_vol', 'equal'],
    min_cs: int,
    cost_bps: float,
    buffer: float = 0.0,
    roll_mask: Optional[np.ndarray] = None,
) -> dict[str, Any]:
    """Periodic-rebalance quantile + L-S simulation aligned to t+1 OPEN execution."""
    n_syms, n_bars = signal.shape
    q_weights = np.zeros((n_quantiles, n_syms, n_bars), dtype='float64')
    ls_weights = np.zeros((n_syms, n_bars), dtype='float64')

    cur_q = np.zeros((n_quantiles, n_syms), dtype='float64')
    cur_ls = np.zeros(n_syms, dtype='float64')
    portfolio_started = False
    next_reb = -1
    cost_rate = float(cost_bps) * 1e-4

    # Track daily one-way turnover for L-S and each quantile
    ls_turnover = np.zeros(n_bars, dtype='float64')
    q_ret = np.full((n_quantiles, n_bars), np.nan, dtype='float64')
    ls_gross = np.full(n_bars, np.nan, dtype='float64')
    ls_net = np.full(n_bars, np.nan, dtype='float64')
    sym_pnl = np.zeros(n_syms, dtype='float64')
    sym_long_bars = np.zeros(n_syms, dtype='int64')
    sym_short_bars = np.zeros(n_syms, dtype='int64')
    sym_active_bars = np.zeros(n_syms, dtype='int64')

    # Stop at t = n_bars - 3 (exec_bar = n_bars - 2): bar n_bars - 1 has no next OPEN yet.
    for t in range(max(0, n_bars - 2)):
        # 1. Decide target weights after bar t close -> active on bar t+1 OPEN
        if t >= next_reb:
            col = signal[:, t]
            ok = np.isfinite(col)
            m = int(ok.sum())
            if m >= max(min_cs, n_quantiles):
                idx = np.where(ok)[0]
                order = idx[np.argsort(col[idx], kind='mergesort')]
                # Equal-count splits across n_quantiles buckets (Q1 lowest .. Qn highest)
                splits = np.array_split(order, n_quantiles)
                new_q = np.zeros((n_quantiles, n_syms), dtype='float64')
                for qi, members in enumerate(splits):
                    if len(members) == 0:
                        continue
                    if weighting == 'inv_vol':
                        vols = vol_mat[members, t]
                        good_v = np.isfinite(vols) & (vols > 1e-8)
                        inv_v = np.where(good_v, 1.0 / np.where(good_v, vols, 1.0), 0.0)
                        s_inv = float(np.sum(inv_v))
                        if s_inv > 1e-12:
                            new_q[qi, members] = inv_v / s_inv
                        else:
                            new_q[qi, members] = 1.0 / len(members)
                    else:
                        new_q[qi, members] = 1.0 / len(members)
                new_ls = 0.5 * new_q[n_quantiles - 1] - 0.5 * new_q[0]
                if buffer > 0.0 and np.any(cur_ls != 0.0):
                    # Turnover buffer: keep existing leg unchanged if same sign and delta < buffer
                    same_side = (cur_ls * new_ls) > 0.0
                    rel_diff = np.abs(new_ls - cur_ls) / np.maximum(np.abs(new_ls), 1e-12)
                    keep = same_side & (rel_diff < buffer)
                    new_ls = np.where(keep, cur_ls, new_ls)
                    # Re-normalize long/short halves to 0.5 each if non-empty
                    pos_sum = float(np.sum(new_ls[new_ls > 0]))
                    neg_sum = float(np.sum(-new_ls[new_ls < 0]))
                    if pos_sum > 1e-12:
                        new_ls[new_ls > 0] *= 0.5 / pos_sum
                    if neg_sum > 1e-12:
                        new_ls[new_ls < 0] *= 0.5 / neg_sum

                portfolio_started = True
                cur_q = new_q
                cur_ls = new_ls
                next_reb = t + rebalance_days
            elif portfolio_started:
                # Cross-section fell below threshold: flatten to cash instead of freezing stale legs.
                cur_q = np.zeros((n_quantiles, n_syms), dtype='float64')
                cur_ls = np.zeros(n_syms, dtype='float64')
                next_reb = t + rebalance_days

        exec_bar = t + 1
        # Record turnover realized at exec_bar OPEN (including physical contract rolls)
        prev_ls = ls_weights[:, t] if t > 0 else np.zeros(n_syms, dtype='float64')
        if roll_mask is not None:
            rolled_k = roll_mask[:, exec_bar]
            dw_ls = np.where(rolled_k, np.abs(prev_ls) + np.abs(cur_ls), np.abs(cur_ls - prev_ls))
        else:
            dw_ls = np.abs(cur_ls - prev_ls)
        to = 0.5 * float(np.sum(dw_ls))
        ls_turnover[exec_bar] = to

        q_weights[:, :, exec_bar] = cur_q
        ls_weights[:, exec_bar] = cur_ls

        # Realized open-to-open return on exec_bar
        ret_k = r_oo[:, exec_bar]
        has_ret = np.isfinite(ret_k)
        r_safe = np.where(has_ret, ret_k, 0.0)

        if portfolio_started and (np.any(has_ret) or to > 0.0):
            for qi in range(n_quantiles):
                wq = cur_q[qi]
                q_ret[qi, exec_bar] = float(np.dot(wq, r_safe)) if np.any(wq != 0.0) else 0.0
            has_pos = bool(np.any(cur_ls != 0.0))
            g = float(np.dot(cur_ls, r_safe)) if has_pos else 0.0
            ls_gross[exec_bar] = g
            ls_net[exec_bar] = g - to * 2.0 * cost_rate
            if has_pos:
                contrib = cur_ls * r_safe
                sym_pnl += contrib
                sym_long_bars += (cur_ls > 1e-12)
                sym_short_bars += (cur_ls < -1e-12)
                sym_active_bars += (np.abs(cur_ls) > 1e-12)

    return {
        'q_ret': q_ret,
        'ls_gross': ls_gross,
        'ls_net': ls_net,
        'ls_turnover': ls_turnover,
        'sym_pnl': sym_pnl,
        'sym_long_bars': sym_long_bars,
        'sym_short_bars': sym_short_bars,
        'sym_active_bars': sym_active_bars,
    }


def _evaluate_cs(
    market: MarketData,
    signal: np.ndarray,
    raw_mat: np.ndarray,
    r_oo: np.ndarray,
    vol_mat: np.ndarray,
    *,
    horizons: Sequence[int],
    primary_horizon: int,
    rebalance_days: int,
    n_quantiles: int,
    weighting: Literal['inv_vol', 'equal'],
    min_cs: int,
    cost_bps: float,
    buffer: float,
    roll_mask: Optional[np.ndarray] = None,
) -> dict[str, Any]:
    dates_str = [str(d) for d in market.dates]
    years_arr = np.array([pd.Timestamp(d).year for d in market.dates], dtype='int64')
    bpy = _bars_per_year(market.dates)
    n_syms, n_bars = signal.shape
    eff_min_cs = max(2, min(min_cs, n_syms))

    # Coverage per bar
    coverage = np.isfinite(signal).sum(axis=0).astype('int64')
    valid_cov = coverage[coverage > 0]
    cov_mean = float(np.mean(valid_cov)) if len(valid_cov) else 0.0
    cov_min = int(np.min(valid_cov)) if len(valid_cov) else 0
    cov_max = int(np.max(valid_cov)) if len(valid_cov) else 0

    eff_q = max(2, min(int(n_quantiles), max(2, int(cov_mean))))

    # Decay across all horizons
    decay: list[dict[str, Any]] = []
    primary_rank_ic = np.full(n_bars, np.nan, dtype='float64')
    primary_pearson_ic = np.full(n_bars, np.nan, dtype='float64')
    primary_fwd = None

    for h in horizons:
        fwd = compute_forward_returns(r_oo, h)
        ric = _cs_rank_ic_series(signal, fwd, min_cs=eff_min_cs)
        pic = _cs_pearson_ic_series(signal, fwd, min_cs=eff_min_cs)
        ok = ric[np.isfinite(ric)]
        mean_ric = float(np.mean(ok)) if len(ok) else math.nan
        std_ric = float(np.std(ok, ddof=1)) if len(ok) > 1 else math.nan
        icir = (mean_ric / std_ric) if (math.isfinite(std_ric) and std_ric > 1e-12) else math.nan
        nw_t = newey_west_tstat(ric, max_lag=max(1, h - 1))

        sim_h = _simulate_cs_quantiles(
            signal, r_oo, vol_mat,
            n_quantiles=eff_q, rebalance_days=h, weighting=weighting,
            min_cs=eff_min_cs, cost_bps=cost_bps, buffer=buffer, roll_mask=roll_mask,
        )
        mh = _curve_metrics(sim_h['ls_net'], bpy)
        decay.append({
            'horizon': int(h),
            'rank_ic_mean': _safe_float(mean_ric),
            'rank_icir': _safe_float(icir),
            'nw_tstat': _safe_float(nw_t),
            'ls_ann_return': _safe_float(mh['annualized_return']),
            'ls_sharpe': _safe_float(mh['sharpe_ratio']),
        })
        if h == primary_horizon:
            primary_rank_ic = ric
            primary_pearson_ic = pic
            primary_fwd = fwd

    if primary_fwd is None:
        primary_fwd = compute_forward_returns(r_oo, primary_horizon)
        primary_rank_ic = _cs_rank_ic_series(signal, primary_fwd, min_cs=eff_min_cs)
        primary_pearson_ic = _cs_pearson_ic_series(signal, primary_fwd, min_cs=eff_min_cs)

    # Primary quantile & L-S simulation using user rebalance_days
    sim = _simulate_cs_quantiles(
        signal, r_oo, vol_mat,
        n_quantiles=eff_q, rebalance_days=rebalance_days, weighting=weighting,
        min_cs=eff_min_cs, cost_bps=cost_bps, buffer=buffer, roll_mask=roll_mask,
    )

    # Quantile summaries & equity curves
    quantiles: list[dict[str, Any]] = []
    q_ann_rets: list[float] = []
    for qi in range(eff_q):
        qr = sim['q_ret'][qi]
        qm = _curve_metrics(qr, bpy)
        eq = np.cumprod(1.0 + np.where(np.isfinite(qr), np.clip(qr, -0.999999, None), 0.0))
        eq_out = np.where(np.isfinite(sim['ls_gross']), eq, np.nan)
        quantiles.append({
            'quantile': qi + 1,
            'label': f'Q{qi + 1}',
            'metrics': qm,
            'equity': _safe_series(eq_out),
        })
        q_ann_rets.append(qm['annualized_return'] if qm['annualized_return'] is not None else math.nan)

    mono = spearman_1d(
        np.arange(1, eff_q + 1, dtype='float64'),
        np.array(q_ann_rets, dtype='float64'),
        min_obs=2,
    )

    ls_gross_m = _curve_metrics(sim['ls_gross'], bpy)
    ls_net_m = _curve_metrics(sim['ls_net'], bpy)
    active_mask = np.isfinite(sim['ls_gross'])
    ls_gross_eq = np.where(
        active_mask,
        np.cumprod(1.0 + np.where(active_mask, np.clip(sim['ls_gross'], -0.999999, None), 0.0)),
        np.nan,
    )
    ls_net_eq = np.where(
        active_mask,
        np.cumprod(1.0 + np.where(active_mask, np.clip(sim['ls_net'], -0.999999, None), 0.0)),
        np.nan,
    )

    # IC summary stats
    ok_ric = primary_rank_ic[np.isfinite(primary_rank_ic)]
    ok_pic = primary_pearson_ic[np.isfinite(primary_pearson_ic)]
    ric_mean = float(np.mean(ok_ric)) if len(ok_ric) else math.nan
    ric_std = float(np.std(ok_ric, ddof=1)) if len(ok_ric) > 1 else math.nan
    ric_ir = (ric_mean / ric_std) if (math.isfinite(ric_std) and ric_std > 1e-12) else math.nan
    ric_win = float(np.mean(ok_ric > 0.0) * 100.0) if len(ok_ric) else math.nan
    nw_t = newey_west_tstat(primary_rank_ic, max_lag=max(1, primary_horizon - 1))

    # Non-overlapping subsample IC
    non_ov = primary_rank_ic[::max(1, primary_horizon)]
    ok_nov = non_ov[np.isfinite(non_ov)]
    nov_mean = float(np.mean(ok_nov)) if len(ok_nov) else math.nan
    nov_t = newey_west_tstat(non_ov, max_lag=0)

    pic_mean = float(np.mean(ok_pic)) if len(ok_pic) else math.nan
    pic_std = float(np.std(ok_pic, ddof=1)) if len(ok_pic) > 1 else math.nan
    pic_ir = (pic_mean / pic_std) if (math.isfinite(pic_std) and pic_std > 1e-12) else math.nan

    # Rolling 60d IC & cumulative RankIC
    cum_ric = np.cumsum(np.where(np.isfinite(primary_rank_ic), primary_rank_ic, 0.0))
    cum_ric = np.where(np.cumsum(np.isfinite(primary_rank_ic)) > 0, cum_ric, np.nan)
    roll_ric = np.full(n_bars, np.nan, dtype='float64')
    for t in range(n_bars):
        sl = primary_rank_ic[max(0, t - 59):t + 1]
        ok_s = sl[np.isfinite(sl)]
        if len(ok_s) >= 10:
            roll_ric[t] = float(np.mean(ok_s))

    # Factor rank autocorrelation at lag 1, 5, 20
    autocorr: dict[str, Optional[float]] = {}
    for lag in (1, 5, 20):
        vals: list[float] = []
        for t in range(lag, n_bars):
            c = spearman_1d(signal[:, t], signal[:, t - lag], min_obs=eff_min_cs)
            if math.isfinite(c):
                vals.append(c)
        autocorr[f'lag_{lag}'] = _safe_float(float(np.mean(vals))) if vals else None

    active_to = sim['ls_turnover'][active_mask]
    ann_turnover = float(np.mean(active_to) * bpy) if len(active_to) else 0.0

    # By-year breakdown
    by_year: list[dict[str, Any]] = []
    for yr in sorted(set(int(y) for y in years_arr)):
        ym = years_arr == yr
        y_ric = primary_rank_ic[ym]
        ok_y = y_ric[np.isfinite(y_ric)]
        y_ric_m = float(np.mean(ok_y)) if len(ok_y) else math.nan
        y_ric_sd = float(np.std(ok_y, ddof=1)) if len(ok_y) > 1 else math.nan
        y_icir = (y_ric_m / y_ric_sd) if (math.isfinite(y_ric_sd) and y_ric_sd > 1e-12) else math.nan
        y_ls_m = _curve_metrics(sim['ls_net'][ym], bpy, span_bars=int(np.sum(ym)))
        y_cov = coverage[ym]
        by_year.append({
            'year': yr,
            'n_bars': int(np.sum(ym)),
            'rank_ic_mean': _safe_float(y_ric_m),
            'rank_icir': _safe_float(y_icir),
            'ann_return': _safe_float(y_ls_m['annualized_return']),
            'total_return': _safe_float(y_ls_m['total_return']),
            'sharpe_ratio': _safe_float(y_ls_m['sharpe_ratio']),
            'max_drawdown': _safe_float(y_ls_m['max_drawdown']),
            'avg_coverage': round(float(np.mean(y_cov)), 1) if len(y_cov) else 0.0,
        })

    # By-symbol breakdown
    total_active = max(1, int(np.sum(active_mask)))
    by_symbol: list[dict[str, Any]] = []
    for si, sym in enumerate(market.symbols):
        s_sig = signal[si]
        ok_s = s_sig[np.isfinite(s_sig)]
        ts_ic = spearman_1d(raw_mat[si], primary_fwd[si], min_obs=10)
        by_symbol.append({
            'symbol': sym,
            'coverage_pct': round(float(len(ok_s)) / max(1, n_bars) * 100.0, 1),
            'mean_signal': _safe_float(float(np.mean(ok_s))) if len(ok_s) else None,
            'long_pct': round(float(sim['sym_long_bars'][si]) / total_active * 100.0, 1),
            'short_pct': round(float(sim['sym_short_bars'][si]) / total_active * 100.0, 1),
            'pnl_contrib_pct': round(float(sim['sym_pnl'][si]) * 100.0, 2),
            'ts_rank_ic': _safe_float(ts_ic),
        })
    by_symbol.sort(key=lambda r: r['pnl_contrib_pct'], reverse=True)

    summary = {
        'mode': 'cs',
        'primary_horizon': int(primary_horizon),
        'rank_ic_mean': _safe_float(ric_mean),
        'rank_ic_std': _safe_float(ric_std),
        'rank_icir': _safe_float(ric_ir),
        'rank_ic_win_rate': _safe_float(ric_win),
        'nw_tstat': _safe_float(nw_t),
        'non_overlap_ic_mean': _safe_float(nov_mean),
        'non_overlap_tstat': _safe_float(nov_t),
        'ic_mean': _safe_float(pic_mean),
        'icir': _safe_float(pic_ir),
        'ls_ann_return': _safe_float(ls_net_m['annualized_return']),
        'ls_gross_ann_return': _safe_float(ls_gross_m['annualized_return']),
        'ls_sharpe': _safe_float(ls_net_m['sharpe_ratio']),
        'ls_gross_sharpe': _safe_float(ls_gross_m['sharpe_ratio']),
        'ls_max_drawdown': _safe_float(ls_net_m['max_drawdown']),
        'ls_calmar': _safe_float(ls_net_m['calmar_ratio']),
        'monotonicity': _safe_float(mono),
        'ann_turnover': _safe_float(ann_turnover),
        'avg_coverage': round(cov_mean, 1),
        'min_coverage': cov_min,
        'max_coverage': cov_max,
        'n_quantiles': eff_q,
    }

    return {
        'summary': summary,
        'primary_fwd': primary_fwd,
        'dates': dates_str,
        'ic_series': {
            'dates': dates_str,
            'rank_ic': _safe_series(primary_rank_ic),
            'rolling_ic': _safe_series(roll_ric),
            'cum_rank_ic': _safe_series(cum_ric),
        },
        'decay': decay,
        'quantiles': quantiles,
        'portfolio': {
            'dates': dates_str,
            'gross_equity': _safe_series(ls_gross_eq),
            'net_equity': _safe_series(ls_net_eq),
            'gross_metrics': ls_gross_m,
            'net_metrics': ls_net_m,
        },
        'autocorr': autocorr,
        'coverage_series': coverage.tolist(),
        'by_year': by_year,
        'by_symbol': by_symbol,
    }


# ---------------------------------------------------------------------
# Time-series evaluation (TS mode)
# ---------------------------------------------------------------------

def _apply_ts_threshold(signal: np.ndarray, ts_threshold: float) -> np.ndarray:
    """Zero out TS signal entries with ``|signal| <= ts_threshold`` while preserving NaNs."""
    thresh = float(ts_threshold)
    if not math.isfinite(thresh) or thresh < 0.0:
        raise ValueError(f'ts_threshold must be a finite number >= 0, got {ts_threshold!r}')
    finite = np.isfinite(signal)
    return np.where(finite, np.where(np.abs(signal) > thresh, signal, 0.0), np.nan)


def _ts_daily_edge(
    eff_signal: np.ndarray,
    fwd: np.ndarray,
    vol_mat: np.ndarray,
    horizon: int,
) -> np.ndarray:
    """Daily cross-symbol average vol-normalized directional edge over active TS calls."""
    active_sig = np.isfinite(eff_signal) & (np.abs(eff_signal) > 1e-12)
    with np.errstate(divide='ignore', invalid='ignore'):
        norm_fwd = np.where(
            np.isfinite(vol_mat) & (vol_mat > 1e-8),
            fwd / (vol_mat * math.sqrt(float(horizon))),
            fwd,
        )
    prod = np.where(active_sig & np.isfinite(norm_fwd), np.sign(eff_signal) * norm_fwd, np.nan)
    cnt_t = np.isfinite(prod).sum(axis=0)
    return np.where(
        cnt_t > 0,
        np.where(np.isfinite(prod), prod, 0.0).sum(axis=0) / np.maximum(cnt_t, 1),
        np.nan,
    )


def _simulate_ts_portfolio(
    signal: np.ndarray,
    r_oo: np.ndarray,
    vol_mat: np.ndarray,
    *,
    rebalance_days: int,
    weighting: Literal['inv_vol', 'equal'],
    cost_bps: float,
    buffer: float,
    target_vol: float = 0.15,
    bpy: float = 252.0,
    ts_threshold: float = 0.0,
    roll_mask: Optional[np.ndarray] = None,
) -> dict[str, Any]:
    """Vol-targeted or equal-weight multi-symbol time-series portfolio aligned to t+1 OPEN.

    Supports neutral/flat zones (exact ``0.0`` signals or ``|signal| <= ts_threshold``):
    once active evaluation starts, flat days earn ``0.0`` gross return, closing trades
    still incur turnover costs, and neutral symbols sit in cash without concentrating
    risk onto remaining active legs. Also tracks standalone single-symbol weights for
    universe-size-invariant per-symbol reporting.
    """
    eff_signal = _apply_ts_threshold(signal, ts_threshold)
    n_syms, n_bars = eff_signal.shape
    weights = np.zeros((n_syms, n_bars), dtype='float64')
    sym_weights = np.zeros((n_syms, n_bars), dtype='float64')
    cur_w = np.zeros(n_syms, dtype='float64')
    cur_sym_w = np.zeros(n_syms, dtype='float64')
    next_reb = -1
    cost_rate = float(cost_bps) * 1e-4
    daily_target_vol = float(target_vol) / math.sqrt(max(1.0, bpy))

    gross = np.full(n_bars, np.nan, dtype='float64')
    net = np.full(n_bars, np.nan, dtype='float64')
    turnover = np.zeros(n_bars, dtype='float64')
    sym_gross = np.full((n_syms, n_bars), np.nan, dtype='float64')
    sym_net = np.full((n_syms, n_bars), np.nan, dtype='float64')
    sym_to = np.zeros((n_syms, n_bars), dtype='float64')

    portfolio_started = False
    sym_started = np.zeros(n_syms, dtype=bool)
    sym_eval_bars = np.zeros(n_syms, dtype='int64')
    sym_long_bars = np.zeros(n_syms, dtype='int64')
    sym_short_bars = np.zeros(n_syms, dtype='int64')
    sym_active_bars = np.zeros(n_syms, dtype='int64')

    # Stop at t = n_bars - 3 (exec_bar = n_bars - 2): bar n_bars - 1 has no next OPEN yet.
    for t in range(max(0, n_bars - 2)):
        if t >= next_reb:
            col = eff_signal[:, t]
            ok = np.isfinite(col)
            if weighting == 'inv_vol':
                vols_t = vol_mat[:, t]
                ready = ok & np.isfinite(vols_t) & (vols_t > 1e-8)
            else:
                ready = ok
            if np.any(ready):
                portfolio_started = True
                sym_started[ready] = True
                new_w = np.zeros(n_syms, dtype='float64')
                new_sym_w = np.zeros(n_syms, dtype='float64')
                idx = np.where(ready)[0]
                sig_v = np.clip(col[idx], -2.0, 2.0)
                n_ready = len(idx)
                if weighting == 'inv_vol':
                    vols = vol_mat[idx, t]
                    # Each ready symbol gets an equal share of portfolio vol budget;
                    # neutral (0.0) signals stay flat in cash without re-leveraging other legs.
                    raw_w = (sig_v * daily_target_vol) / (vols * math.sqrt(float(n_ready)))
                    # Cap gross leverage at 3.0x to prevent extreme leverage spikes in ultra-low vol
                    gross_lev = float(np.sum(np.abs(raw_w)))
                    if gross_lev > 3.0:
                        raw_w *= 3.0 / gross_lev
                    new_w[idx] = raw_w
                    new_sym_w[idx] = np.clip((sig_v * daily_target_vol) / vols, -3.0, 3.0)
                else:
                    eq_sig = np.clip(sig_v, -1.0, 1.0)
                    new_w[idx] = eq_sig / float(n_ready)
                    new_sym_w[idx] = eq_sig

                if buffer > 0.0 and np.any(cur_w != 0.0):
                    same_side = (cur_w * new_w) > 0.0
                    rel_diff = np.abs(new_w - cur_w) / np.maximum(np.abs(new_w), 1e-12)
                    keep = same_side & (rel_diff < buffer)
                    new_w = np.where(keep, cur_w, new_w)
                if buffer > 0.0 and np.any(cur_sym_w != 0.0):
                    same_s = (cur_sym_w * new_sym_w) > 0.0
                    rel_s = np.abs(new_sym_w - cur_sym_w) / np.maximum(np.abs(new_sym_w), 1e-12)
                    keep_s = same_s & (rel_s < buffer)
                    new_sym_w = np.where(keep_s, cur_sym_w, new_sym_w)

                cur_w = new_w
                cur_sym_w = new_sym_w
                next_reb = t + rebalance_days
            elif portfolio_started:
                # No symbol ready on rebalance day: flatten cleanly instead of freezing stale weights.
                cur_w = np.zeros(n_syms, dtype='float64')
                cur_sym_w = np.zeros(n_syms, dtype='float64')
                next_reb = t + rebalance_days

        exec_bar = t + 1
        prev_w = weights[:, t] if t > 0 else np.zeros(n_syms, dtype='float64')
        prev_sym_w = sym_weights[:, t] if t > 0 else np.zeros(n_syms, dtype='float64')
        if roll_mask is not None:
            rolled_k = roll_mask[:, exec_bar]
            dw = np.where(rolled_k, np.abs(prev_w) + np.abs(cur_w), np.abs(cur_w - prev_w))
            sym_dw = np.where(
                rolled_k, np.abs(prev_sym_w) + np.abs(cur_sym_w), np.abs(cur_sym_w - prev_sym_w),
            )
        else:
            dw = np.abs(cur_w - prev_w)
            sym_dw = np.abs(cur_sym_w - prev_sym_w)
        to = 0.5 * float(np.sum(dw))
        turnover[exec_bar] = to
        sym_to[:, exec_bar] = 0.5 * sym_dw
        weights[:, exec_bar] = cur_w
        sym_weights[:, exec_bar] = cur_sym_w

        ret_k = r_oo[:, exec_bar]
        has_ret = np.isfinite(ret_k)
        r_safe = np.where(has_ret, ret_k, 0.0)

        if portfolio_started and (np.any(has_ret) or to > 0.0):
            has_pos = bool(np.any(cur_w != 0.0))
            g = float(np.dot(cur_w, r_safe)) if has_pos else 0.0
            gross[exec_bar] = g
            net[exec_bar] = g - to * 2.0 * cost_rate
            for s in range(n_syms):
                if not sym_started[s]:
                    continue
                if has_ret[s] or sym_dw[s] > 0.0:
                    sg = cur_sym_w[s] * r_safe[s]
                    sym_gross[s, exec_bar] = sg
                    sym_net[s, exec_bar] = sg - sym_dw[s] * cost_rate
                if has_ret[s]:
                    sym_eval_bars[s] += 1
                    if cur_w[s] > 1e-12:
                        sym_long_bars[s] += 1
                        sym_active_bars[s] += 1
                    elif cur_w[s] < -1e-12:
                        sym_short_bars[s] += 1
                        sym_active_bars[s] += 1

    return {
        'gross': gross,
        'net': net,
        'turnover': turnover,
        'sym_gross': sym_gross,
        'sym_net': sym_net,
        'sym_to': sym_to,
        'weights': weights,
        'sym_eval_bars': sym_eval_bars,
        'sym_long_bars': sym_long_bars,
        'sym_short_bars': sym_short_bars,
        'sym_active_bars': sym_active_bars,
    }


def _evaluate_ts(
    market: MarketData,
    signal: np.ndarray,
    raw_mat: np.ndarray,
    r_oo: np.ndarray,
    vol_mat: np.ndarray,
    *,
    horizons: Sequence[int],
    primary_horizon: int,
    rebalance_days: int,
    n_quantiles: int,
    weighting: Literal['inv_vol', 'equal'],
    cost_bps: float,
    buffer: float,
    ts_threshold: float = 0.0,
    roll_mask: Optional[np.ndarray] = None,
) -> dict[str, Any]:
    dates_str = [str(d) for d in market.dates]
    years_arr = np.array([pd.Timestamp(d).year for d in market.dates], dtype='int64')
    bpy = _bars_per_year(market.dates)
    eff_signal = _apply_ts_threshold(signal, ts_threshold)
    n_syms, n_bars = eff_signal.shape

    coverage = np.isfinite(eff_signal).sum(axis=0).astype('int64')
    valid_cov = coverage[coverage > 0]
    cov_mean = float(np.mean(valid_cov)) if len(valid_cov) else 0.0
    cov_min = int(np.min(valid_cov)) if len(valid_cov) else 0
    cov_max = int(np.max(valid_cov)) if len(valid_cov) else 0

    active_sig = np.isfinite(eff_signal) & (np.abs(eff_signal) > 1e-12)
    decay: list[dict[str, Any]] = []
    primary_fwd = None
    primary_sym_ics: list[float] = []
    primary_daily_ic_proxy = np.full(n_bars, np.nan, dtype='float64')

    for h in horizons:
        fwd = compute_forward_returns(r_oo, h)
        sym_ics = [spearman_1d(eff_signal[s], fwd[s], min_obs=15) for s in range(n_syms)]
        ok_ics = [v for v in sym_ics if math.isfinite(v)]
        mean_ts_ic = float(np.mean(ok_ics)) if ok_ics else math.nan

        # Daily directional hit-correlation series across active (non-neutral) symbols
        # Sign(signal) * (fwd / vol) averaged across active calls on bar t
        daily_edge = _ts_daily_edge(eff_signal, fwd, vol_mat, h)
        nw_t = newey_west_tstat(daily_edge, max_lag=max(1, h - 1))

        sim_h = _simulate_ts_portfolio(
            eff_signal, r_oo, vol_mat,
            rebalance_days=h, weighting=weighting, cost_bps=cost_bps, buffer=buffer,
            bpy=bpy, roll_mask=roll_mask,
        )
        mh = _curve_metrics(sim_h['net'], bpy)
        ok_de = daily_edge[np.isfinite(daily_edge)]
        de_sd = float(np.std(ok_de, ddof=1)) if len(ok_de) > 1 else math.nan
        de_ir = (float(np.mean(ok_de)) / de_sd) if (len(ok_de) > 1 and de_sd > 1e-12) else math.nan

        decay.append({
            'horizon': int(h),
            'rank_ic_mean': _safe_float(mean_ts_ic),
            'rank_icir': _safe_float(de_ir),
            'nw_tstat': _safe_float(nw_t),
            'ls_ann_return': _safe_float(mh['annualized_return']),
            'ls_sharpe': _safe_float(mh['sharpe_ratio']),
        })
        if h == primary_horizon:
            primary_fwd = fwd
            primary_sym_ics = sym_ics
            primary_daily_ic_proxy = daily_edge

    if primary_fwd is None:
        primary_fwd = compute_forward_returns(r_oo, primary_horizon)
        primary_sym_ics = [spearman_1d(eff_signal[s], primary_fwd[s], min_obs=15) for s in range(n_syms)]
        primary_daily_ic_proxy = _ts_daily_edge(eff_signal, primary_fwd, vol_mat, primary_horizon)

    sim = _simulate_ts_portfolio(
        eff_signal, r_oo, vol_mat,
        rebalance_days=rebalance_days, weighting=weighting, cost_bps=cost_bps,
        buffer=buffer, bpy=bpy, roll_mask=roll_mask,
    )

    gross_m = _curve_metrics(sim['gross'], bpy)
    net_m = _curve_metrics(sim['net'], bpy)
    active_mask = np.isfinite(sim['gross'])
    gross_eq = np.where(
        active_mask,
        np.cumprod(1.0 + np.where(active_mask, np.clip(sim['gross'], -0.999999, None), 0.0)),
        np.nan,
    )
    net_eq = np.where(
        active_mask,
        np.cumprod(1.0 + np.where(active_mask, np.clip(sim['net'], -0.999999, None), 0.0)),
        np.nan,
    )

    # TS Quantile Bins: causal rolling percentile of each symbol's own factor binned into Q1..Qn
    eff_q = max(2, min(int(n_quantiles), 10))
    pct_mat = ts_rank_pct(raw_mat, window=min(120, max(20, n_bars // 3)))
    # Use 1-day open-to-open return at t+1 for clean annualized bucket return
    fwd_1 = compute_forward_returns(r_oo, 1)
    eval_day = np.any(np.isfinite(pct_mat) & np.isfinite(fwd_1), axis=0)
    quantiles: list[dict[str, Any]] = []
    q_ann_rets: list[float] = []
    edges = np.linspace(0.0, 1.0, eff_q + 1)

    for qi in range(eff_q):
        lo = edges[qi]
        hi = edges[qi + 1]
        in_bin = np.isfinite(pct_mat) & np.isfinite(fwd_1) & (
            (pct_mat >= lo) & (pct_mat <= hi if qi == eff_q - 1 else pct_mat < hi)
        )
        # Daily average return across symbols currently sitting in bin qi (executed on t+1);
        # empty-bin days inside the evaluated window sit in cash (0.0) so annualized return
        # matches calendar duration and equity curve instead of over-annualizing sparse hits.
        q_daily = np.full(n_bars, np.nan, dtype='float64')
        cnt = in_bin.sum(axis=0)
        mean_r = np.where(
            cnt > 0,
            np.where(in_bin, fwd_1, 0.0).sum(axis=0) / np.maximum(cnt, 1),
            np.where(eval_day, 0.0, np.nan),
        )
        q_daily[1:] = mean_r[:-1]
        qm = _curve_metrics(q_daily, bpy)
        eq = np.cumprod(1.0 + np.where(np.isfinite(q_daily), np.clip(q_daily, -0.999999, None), 0.0))
        eq_out = np.where(active_mask, eq, np.nan)
        quantiles.append({
            'quantile': qi + 1,
            'label': f'Q{qi + 1}',
            'metrics': qm,
            'equity': _safe_series(eq_out),
        })
        q_ann_rets.append(qm['annualized_return'] if qm['annualized_return'] is not None else math.nan)

    mono = spearman_1d(
        np.arange(1, eff_q + 1, dtype='float64'),
        np.array(q_ann_rets, dtype='float64'),
        min_obs=2,
    )

    # Pooled & per-symbol TS-IC summary
    ok_sym_ics = [v for v in primary_sym_ics if math.isfinite(v)]
    mean_ts_ic = float(np.mean(ok_sym_ics)) if ok_sym_ics else math.nan
    pos_ic_pct = float(np.mean([v > 0.0 for v in ok_sym_ics]) * 100.0) if ok_sym_ics else math.nan
    pooled_ic = spearman_1d(eff_signal.ravel(), primary_fwd.ravel(), min_obs=15)

    # Daily directional edge series as IC-style timeline
    ok_de = primary_daily_ic_proxy[np.isfinite(primary_daily_ic_proxy)]
    de_sd = float(np.std(ok_de, ddof=1)) if len(ok_de) > 1 else math.nan
    de_ir = (float(np.mean(ok_de)) / de_sd) if (len(ok_de) > 1 and de_sd > 1e-12) else math.nan
    nw_t = newey_west_tstat(primary_daily_ic_proxy, max_lag=max(1, primary_horizon - 1))
    de_win = float(np.mean(ok_de > 0.0) * 100.0) if len(ok_de) else math.nan

    cum_edge = np.cumsum(np.where(np.isfinite(primary_daily_ic_proxy), primary_daily_ic_proxy, 0.0))
    cum_edge = np.where(np.cumsum(np.isfinite(primary_daily_ic_proxy)) > 0, cum_edge, np.nan)
    roll_edge = np.full(n_bars, np.nan, dtype='float64')
    for t in range(n_bars):
        sl = primary_daily_ic_proxy[max(0, t - 59):t + 1]
        ok_s = sl[np.isfinite(sl)]
        if len(ok_s) >= 10:
            roll_edge[t] = float(np.mean(ok_s))

    # Signal autocorrelation across time
    autocorr: dict[str, Optional[float]] = {}
    for lag in (1, 5, 20):
        vals = [spearman_1d(eff_signal[s, lag:], eff_signal[s, :-lag], min_obs=15) for s in range(n_syms)]
        ok_v = [v for v in vals if math.isfinite(v)]
        autocorr[f'lag_{lag}'] = _safe_float(float(np.mean(ok_v))) if ok_v else None

    active_to = sim['turnover'][active_mask]
    ann_turnover = float(np.mean(active_to) * bpy) if len(active_to) else 0.0

    # Active / neutral position ratios across evaluated symbol-bars
    tot_eval_bars = int(np.sum(sim['sym_eval_bars']))
    tot_active_bars = int(np.sum(sim['sym_active_bars']))
    tot_long_bars = int(np.sum(sim['sym_long_bars']))
    tot_short_bars = int(np.sum(sim['sym_short_bars']))
    active_pct = (tot_active_bars / tot_eval_bars * 100.0) if tot_eval_bars > 0 else 0.0
    long_pct = (tot_long_bars / tot_eval_bars * 100.0) if tot_eval_bars > 0 else 0.0
    short_pct = (tot_short_bars / tot_eval_bars * 100.0) if tot_eval_bars > 0 else 0.0
    flat_pct = max(0.0, 100.0 - active_pct)

    # By-year breakdown
    by_year: list[dict[str, Any]] = []
    for yr in sorted(set(int(y) for y in years_arr)):
        ym = years_arr == yr
        y_ics = [spearman_1d(eff_signal[s, ym], primary_fwd[s, ym], min_obs=10) for s in range(n_syms)]
        ok_yi = [v for v in y_ics if math.isfinite(v)]
        y_ic_m = float(np.mean(ok_yi)) if ok_yi else math.nan
        y_de = primary_daily_ic_proxy[ym]
        ok_yd = y_de[np.isfinite(y_de)]
        y_de_sd = float(np.std(ok_yd, ddof=1)) if len(ok_yd) > 1 else math.nan
        y_ir = (float(np.mean(ok_yd)) / y_de_sd) if (len(ok_yd) > 1 and y_de_sd > 1e-12) else math.nan
        y_pm = _curve_metrics(sim['net'][ym], bpy, span_bars=int(np.sum(ym)))
        y_cov = coverage[ym]
        by_year.append({
            'year': yr,
            'n_bars': int(np.sum(ym)),
            'rank_ic_mean': _safe_float(y_ic_m),
            'rank_icir': _safe_float(y_ir),
            'ann_return': _safe_float(y_pm['annualized_return']),
            'total_return': _safe_float(y_pm['total_return']),
            'sharpe_ratio': _safe_float(y_pm['sharpe_ratio']),
            'max_drawdown': _safe_float(y_pm['max_drawdown']),
            'avg_coverage': round(float(np.mean(y_cov)), 1) if len(y_cov) else 0.0,
        })

    # By-symbol breakdown (standalone TS performance per variety)
    by_symbol: list[dict[str, Any]] = []
    for si, sym in enumerate(market.symbols):
        s_sig = eff_signal[si]
        ok_s = s_sig[np.isfinite(s_sig)]
        sm = _curve_metrics(sim['sym_net'][si], bpy)
        s_ic = primary_sym_ics[si]
        s_act = active_sig[si] & np.isfinite(primary_fwd[si])
        s_nw = newey_west_tstat(
            np.where(s_act, np.sign(eff_signal[si]) * primary_fwd[si], np.nan),
            max_lag=max(1, primary_horizon - 1),
        )
        sym_eval_mask = np.isfinite(sim['sym_gross'][si])
        s_to = float(np.mean(sim['sym_to'][si, sym_eval_mask]) * bpy) if np.any(sym_eval_mask) else 0.0
        se = int(sim['sym_eval_bars'][si])
        s_active_pct = (int(sim['sym_active_bars'][si]) / se * 100.0) if se > 0 else 0.0
        s_long_pct = (int(sim['sym_long_bars'][si]) / se * 100.0) if se > 0 else 0.0
        s_short_pct = (int(sim['sym_short_bars'][si]) / se * 100.0) if se > 0 else 0.0
        by_symbol.append({
            'symbol': sym,
            'coverage_pct': round(float(len(ok_s)) / max(1, n_bars) * 100.0, 1),
            'active_pct': round(s_active_pct, 1),
            'long_pct': round(s_long_pct, 1),
            'short_pct': round(s_short_pct, 1),
            'flat_pct': round(max(0.0, 100.0 - s_active_pct), 1),
            'ts_rank_ic': _safe_float(s_ic),
            'nw_tstat': _safe_float(s_nw),
            'ann_return': _safe_float(sm['annualized_return']),
            'sharpe_ratio': _safe_float(sm['sharpe_ratio']),
            'max_drawdown': _safe_float(sm['max_drawdown']),
            'ann_turnover': _safe_float(s_to),
        })
    by_symbol.sort(key=lambda r: (r['sharpe_ratio'] is not None, r['sharpe_ratio'] or -1e9), reverse=True)

    summary = {
        'mode': 'ts',
        'primary_horizon': int(primary_horizon),
        'ts_threshold': float(ts_threshold),
        'rank_ic_mean': _safe_float(mean_ts_ic),
        'pooled_rank_ic': _safe_float(pooled_ic),
        'pos_ic_symbol_pct': _safe_float(pos_ic_pct),
        'rank_icir': _safe_float(de_ir),
        'rank_ic_win_rate': _safe_float(de_win),
        'nw_tstat': _safe_float(nw_t),
        'ls_ann_return': _safe_float(net_m['annualized_return']),
        'ls_gross_ann_return': _safe_float(gross_m['annualized_return']),
        'ls_sharpe': _safe_float(net_m['sharpe_ratio']),
        'ls_gross_sharpe': _safe_float(gross_m['sharpe_ratio']),
        'ls_max_drawdown': _safe_float(net_m['max_drawdown']),
        'ls_calmar': _safe_float(net_m['calmar_ratio']),
        'monotonicity': _safe_float(mono),
        'ann_turnover': _safe_float(ann_turnover),
        'active_pct': round(active_pct, 1),
        'long_pct': round(long_pct, 1),
        'short_pct': round(short_pct, 1),
        'flat_pct': round(flat_pct, 1),
        'avg_coverage': round(cov_mean, 1),
        'min_coverage': cov_min,
        'max_coverage': cov_max,
        'n_quantiles': eff_q,
    }

    return {
        'summary': summary,
        'primary_fwd': primary_fwd,
        'dates': dates_str,
        'ic_series': {
            'dates': dates_str,
            'rank_ic': _safe_series(primary_daily_ic_proxy),
            'rolling_ic': _safe_series(roll_edge),
            'cum_rank_ic': _safe_series(cum_edge),
        },
        'decay': decay,
        'quantiles': quantiles,
        'portfolio': {
            'dates': dates_str,
            'gross_equity': _safe_series(gross_eq),
            'net_equity': _safe_series(net_eq),
            'gross_metrics': gross_m,
            'net_metrics': net_m,
        },
        'autocorr': autocorr,
        'coverage_series': coverage.tolist(),
        'by_year': by_year,
        'by_symbol': by_symbol,
    }


# ---------------------------------------------------------------------
# Unified entry point
# ---------------------------------------------------------------------

def run_factor_evaluation(
    market: MarketData,
    factor_items: Sequence[dict[str, Any]] | str,
    *,
    mode: Literal['cs', 'ts'] = 'cs',
    preprocess: str = 'auto',
    combine_method: Literal['weighted', 'icir_weighted', 'orthogonal'] = 'weighted',
    horizons: Sequence[int] = DEFAULT_HORIZONS,
    rebalance_days: int = 5,
    n_quantiles: int = 5,
    weighting: Literal['inv_vol', 'equal'] = 'inv_vol',
    vol_window: int = 20,
    min_cs: int = 4,
    cost_bps: float = 2.0,
    buffer: float = 0.0,
    ts_threshold: float = 0.0,
    check_library_corr: bool = False,
    redundancy_threshold: float = REDUNDANCY_THRESHOLD,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Run full vectorized factor evaluation over ``market``.

    Returns ``{'summary', 'report', 'series_by_symbol'}``.
    """
    items = parse_factor_spec(factor_items) if isinstance(factor_items, str) else list(factor_items)
    if mode not in ('cs', 'ts'):
        raise ValueError(f"mode must be 'cs' or 'ts', got {mode!r}")
    if mode == 'cs' and len(market.symbols) < 2:
        raise ValueError('Cross-sectional (cs) evaluation requires at least 2 symbols')
    if combine_method not in ('weighted', 'icir_weighted', 'orthogonal'):
        raise ValueError(f'Unsupported combine_method {combine_method!r}')
    if weighting not in ('inv_vol', 'equal'):
        raise ValueError(f"weighting must be 'inv_vol' or 'equal', got {weighting!r}")
    if isinstance(rebalance_days, bool) or int(rebalance_days) < 1:
        raise ValueError(f'rebalance_days must be an integer >= 1, got {rebalance_days!r}')
    rebalance_days = int(rebalance_days)
    if isinstance(n_quantiles, bool) or int(n_quantiles) < 2:
        raise ValueError(f'n_quantiles must be an integer >= 2, got {n_quantiles!r}')
    n_quantiles = int(n_quantiles)
    if isinstance(vol_window, bool) or int(vol_window) < 2:
        raise ValueError(f'vol_window must be an integer >= 2, got {vol_window!r}')
    vol_window = int(vol_window)
    cost_bps_val = float(cost_bps)
    if not math.isfinite(cost_bps_val) or cost_bps_val < 0.0:
        raise ValueError(f'cost_bps must be a finite number >= 0, got {cost_bps!r}')
    buffer_val = float(buffer)
    if not math.isfinite(buffer_val) or not (0.0 <= buffer_val <= 0.5):
        raise ValueError(f'buffer must be a finite number in [0, 0.5], got {buffer!r}')
    ts_thresh_val = float(ts_threshold)
    if not math.isfinite(ts_thresh_val) or ts_thresh_val < 0.0:
        raise ValueError(f'ts_threshold must be a finite number >= 0, got {ts_threshold!r}')
    eff_ts_threshold = ts_thresh_val if mode == 'ts' else 0.0
    cost_bps = cost_bps_val
    buffer = buffer_val

    clean_horizons = sorted({int(h) for h in horizons if int(h) > 0})
    if not clean_horizons:
        clean_horizons = list(DEFAULT_HORIZONS)
    # Primary horizon matches rebalance_days when present, else nearest horizon
    primary_h = rebalance_days if rebalance_days in clean_horizons else min(
        clean_horizons, key=lambda h: abs(h - rebalance_days),
    )

    ctx = FactorContext(market)
    r_oo = compute_open_to_open_returns(market)
    roll_mask = compute_roll_mask(market)

    # Strictly causal volatility computed from close-to-close roll-adjusted returns (<= bar t)
    adj_close = ctx.panel_adjusted('close')
    cc_ret = ts_returns(adj_close, 1, log=True)
    vol_mat = ts_ewma_vol(cc_ret, span=vol_window, annualize=False)

    synth = synthesize_factors(
        ctx,
        items,
        mode=mode,
        preprocess=preprocess,
        combine_method=combine_method,
        r_oo=r_oo,
        horizon=primary_h,
        min_cs=min_cs,
    )
    if cancel_check is not None and cancel_check():
        return {'cancelled': True, 'summary': {}, 'report': {}, 'series_by_symbol': {}}
    signal = synth['signal']
    raw_comp = synth['raw_composite']
    components = synth['components']
    eval_signal = _apply_ts_threshold(signal, eff_ts_threshold) if mode == 'ts' else signal

    if mode == 'cs':
        ev = _evaluate_cs(
            market, eval_signal, raw_comp, r_oo, vol_mat,
            horizons=clean_horizons,
            primary_horizon=primary_h,
            rebalance_days=rebalance_days,
            n_quantiles=n_quantiles,
            weighting=weighting,
            min_cs=min_cs,
            cost_bps=cost_bps,
            buffer=buffer,
            roll_mask=roll_mask,
        )
    else:
        ev = _evaluate_ts(
            market, eval_signal, raw_comp, r_oo, vol_mat,
            horizons=clean_horizons,
            primary_horizon=primary_h,
            rebalance_days=rebalance_days,
            n_quantiles=n_quantiles,
            weighting=weighting,
            cost_bps=cost_bps,
            buffer=buffer,
            ts_threshold=eff_ts_threshold,
            roll_mask=roll_mask,
        )

    if cancel_check is not None and cancel_check():
        return {'cancelled': True, 'summary': {}, 'report': {}, 'series_by_symbol': {}}

    primary_fwd = ev['primary_fwd']
    eff_min_cs = max(2, min(min_cs, ctx.n_symbols))

    # Multi-factor component standalone metrics + pairwise correlation matrix
    component_stats: list[dict[str, Any]] = []
    corr_matrix = None
    if len(components) >= 2:
        bpy = _bars_per_year(market.dates)
        for comp in components:
            cm = comp['norm']
            if mode == 'cs':
                ric = _cs_rank_ic_series(cm, primary_fwd, min_cs=eff_min_cs)
                ok = ric[np.isfinite(ric)]
                ic_m = float(np.mean(ok)) if len(ok) else math.nan
                ic_sd = float(np.std(ok, ddof=1)) if len(ok) > 1 else math.nan
                icir = (ic_m / ic_sd) if (math.isfinite(ic_sd) and ic_sd > 1e-12) else math.nan
                csim = _simulate_cs_quantiles(
                    cm, r_oo, vol_mat,
                    n_quantiles=ev['summary']['n_quantiles'],
                    rebalance_days=rebalance_days,
                    weighting=weighting,
                    min_cs=eff_min_cs,
                    cost_bps=cost_bps,
                    buffer=buffer,
                    roll_mask=roll_mask,
                )
                pm = _curve_metrics(csim['ls_net'], bpy)
                active_m = np.isfinite(csim['ls_gross'])
                c_to = float(np.mean(csim['ls_turnover'][active_m]) * bpy) if np.any(active_m) else 0.0
            else:
                cm_eff = _apply_ts_threshold(cm, eff_ts_threshold)
                s_ics = [spearman_1d(cm_eff[s], primary_fwd[s], min_obs=15) for s in range(ctx.n_symbols)]
                ok_s = [v for v in s_ics if math.isfinite(v)]
                ic_m = float(np.mean(ok_s)) if ok_s else math.nan
                c_de = _ts_daily_edge(cm_eff, primary_fwd, vol_mat, primary_h)
                ok_cde = c_de[np.isfinite(c_de)]
                cde_sd = float(np.std(ok_cde, ddof=1)) if len(ok_cde) > 1 else math.nan
                icir = (float(np.mean(ok_cde)) / cde_sd) if (len(ok_cde) > 1 and cde_sd > 1e-12) else math.nan
                tsim = _simulate_ts_portfolio(
                    cm_eff, r_oo, vol_mat,
                    rebalance_days=rebalance_days, weighting=weighting,
                    cost_bps=cost_bps, buffer=buffer, bpy=bpy, roll_mask=roll_mask,
                )
                pm = _curve_metrics(tsim['net'], bpy)
                active_m = np.isfinite(tsim['gross'])
                c_to = float(np.mean(tsim['turnover'][active_m]) * bpy) if np.any(active_m) else 0.0
            component_stats.append({
                'id': comp['id'],
                'key': comp['key'],
                'label': comp['display_label'],
                'weight': comp['weight'],
                'params': comp['params'],
                'rank_ic_mean': _safe_float(ic_m),
                'rank_icir': _safe_float(icir),
                'ann_return': _safe_float(pm['annualized_return']),
                'sharpe_ratio': _safe_float(pm['sharpe_ratio']),
                'max_drawdown': _safe_float(pm['max_drawdown']),
                'ann_turnover': _safe_float(c_to),
            })

        entries = [
            (
                c['id'],
                _apply_ts_threshold(c['norm'], eff_ts_threshold) if mode == 'ts' and eff_ts_threshold > 0.0 else c['norm'],
            )
            for c in components
        ]
        corr_matrix = compute_correlation_matrix(
            entries, mode=mode, fwd_ret=primary_fwd, min_cs=eff_min_cs,
        )

    library_corr: Optional[list[dict[str, Any]]] = None
    if check_library_corr:
        if cancel_check is not None and cancel_check():
            return {'cancelled': True, 'summary': {}, 'report': {}, 'series_by_symbol': {}}
        exclude = [c['key'] for c in components]
        library_corr = check_library_redundancy(
            ctx,
            eval_signal,
            exclude_keys=exclude,
            mode=mode,
            fwd_ret=primary_fwd,
            min_cs=eff_min_cs,
            threshold=redundancy_threshold,
            preprocess=preprocess,
            ts_threshold=eff_ts_threshold,
        )

    redundant_count = sum(1 for row in (library_corr or []) if row.get('redundant'))
    if corr_matrix is not None:
        sc = corr_matrix['signal_corr']
        max_pair = 0.0
        for i in range(len(sc)):
            for j in range(i + 1, len(sc)):
                val = sc[i][j]
                if val is not None and abs(val) > max_pair:
                    max_pair = abs(val)
        ev['summary']['max_pair_corr'] = round(max_pair, 4)
    if library_corr is not None:
        ev['summary']['redundant_library_count'] = redundant_count

    dates_str = ev['dates']
    series_by_symbol = {
        sym: {
            'dates': dates_str,
            'raw': _safe_series(raw_comp[si]),
            'signal': _safe_series(eval_signal[si]),
        }
        for si, sym in enumerate(market.symbols)
    }

    report = {
        'mode': mode,
        'factors': [
            {'key': c['key'], 'label': c['label'], 'weight': c['weight'], 'params': c['params']}
            for c in components
        ],
        'combine_method': combine_method,
        'preprocess': preprocess,
        'rebalance_days': int(rebalance_days),
        'weighting': weighting,
        'vol_window': int(vol_window),
        'cost_bps': float(cost_bps),
        'buffer': float(buffer),
        'ts_threshold': eff_ts_threshold,
        'summary': ev['summary'],
        'ic_series': ev['ic_series'],
        'decay': ev['decay'],
        'quantiles': ev['quantiles'],
        'portfolio': ev['portfolio'],
        'autocorr': ev['autocorr'],
        'coverage_series': ev['coverage_series'],
        'by_year': ev['by_year'],
        'by_symbol': ev['by_symbol'],
        'component_stats': component_stats,
        'corr_matrix': corr_matrix,
        'library_corr': library_corr,
    }
    return {
        'summary': ev['summary'],
        'report': report,
        'series_by_symbol': series_by_symbol,
    }
