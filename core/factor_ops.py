"""Strictly causal panel operators for commodity futures factor research.

Every operator accepts and returns a 2D ``float64`` matrix with shape
``(n_symbols, n_bars)`` (or 1D ``(n_bars,)`` where explicitly noted), matching
``ProductPanel``'s per-symbol contiguous memory layout.

All time-series operators are strictly causal (output at bar ``t`` depends only
on inputs ``<= t``). All cross-sectional operators run independently per bar
``t`` over finite entries only, preserving ``NaN`` masks cleanly.
"""

from __future__ import annotations

import math
from typing import Literal

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

__all__ = [
    'ts_returns',
    'ts_sma',
    'ts_ema',
    'ts_std',
    'ts_ewma_vol',
    'ts_zscore',
    'ts_rank_pct',
    'ts_skew',
    'ts_forecast_scale',
    'cs_winsorize',
    'cs_rank_1d',
    'cs_rank',
    'cs_zscore',
    'cs_demean',
    'preprocess_factor',
]


def _as_2d(mat: np.ndarray) -> tuple[np.ndarray, bool]:
    arr = np.asarray(mat, dtype='float64')
    if arr.ndim == 1:
        return arr[None, :], True
    if arr.ndim != 2:
        raise ValueError(f'Expected 1D or 2D array, got shape {arr.shape}')
    return arr, False


# ---------------------------------------------------------------------
# Time-series operators (axis=1, strictly causal)
# ---------------------------------------------------------------------

def ts_returns(prices: np.ndarray, periods: int = 1, *, log: bool = True) -> np.ndarray:
    """Strictly causal ``periods``-bar returns along axis=1.

    Dark/missing bars remain ``NaN`` in the output, while the lagged reference
    price at ``t - periods`` causally carries forward the most recent positive
    finite print ``<= t - periods`` so a single internal dark bar in a union
    calendar does not drop the recovery-day move or punch spurious NaN holes.
    """
    if periods <= 0:
        raise ValueError(f'periods must be positive, got {periods}')
    arr, was_1d = _as_2d(prices)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    if n_bars <= periods:
        return out[0] if was_1d else out

    # Strictly causal forward-fill used solely for the lagged reference ``t - periods``.
    pos_valid = np.isfinite(arr) & (arr > 0.0)
    idx = np.where(pos_valid, np.arange(n_bars, dtype='int64')[None, :], -1)
    np.maximum.accumulate(idx, axis=1, out=idx)
    safe_idx = np.maximum(idx, 0)
    ffilled = np.where(idx >= 0, arr[np.arange(n_syms)[:, None], safe_idx], np.nan)

    prev = ffilled[:, :-periods]
    curr = arr[:, periods:]
    ok = np.isfinite(prev) & np.isfinite(curr) & (prev > 0.0) & (curr > 0.0)
    with np.errstate(divide='ignore', invalid='ignore'):
        if log:
            vals = np.where(ok, np.log(np.where(ok, curr / prev, 1.0)), np.nan)
        else:
            vals = np.where(ok, np.where(ok, curr / prev - 1.0, np.nan), np.nan)
    out[:, periods:] = vals
    return out[0] if was_1d else out


def ts_sma(mat: np.ndarray, window: int, *, min_periods: int | None = None) -> np.ndarray:
    """Causal rolling mean along axis=1, ignoring internal NaNs."""
    if window <= 0:
        raise ValueError(f'window must be positive, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = window if min_periods is None else max(1, min(int(min_periods), window))
    if n_bars == 0:
        return out[0] if was_1d else out
    finite = np.isfinite(arr)
    vals = np.where(finite, arr, 0.0)
    csum = np.cumsum(vals, axis=1)
    ccnt = np.cumsum(finite.astype('int64'), axis=1)
    win_sum = csum.copy()
    win_cnt = ccnt.copy()
    if n_bars > window:
        win_sum[:, window:] -= csum[:, :-window]
        win_cnt[:, window:] -= ccnt[:, :-window]
    ok = finite & (win_cnt >= req)
    with np.errstate(divide='ignore', invalid='ignore'):
        out = np.where(ok, win_sum / np.maximum(win_cnt, 1), np.nan)
    return out[0] if was_1d else out


def ts_ema(mat: np.ndarray, span: int) -> np.ndarray:
    """Strictly causal exponential moving average (alpha = 2 / (span + 1)).

    Missing (NaN) bars carry state forward without updating, while emitting NaN
    on dark bars so gaps never fabricate values.
    """
    if span <= 0:
        raise ValueError(f'span must be positive, got {span}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    alpha = 2.0 / (float(span) + 1.0)
    one_m = 1.0 - alpha
    for s in range(n_syms):
        row = arr[s]
        dst = out[s]
        ema = math.nan
        for i in range(n_bars):
            v = float(row[i])
            if not math.isfinite(v):
                continue
            if not math.isfinite(ema):
                ema = v
            else:
                ema = alpha * v + one_m * ema
            dst[i] = ema
    return out[0] if was_1d else out


def ts_std(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
    ddof: int = 1,
) -> np.ndarray:
    """Causal rolling standard deviation along axis=1."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(ddof + 1, window if min_periods is None else min(int(min_periods), window))
    if n_bars < req:
        return out[0] if was_1d else out

    # Use sliding_window_view on full windows for numerical stability (avoid catastrophic
    # cancellation of E[X^2] - E[X]^2 when price levels are large).
    for s in range(n_syms):
        row = arr[s]
        # Warmup prefix [0 .. window - 2] if min_periods < window
        prefix_end = min(n_bars, window - 1)
        for i in range(req - 1, prefix_end):
            if not math.isfinite(row[i]):
                continue
            sl = row[:i + 1]
            ok = sl[np.isfinite(sl)]
            if len(ok) >= req:
                out[s, i] = float(np.std(ok, ddof=ddof))
        if n_bars >= window:
            w = sliding_window_view(row, window)
            finite = np.isfinite(w)
            cnt = finite.sum(axis=1)
            cur_ok = np.isfinite(row[window - 1:]) & (cnt >= req)
            if np.any(cur_ok):
                wg = w[cur_ok]
                fg = finite[cur_ok]
                cg = cnt[cur_ok].astype('float64')
                mean = np.where(fg, wg, 0.0).sum(axis=1) / cg
                diff = np.where(fg, wg - mean[:, None], 0.0)
                var = (diff * diff).sum(axis=1) / np.maximum(cg - ddof, 1.0)
                out[s, window - 1:][cur_ok] = np.sqrt(np.maximum(var, 0.0))
    return out[0] if was_1d else out


def ts_ewma_vol(
    daily_returns: np.ndarray,
    span: int = 20,
    *,
    min_periods: int | None = None,
    annualize: bool = True,
    trading_days: float = 252.0,
) -> np.ndarray:
    """Causal exponentially weighted return volatility (PySystemTrade style)."""
    if span <= 1:
        raise ValueError(f'span must be > 1, got {span}')
    arr, was_1d = _as_2d(daily_returns)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(2, min(span, 10) if min_periods is None else int(min_periods))
    lam = 1.0 - 2.0 / (float(span) + 1.0)
    alpha = 1.0 - lam
    scale = math.sqrt(float(trading_days)) if annualize else 1.0

    for s in range(n_syms):
        row = arr[s]
        dst = out[s]
        mean = 0.0
        var = 0.0
        count = 0
        for i in range(n_bars):
            r = float(row[i])
            if not math.isfinite(r):
                continue
            count += 1
            if count == 1:
                mean = r
                var = r * r
            else:
                diff = r - mean
                mean = lam * mean + alpha * r
                var = lam * var + alpha * (diff * diff)
            if count >= req and var > 0.0:
                dst[i] = math.sqrt(var) * scale
    return out[0] if was_1d else out


def ts_zscore(
    mat: np.ndarray,
    window: int = 60,
    *,
    min_periods: int | None = None,
    clip: float | None = 3.0,
) -> np.ndarray:
    """Causal rolling z-score ``(x - mean) / std`` along axis=1."""
    req = max(5, window // 3) if min_periods is None else int(min_periods)
    mean = ts_sma(mat, window, min_periods=req)
    std = ts_std(mat, window, min_periods=req, ddof=1)
    arr, was_1d = _as_2d(mat)
    m2, _ = _as_2d(mean)
    s2, _ = _as_2d(std)
    ok = np.isfinite(arr) & np.isfinite(m2) & np.isfinite(s2) & (s2 > 1e-12)
    with np.errstate(divide='ignore', invalid='ignore'):
        out = np.where(ok, (arr - m2) / np.where(ok, s2, 1.0), np.nan)
    if clip is not None and clip > 0:
        out = np.where(np.isfinite(out), np.clip(out, -float(clip), float(clip)), np.nan)
    return out[0] if was_1d else out


def ts_rank_pct(
    mat: np.ndarray,
    window: int = 120,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Causal percentile rank of ``x[t]`` over ``x[t - window + 1 : t + 1]`` in ``[0, 1]``."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(5, window // 4) if min_periods is None else max(2, int(min_periods))
    if n_bars < req:
        return out[0] if was_1d else out

    for s in range(n_syms):
        row = arr[s]
        prefix_end = min(n_bars, window - 1)
        for i in range(req - 1, prefix_end):
            v = row[i]
            if not math.isfinite(v):
                continue
            sl = row[:i + 1]
            ok = sl[np.isfinite(sl)]
            if len(ok) >= req:
                # Mid-rank convention for ties: (count(<) + 0.5 * count(==)) / n
                lt = float(np.sum(ok < v))
                eq = float(np.sum(ok == v))
                out[s, i] = (lt + 0.5 * (eq - 1.0)) / max(1.0, float(len(ok) - 1))
        if n_bars >= window:
            w = sliding_window_view(row, window)
            cur = row[window - 1:]
            valid = np.isfinite(w)
            cnt = valid.sum(axis=1)
            good = np.isfinite(cur) & (cnt >= req)
            if np.any(good):
                wg = w[good]
                vg = valid[good]
                cg = cur[good, None]
                lt = (vg & (wg < cg)).sum(axis=1).astype('float64')
                eq = (vg & (wg == cg)).sum(axis=1).astype('float64')
                denom = np.maximum(cnt[good].astype('float64') - 1.0, 1.0)
                out[s, window - 1:][good] = (lt + 0.5 * (eq - 1.0)) / denom
    return out[0] if was_1d else out


def ts_skew(
    mat: np.ndarray,
    window: int = 60,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Causal rolling sample skewness along axis=1."""
    if window < 3:
        raise ValueError(f'window must be >= 3, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(3, min(window, max(10, window // 2) if min_periods is None else int(min_periods)))
    if n_bars < req:
        return out[0] if was_1d else out

    for s in range(n_syms):
        row = arr[s]
        # Warmup prefix [req - 1 .. window - 2] when min_periods < window
        prefix_end = min(n_bars, window - 1)
        for i in range(req - 1, prefix_end):
            if not math.isfinite(row[i]):
                continue
            sl = row[:i + 1]
            ok = sl[np.isfinite(sl)]
            n_ok = len(ok)
            if n_ok >= req and n_ok > 2:
                mu = float(np.mean(ok))
                diff = ok - mu
                m2 = float(np.mean(diff * diff))
                if m2 > 1e-24:
                    m3 = float(np.mean(diff * diff * diff))
                    g1 = m3 / (m2 ** 1.5)
                    adj = math.sqrt(n_ok * (n_ok - 1.0)) / (n_ok - 2.0)
                    out[s, i] = adj * g1
        if n_bars >= window:
            w = sliding_window_view(row, window)
            valid = np.isfinite(w)
            cnt = valid.sum(axis=1)
            good = np.isfinite(row[window - 1:]) & (cnt >= req)
            if not np.any(good):
                continue
            wg = w[good]
            vg = valid[good]
            n = cnt[good].astype('float64')
            mean = np.where(vg, wg, 0.0).sum(axis=1) / n
            diff = np.where(vg, wg - mean[:, None], 0.0)
            m2 = (diff * diff).sum(axis=1) / n
            m3 = (diff * diff * diff).sum(axis=1) / n
            with np.errstate(divide='ignore', invalid='ignore'):
                # Adjusted Fisher-Pearson sample skewness
                g1 = np.where(m2 > 1e-24, m3 / (m2 ** 1.5), np.nan)
                adj = np.sqrt(n * (n - 1.0)) / np.maximum(n - 2.0, 1.0)
                out[s, window - 1:][good] = np.where(n > 2.0, adj * g1, np.nan)
    return out[0] if was_1d else out


def ts_forecast_scale(
    mat: np.ndarray,
    window: int = 252,
    *,
    min_periods: int = 30,
    cap: float = 2.0,
) -> np.ndarray:
    """Causal PySystemTrade-style forecast scaling.

    Divides each symbol's active (non-zero) raw series by its causal rolling
    mean absolute value over active bars so average ``|active signal| ~= 1.0``,
    then caps to ``[-cap, cap]`` (equivalent to Rob Carver's avg-abs-10, cap-20
    divided by 10). Exact ``0.0`` (neutral/flat) observations are preserved as
    ``0.0`` once ``min_periods`` finite bars have been observed, without
    diluting the active scaling denominator.
    """
    if window <= 0:
        raise ValueError(f'window must be positive, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(1, min(int(min_periods), window))
    if n_bars == 0:
        return out[0] if was_1d else out

    finite = np.isfinite(arr)
    abs_arr = np.where(finite, np.abs(arr), 0.0)
    nz = finite & (abs_arr > 1e-12)

    fin_csum = np.cumsum(finite.astype('int64'), axis=1)
    nz_csum = np.cumsum(nz.astype('int64'), axis=1)
    abs_csum = np.cumsum(np.where(nz, abs_arr, 0.0), axis=1)

    win_fin = fin_csum.copy()
    win_nz = nz_csum.copy()
    win_abs = abs_csum.copy()
    if n_bars > window:
        win_fin[:, window:] -= fin_csum[:, :-window]
        win_nz[:, window:] -= nz_csum[:, :-window]
        win_abs[:, window:] -= abs_csum[:, :-window]

    ready = finite & (win_fin >= req)
    active = ready & nz & (win_nz > 0)
    with np.errstate(divide='ignore', invalid='ignore'):
        safe_abs_sum = np.maximum(win_abs, abs_arr)
        am = np.where(active, safe_abs_sum / np.maximum(win_nz, 1), 1.0)
        scaled = np.where(active, arr / am, np.where(ready, 0.0, np.nan))
    if cap > 0:
        scaled = np.where(np.isfinite(scaled), np.clip(scaled, -float(cap), float(cap)), np.nan)
    return scaled[0] if was_1d else scaled


# ---------------------------------------------------------------------
# Cross-sectional operators (axis=0, strictly per bar)
# ---------------------------------------------------------------------

def cs_rank_1d(vals: np.ndarray, *, center: bool = False) -> np.ndarray:
    """Tie-averaged cross-sectional percentile rank in ``[0, 1]`` (or ``[-1, 1]`` if centered)."""
    arr = np.asarray(vals, dtype='float64')
    out = np.full_like(arr, np.nan, dtype='float64')
    ok = np.isfinite(arr)
    m = int(ok.sum())
    if m == 0:
        return out
    if m == 1:
        out[ok] = 0.0 if center else 0.5
        return out
    v = arr[ok]
    order = np.argsort(v, kind='mergesort')
    ranks = np.empty(m, dtype='float64')
    sv = v[order]
    j = 0
    while j < m:
        k = j + 1
        while k < m and sv[k] == sv[j]:
            k += 1
        ranks[order[j:k]] = 0.5 * (j + k - 1) / (m - 1)
        j = k
    if center:
        ranks = 2.0 * ranks - 1.0
    out[ok] = ranks
    return out


def cs_rank(mat: np.ndarray, *, center: bool = True) -> np.ndarray:
    """Apply :func:`cs_rank_1d` independently to each bar column."""
    arr, was_1d = _as_2d(mat)
    out = np.full_like(arr, np.nan, dtype='float64')
    for i in range(arr.shape[1]):
        out[:, i] = cs_rank_1d(arr[:, i], center=center)
    return out[0] if was_1d else out


def cs_winsorize(
    mat: np.ndarray,
    *,
    method: Literal['mad', 'quantile'] = 'mad',
    k: float = 3.0,
) -> np.ndarray:
    """Winsorize cross-sectional outliers independently per bar."""
    arr, was_1d = _as_2d(mat)
    out = np.full_like(arr, np.nan, dtype='float64')
    for i in range(arr.shape[1]):
        col = arr[:, i]
        ok = np.isfinite(col)
        m = int(ok.sum())
        if m == 0:
            continue
        v = col[ok]
        if m < 3:
            out[ok, i] = v
            continue
        if method == 'mad':
            med = float(np.median(v))
            mad = float(np.median(np.abs(v - med)))
            if mad > 1e-12:
                # 1.4826 converts MAD to consistent Gaussian std scale
                span = float(k) * 1.4826 * mad
                out[ok, i] = np.clip(v, med - span, med + span)
            else:
                out[ok, i] = v
        elif method == 'quantile':
            lo_q = max(0.0, min(0.49, float(k)))
            lo, hi = np.quantile(v, [lo_q, 1.0 - lo_q])
            out[ok, i] = np.clip(v, lo, hi)
        else:
            raise ValueError(f'Unsupported winsorize method {method!r}')
    return out[0] if was_1d else out


def cs_zscore(
    mat: np.ndarray,
    *,
    winsorize_k: float | None = 3.0,
    clip: float | None = 3.0,
) -> np.ndarray:
    """Cross-sectional z-score per bar (optionally MAD-winsorized and clipped)."""
    arr, was_1d = _as_2d(mat)
    work = cs_winsorize(arr, method='mad', k=winsorize_k) if (winsorize_k and winsorize_k > 0) else arr
    out = np.full_like(work, np.nan, dtype='float64')
    for i in range(work.shape[1]):
        col = work[:, i]
        ok = np.isfinite(col)
        if int(ok.sum()) < 2:
            continue
        v = col[ok]
        mu = float(np.mean(v))
        sd = float(np.std(v, ddof=0))
        if sd <= 1e-12:
            continue
        z = (v - mu) / sd
        if clip is not None and clip > 0:
            z = np.clip(z, -float(clip), float(clip))
        out[ok, i] = z
    return out[0] if was_1d else out


def cs_demean(mat: np.ndarray) -> np.ndarray:
    """Subtract cross-sectional mean independently on each bar."""
    arr, was_1d = _as_2d(mat)
    out = np.full_like(arr, np.nan, dtype='float64')
    for i in range(arr.shape[1]):
        col = arr[:, i]
        ok = np.isfinite(col)
        if int(ok.sum()) < 2:
            continue
        v = col[ok]
        out[ok, i] = v - float(np.mean(v))
    return out[0] if was_1d else out


# ---------------------------------------------------------------------
# Unified causal preprocessing entry point
# ---------------------------------------------------------------------

def preprocess_factor(
    mat: np.ndarray,
    *,
    mode: Literal['cs', 'ts'] = 'cs',
    method: str = 'auto',
    ts_window: int = 60,
) -> np.ndarray:
    """Normalize a raw ``(n_symbols, n_bars)`` factor matrix causally.

    ``method='auto'`` chooses ``'rank'`` for cross-sectional mode (mapped to
    ``[-1, 1]``) and ``'forecast'`` for time-series mode (PySystemTrade-style
    rolling avg-abs scaling capped at ``[-2, 2]``).
    """
    arr, was_1d = _as_2d(mat)
    if mode not in ('cs', 'ts'):
        raise ValueError(f"mode must be 'cs' or 'ts', got {mode!r}")
    if mode == 'ts' and method in ('rank', 'zscore'):
        raise ValueError(
            f"Cross-sectional preprocess {method!r} cannot be used in time-series ('ts') mode; "
            "use 'auto', 'forecast', 'ts_zscore', 'ts_rank', 'sign', or 'raw'"
        )
    eff = ('rank' if mode == 'cs' else 'forecast') if method == 'auto' else method

    if eff == 'raw':
        out = arr.copy()
    elif eff == 'rank':
        out = cs_rank(arr, center=True)
    elif eff == 'zscore':
        out = cs_zscore(arr, winsorize_k=3.0, clip=3.0)
    elif eff == 'forecast':
        out = ts_forecast_scale(arr, window=max(60, ts_window * 4), min_periods=min(30, max(10, ts_window // 2)), cap=2.0)
    elif eff == 'ts_zscore':
        out = ts_zscore(arr, window=ts_window, clip=3.0)
    elif eff == 'ts_rank':
        pct = ts_rank_pct(arr, window=max(20, ts_window))
        out = np.where(np.isfinite(pct), 2.0 * pct - 1.0, np.nan)
    elif eff == 'sign':
        out = np.where(np.isfinite(arr), np.sign(arr), np.nan)
    else:
        raise ValueError(f'Unsupported preprocess method {method!r}')

    return out[0] if was_1d else out
