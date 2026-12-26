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
    'ts_delay',
    'ts_delta',
    'ts_sma',
    'ts_ema',
    'ts_std',
    'ts_min',
    'ts_max',
    'ts_argmax',
    'ts_argmin',
    'ts_corr',
    'ts_cov',
    'ts_slope',
    'ts_decay_linear',
    'ts_ewma_vol',
    'ts_zscore',
    'ts_rank_pct',
    'ts_skew',
    'ts_ir',
    'ts_resid',
    'ts_forecast_scale',
    'op_safe_div',
    'op_signed_log',
    'op_signed_power',
    'op_tanh',
    'op_abs',
    'op_neg',
    'op_sign',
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


def _rolling_sum(vals: np.ndarray, window: int) -> np.ndarray:
    """Strictly causal O(N) sliding window sum along axis=1 (prefix sums for ``t < window``)."""
    cs = np.cumsum(vals, axis=1)
    out = cs.copy()
    if vals.shape[1] > window:
        out[:, window:] -= cs[:, :-window]
    return out


def _causal_row_anchor(arr: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Per-row strictly causal anchor (first finite value in each row, or 0.0).

    Subtracting this anchor before squaring eliminates catastrophic cancellation
    on large-level series (e.g. prices ~1e5) while remaining bit-identical under
    future perturbations ``> cut``.
    """
    n_syms, n_bars = arr.shape
    if n_bars == 0:
        return np.zeros((n_syms, 1), dtype='float64')
    has_any = valid.any(axis=1)
    first_idx = np.argmax(valid, axis=1)
    anchor = np.where(has_any, arr[np.arange(n_syms), first_idx], 0.0)
    return anchor[:, None]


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


def ts_delay(mat: np.ndarray, periods: int = 1) -> np.ndarray:
    """Strictly causal lag shift by ``periods`` bars along axis=1."""
    if periods <= 0:
        raise ValueError(f'periods must be positive, got {periods}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    if n_bars > periods:
        out[:, periods:] = arr[:, :-periods]
    return out[0] if was_1d else out


def ts_delta(mat: np.ndarray, periods: int = 1) -> np.ndarray:
    """Strictly causal ``periods``-bar difference ``x[t] - x[t - periods]``.

    Dark/missing bars stay ``NaN`` in the output while the lagged reference at
    ``t - periods`` causally carries forward the most recent finite value
    ``<= t - periods``, matching :func:`ts_returns` on union calendars.
    """
    if periods <= 0:
        raise ValueError(f'periods must be positive, got {periods}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    if n_bars <= periods:
        return out[0] if was_1d else out

    finite = np.isfinite(arr)
    idx = np.where(finite, np.arange(n_bars, dtype='int64')[None, :], -1)
    np.maximum.accumulate(idx, axis=1, out=idx)
    safe_idx = np.maximum(idx, 0)
    ffilled = np.where(idx >= 0, arr[np.arange(n_syms)[:, None], safe_idx], np.nan)

    prev = ffilled[:, :-periods]
    curr = arr[:, periods:]
    ok = np.isfinite(prev) & np.isfinite(curr)
    out[:, periods:] = np.where(ok, curr - prev, np.nan)
    return out[0] if was_1d else out


def ts_min(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Causal rolling minimum along axis=1, ignoring internal NaNs."""
    if window <= 0:
        raise ValueError(f'window must be positive, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(1, window if min_periods is None else min(int(min_periods), window))
    if n_bars < req:
        return out[0] if was_1d else out
    if window == 1:
        out = arr.copy()
        return out[0] if was_1d else out

    prefix_end = min(n_bars, window - 1)
    for i in range(req - 1, prefix_end):
        sl = arr[:, :i + 1]
        finite = np.isfinite(sl)
        cnt = finite.sum(axis=1)
        ok = np.isfinite(arr[:, i]) & (cnt >= req)
        if np.any(ok):
            vals = np.where(finite[ok], sl[ok], np.inf)
            out[ok, i] = np.min(vals, axis=1)

    if n_bars >= window:
        w = sliding_window_view(arr, window, axis=1)
        finite = np.isfinite(w)
        cnt = finite.sum(axis=2)
        ok = np.isfinite(arr[:, window - 1:]) & (cnt >= req)
        if np.any(ok):
            vals = np.where(finite, w, np.inf)
            mn = np.min(vals, axis=2)
            out[:, window - 1:] = np.where(ok, mn, np.nan)
    return out[0] if was_1d else out


def ts_max(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Causal rolling maximum along axis=1, ignoring internal NaNs."""
    if window <= 0:
        raise ValueError(f'window must be positive, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(1, window if min_periods is None else min(int(min_periods), window))
    if n_bars < req:
        return out[0] if was_1d else out
    if window == 1:
        out = arr.copy()
        return out[0] if was_1d else out

    prefix_end = min(n_bars, window - 1)
    for i in range(req - 1, prefix_end):
        sl = arr[:, :i + 1]
        finite = np.isfinite(sl)
        cnt = finite.sum(axis=1)
        ok = np.isfinite(arr[:, i]) & (cnt >= req)
        if np.any(ok):
            vals = np.where(finite[ok], sl[ok], -np.inf)
            out[ok, i] = np.max(vals, axis=1)

    if n_bars >= window:
        w = sliding_window_view(arr, window, axis=1)
        finite = np.isfinite(w)
        cnt = finite.sum(axis=2)
        ok = np.isfinite(arr[:, window - 1:]) & (cnt >= req)
        if np.any(ok):
            vals = np.where(finite, w, -np.inf)
            mx = np.max(vals, axis=2)
            out[:, window - 1:] = np.where(ok, mx, np.nan)
    return out[0] if was_1d else out


def ts_argmax(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Causal rolling argmax position normalized to ``[0, 1]`` (1 = most recent bar)."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(2, window if min_periods is None else min(int(min_periods), window))
    if n_bars < req:
        return out[0] if was_1d else out

    prefix_end = min(n_bars, window - 1)
    for i in range(req - 1, prefix_end):
        sl = arr[:, :i + 1]
        finite = np.isfinite(sl)
        cnt = finite.sum(axis=1)
        ok = np.isfinite(arr[:, i]) & (cnt >= req)
        if np.any(ok):
            # Reverse tie-break so latest occurrence of a tied maximum wins
            rev = np.where(finite[ok], sl[ok], -np.inf)[:, ::-1]
            pos = i - np.argmax(rev, axis=1)
            out[ok, i] = pos.astype('float64') / float(max(1, i))

    if n_bars >= window:
        w = sliding_window_view(arr, window, axis=1)
        finite = np.isfinite(w)
        cnt = finite.sum(axis=2)
        ok = np.isfinite(arr[:, window - 1:]) & (cnt >= req)
        if np.any(ok):
            rev = np.where(finite, w, -np.inf)[:, :, ::-1]
            pos = (window - 1) - np.argmax(rev, axis=2)
            out[:, window - 1:] = np.where(ok, pos.astype('float64') / float(window - 1), np.nan)
    return out[0] if was_1d else out


def ts_argmin(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Causal rolling argmin position normalized to ``[0, 1]`` (1 = most recent bar)."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    out = np.full((n_syms, n_bars), np.nan, dtype='float64')
    req = max(2, window if min_periods is None else min(int(min_periods), window))
    if n_bars < req:
        return out[0] if was_1d else out

    prefix_end = min(n_bars, window - 1)
    for i in range(req - 1, prefix_end):
        sl = arr[:, :i + 1]
        finite = np.isfinite(sl)
        cnt = finite.sum(axis=1)
        ok = np.isfinite(arr[:, i]) & (cnt >= req)
        if np.any(ok):
            rev = np.where(finite[ok], sl[ok], np.inf)[:, ::-1]
            pos = i - np.argmin(rev, axis=1)
            out[ok, i] = pos.astype('float64') / float(max(1, i))

    if n_bars >= window:
        w = sliding_window_view(arr, window, axis=1)
        finite = np.isfinite(w)
        cnt = finite.sum(axis=2)
        ok = np.isfinite(arr[:, window - 1:]) & (cnt >= req)
        if np.any(ok):
            rev = np.where(finite, w, np.inf)[:, :, ::-1]
            pos = (window - 1) - np.argmin(rev, axis=2)
            out[:, window - 1:] = np.where(ok, pos.astype('float64') / float(window - 1), np.nan)
    return out[0] if was_1d else out


def ts_cov(
    a: np.ndarray,
    b: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Strictly causal O(N) rolling sample covariance between panels ``a`` and ``b``."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    a2, a_1d = _as_2d(a)
    b2, b_1d = _as_2d(b)
    if a2.shape != b2.shape:
        raise ValueError(f'Shape mismatch in ts_cov: {a2.shape} vs {b2.shape}')
    was_1d = a_1d and b_1d
    n_syms, n_bars = a2.shape
    req = max(2, min(window, max(3, window // 2) if min_periods is None else int(min_periods)))
    if n_bars < req:
        out = np.full((n_syms, n_bars), np.nan, dtype='float64')
        return out[0] if was_1d else out

    vg = np.isfinite(a2) & np.isfinite(b2)
    a0 = _causal_row_anchor(a2, vg)
    b0 = _causal_row_anchor(b2, vg)
    ax = np.where(vg, a2 - a0, 0.0)
    bx = np.where(vg, b2 - b0, 0.0)

    cnt = _rolling_sum(vg.astype('int64'), window)
    n = np.maximum(cnt.astype('float64'), 1.0)
    sa = _rolling_sum(ax, window)
    sb = _rolling_sum(bx, window)
    sab = _rolling_sum(ax * bx, window)

    ok = vg & (cnt >= req)
    with np.errstate(divide='ignore', invalid='ignore'):
        cov = (sab - (sa * sb) / n) / np.maximum(cnt.astype('float64') - 1.0, 1.0)
    out = np.where(ok & np.isfinite(cov), cov, np.nan)
    return out[0] if was_1d else out


def ts_corr(
    a: np.ndarray,
    b: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Strictly causal O(N) rolling Pearson correlation between panels ``a`` and ``b``."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    a2, a_1d = _as_2d(a)
    b2, b_1d = _as_2d(b)
    if a2.shape != b2.shape:
        raise ValueError(f'Shape mismatch in ts_corr: {a2.shape} vs {b2.shape}')
    was_1d = a_1d and b_1d
    n_syms, n_bars = a2.shape
    req = max(3, min(window, max(4, window // 2) if min_periods is None else int(min_periods)))
    if n_bars < req:
        out = np.full((n_syms, n_bars), np.nan, dtype='float64')
        return out[0] if was_1d else out

    vg = np.isfinite(a2) & np.isfinite(b2)
    a0 = _causal_row_anchor(a2, vg)
    b0 = _causal_row_anchor(b2, vg)
    ax = np.where(vg, a2 - a0, 0.0)
    bx = np.where(vg, b2 - b0, 0.0)

    cnt = _rolling_sum(vg.astype('int64'), window)
    n = np.maximum(cnt.astype('float64'), 1.0)
    sa = _rolling_sum(ax, window)
    sb = _rolling_sum(bx, window)
    saa = _rolling_sum(ax * ax, window)
    sbb = _rolling_sum(bx * bx, window)
    sab = _rolling_sum(ax * bx, window)

    va = np.maximum(saa - (sa * sa) / n, 0.0)
    vb = np.maximum(sbb - (sb * sb) / n, 0.0)
    num = sab - (sa * sb) / n
    denom = np.sqrt(va * vb)
    good = vg & (cnt >= req) & (denom > 1e-18)
    with np.errstate(divide='ignore', invalid='ignore'):
        c = np.where(good, num / np.where(good, denom, 1.0), np.nan)
    out = np.where(good & np.isfinite(c), np.clip(c, -1.0, 1.0), np.nan)
    return out[0] if was_1d else out


def ts_slope(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Strictly causal O(N) rolling OLS linear trend slope (per-bar change) along axis=1."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    req = max(2, min(window, max(3, window // 2) if min_periods is None else int(min_periods)))
    if n_bars < req:
        out = np.full((n_syms, n_bars), np.nan, dtype='float64')
        return out[0] if was_1d else out

    vg = np.isfinite(arr)
    y0 = _causal_row_anchor(arr, vg)
    yx = np.where(vg, arr - y0, 0.0)
    k = np.arange(n_bars, dtype='float64')[None, :]
    kx = np.where(vg, k, 0.0)

    cnt = _rolling_sum(vg.astype('int64'), window)
    n = np.maximum(cnt.astype('float64'), 1.0)
    sx = _rolling_sum(kx, window)
    sxx = _rolling_sum(kx * kx, window)
    sy = _rolling_sum(yx, window)
    sxy = _rolling_sum(kx * yx, window)

    vxx = sxx - (sx * sx) / n
    vxy = sxy - (sx * sy) / n
    good = vg & (cnt >= req) & (vxx > 1e-18)
    with np.errstate(divide='ignore', invalid='ignore'):
        sl = np.where(good, vxy / np.where(good, vxx, 1.0), np.nan)
    out = np.where(good & np.isfinite(sl), sl, np.nan)
    return out[0] if was_1d else out


def ts_decay_linear(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Strictly causal O(N) linearly decaying weighted moving average (weights ``1..window``)."""
    if window <= 0:
        raise ValueError(f'window must be positive, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    req = max(1, window if min_periods is None else min(int(min_periods), window))
    if n_bars < req:
        out = np.full((n_syms, n_bars), np.nan, dtype='float64')
        return out[0] if was_1d else out
    if window == 1:
        out = arr.copy()
        return out[0] if was_1d else out

    vg = np.isfinite(arr)
    yx = np.where(vg, arr, 0.0)
    k = np.arange(n_bars, dtype='float64')[None, :]
    kx = np.where(vg, k, 0.0)

    cnt = _rolling_sum(vg.astype('int64'), window)
    sk = _rolling_sum(kx, window)
    sy = _rolling_sum(yx, window)
    sky = _rolling_sum(kx * yx, window)

    # Local linear weight at bar j inside window ending at bar t is (j - offset),
    # where offset = max(t - window, -1) -> weights 1..window (or 1..t+1 during warmup).
    offset = np.maximum(k - float(window), -1.0)
    wsum = sk - offset * cnt.astype('float64')
    num = sky - offset * sy
    good = vg & (cnt >= req) & (wsum > 0.0)
    with np.errstate(divide='ignore', invalid='ignore'):
        out = np.where(good, num / np.where(good, wsum, 1.0), np.nan)
    return out[0] if was_1d else out


# ---------------------------------------------------------------------
# Element-wise safe mathematical operators (for formulaic expressions)
# ---------------------------------------------------------------------

def op_safe_div(
    a: np.ndarray,
    b: np.ndarray,
    *,
    eps: float = 1e-12,
    clip: float = 1e6,
) -> np.ndarray:
    """Element-wise division guarding against zero/tiny denominators and overflow."""
    a_arr = np.asarray(a, dtype='float64')
    b_arr = np.asarray(b, dtype='float64')
    ok = np.isfinite(a_arr) & np.isfinite(b_arr) & (np.abs(b_arr) > eps)
    with np.errstate(divide='ignore', invalid='ignore', over='ignore'):
        raw = np.where(ok, a_arr / np.where(ok, b_arr, 1.0), np.nan)
    good = np.isfinite(raw)
    if clip > 0:
        return np.where(good, np.clip(raw, -clip, clip), np.nan)
    return np.where(good, raw, np.nan)


def op_signed_log(a: np.ndarray) -> np.ndarray:
    """Element-wise ``sign(x) * log1p(|x|)`` (safe for zero and negative values)."""
    arr = np.asarray(a, dtype='float64')
    ok = np.isfinite(arr)
    with np.errstate(invalid='ignore', over='ignore'):
        val = np.sign(arr) * np.log1p(np.abs(np.where(ok, arr, 0.0)))
    return np.where(ok & np.isfinite(val), val, np.nan)


def op_signed_power(a: np.ndarray, p: float) -> np.ndarray:
    """Element-wise ``sign(x) * |x|^p`` with overflow protection."""
    arr = np.asarray(a, dtype='float64')
    exp = float(p)
    if not math.isfinite(exp):
        raise ValueError(f'Exponent must be finite, got {p!r}')
    ok = np.isfinite(arr)
    mag = np.where(ok, np.abs(arr), 0.0)
    if exp < 0.0:
        ok = ok & (mag > 1e-12)
        mag = np.where(ok, mag, 1.0)
    else:
        mag = np.minimum(mag, 1e6)
    with np.errstate(divide='ignore', invalid='ignore', over='ignore'):
        val = np.sign(arr) * np.power(mag, exp)
    good = ok & np.isfinite(val)
    return np.where(good, np.clip(val, -1e6, 1e6), np.nan)


def op_abs(a: np.ndarray) -> np.ndarray:
    arr = np.asarray(a, dtype='float64')
    return np.where(np.isfinite(arr), np.abs(arr), np.nan)


def op_tanh(a: np.ndarray) -> np.ndarray:
    """Element-wise hyperbolic tangent squash in ``[-1, 1]`` for jump suppression."""
    arr = np.asarray(a, dtype='float64')
    ok = np.isfinite(arr)
    return np.where(ok, np.tanh(np.where(ok, arr, 0.0)), np.nan)


def op_neg(a: np.ndarray) -> np.ndarray:
    arr = np.asarray(a, dtype='float64')
    return np.where(np.isfinite(arr), -arr, np.nan)


def op_sign(a: np.ndarray) -> np.ndarray:
    arr = np.asarray(a, dtype='float64')
    return np.where(np.isfinite(arr), np.sign(arr), np.nan)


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
    """Strictly causal O(N) rolling standard deviation along axis=1."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    arr, was_1d = _as_2d(mat)
    n_syms, n_bars = arr.shape
    req = max(ddof + 1, window if min_periods is None else min(int(min_periods), window))
    if n_bars < req:
        out = np.full((n_syms, n_bars), np.nan, dtype='float64')
        return out[0] if was_1d else out

    vg = np.isfinite(arr)
    a0 = _causal_row_anchor(arr, vg)
    ax = np.where(vg, arr - a0, 0.0)
    cnt = _rolling_sum(vg.astype('int64'), window)
    n = np.maximum(cnt.astype('float64'), 1.0)
    sa = _rolling_sum(ax, window)
    saa = _rolling_sum(ax * ax, window)
    var = np.maximum(saa - (sa * sa) / n, 0.0) / np.maximum(cnt.astype('float64') - float(ddof), 1.0)
    ok = vg & (cnt >= req)
    out = np.where(ok & np.isfinite(var), np.sqrt(var), np.nan)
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


def ts_ir(
    mat: np.ndarray,
    window: int = 60,
    *,
    min_periods: int | None = None,
    clip: float | None = 6.0,
) -> np.ndarray:
    """Causal rolling Information Ratio ``mean / std`` along axis=1."""
    if window <= 1:
        raise ValueError(f'window must be > 1, got {window}')
    req = max(3, window // 3) if min_periods is None else max(2, int(min_periods))
    mean = ts_sma(mat, window, min_periods=req)
    std = ts_std(mat, window, min_periods=req, ddof=1)
    m2, was_1d = _as_2d(mean)
    s2, _ = _as_2d(std)
    ok = np.isfinite(m2) & np.isfinite(s2) & (s2 > 1e-12)
    with np.errstate(divide='ignore', invalid='ignore'):
        out = np.where(ok, m2 / np.where(ok, s2, 1.0), np.nan)
    if clip is not None and clip > 0:
        out = np.where(np.isfinite(out), np.clip(out, -float(clip), float(clip)), np.nan)
    return out[0] if was_1d else out


def ts_resid(
    y: np.ndarray,
    x: np.ndarray,
    window: int = 60,
    *,
    min_periods: int | None = None,
) -> np.ndarray:
    """Strictly causal single-pass O(N) factor-orthogonalized residual ``y[t] - beta[t] * x[t]``.

    Estimates ``beta[t] = cov_W(y, x) / var_W(x)`` strictly over trailing window
    ``[t - window + 1 .. t]`` and strips linear exposure to ``x[t]`` while
    preserving ``y``'s abnormal drift intercept ``alpha[t]``. Scale-invariant to
    rescaling ``x``; falls back to ``y[t]`` when ``var_W(x)`` vanishes.
    """
    if window <= 2:
        raise ValueError(f'window must be > 2, got {window}')
    y2, y_1d = _as_2d(y)
    x2, x_1d = _as_2d(x)
    if y2.shape != x2.shape:
        raise ValueError(f'Shape mismatch in ts_resid: {y2.shape} vs {x2.shape}')
    was_1d = y_1d and x_1d
    n_syms, n_bars = y2.shape
    req = max(5, min(window, max(5, window // 3) if min_periods is None else int(min_periods)))
    if n_bars < req:
        out = np.full((n_syms, n_bars), np.nan, dtype='float64')
        return out[0] if was_1d else out

    vg = np.isfinite(y2) & np.isfinite(x2)
    y0 = _causal_row_anchor(y2, vg)
    x0 = _causal_row_anchor(x2, vg)
    yx = np.where(vg, y2 - y0, 0.0)
    xx = np.where(vg, x2 - x0, 0.0)

    cnt = _rolling_sum(vg.astype('int64'), window)
    n = np.maximum(cnt.astype('float64'), 1.0)
    sy = _rolling_sum(yx, window)
    sx = _rolling_sum(xx, window)
    syx = _rolling_sum(yx * xx, window)
    sxx = _rolling_sum(xx * xx, window)

    cov_num = syx - (sy * sx) / n
    var_num = np.maximum(sxx - (sx * sx) / n, 0.0)
    ok = vg & (cnt >= req)
    has_var = ok & (var_num > 1e-18 * np.maximum(cnt.astype('float64') - 1.0, 1.0))
    with np.errstate(divide='ignore', invalid='ignore', over='ignore'):
        beta = np.where(has_var, cov_num / np.where(has_var, var_num, 1.0), 0.0)
        res = np.where(ok, y2 - beta * x2, np.nan)
    res = np.where(np.isfinite(res), res, np.nan)
    return res[0] if was_1d else res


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
    """Vectorized tie-averaged cross-sectional percentile rank along axis=0."""
    arr, was_1d = _as_2d(mat)
    if was_1d:
        return cs_rank_1d(arr[0], center=center)
    n_rows, n_cols = arr.shape
    out = np.full_like(arr, np.nan, dtype='float64')
    if n_rows == 0 or n_cols == 0:
        return out
    finite = np.isfinite(arr)
    cnt = finite.sum(axis=0)
    if n_rows == 1:
        fill_v = 0.0 if center else 0.5
        return np.where(finite, fill_v, np.nan)

    asc_in = np.where(finite, arr, np.inf)
    desc_in = np.where(finite, -arr, np.inf)
    ord_asc = np.argsort(asc_in, axis=0, kind='mergesort')
    ord_desc = np.argsort(desc_in, axis=0, kind='mergesort')

    r_asc = np.empty_like(ord_asc)
    r_desc = np.empty_like(ord_desc)
    row_arange = np.arange(n_rows, dtype='int64')[:, None]
    col_arange = np.arange(n_cols, dtype='int64')[None, :]
    r_asc[ord_asc, col_arange] = row_arange
    r_desc[ord_desc, col_arange] = row_arange

    cnt_f = cnt[None, :].astype('float64')
    mid = 0.5 * (r_asc.astype('float64') + (cnt_f - 1.0 - r_desc.astype('float64')))
    denom = np.maximum(cnt_f - 1.0, 1.0)
    ranks = mid / denom
    if center:
        ranks = 2.0 * ranks - 1.0
    single_val = 0.0 if center else 0.5
    out = np.where(finite & (cnt[None, :] >= 2), ranks, np.where(finite & (cnt[None, :] == 1), single_val, np.nan))
    return out


def cs_winsorize(
    mat: np.ndarray,
    *,
    method: Literal['mad', 'quantile'] = 'mad',
    k: float = 3.0,
) -> np.ndarray:
    """Vectorized cross-sectional outlier winsorization independently per bar."""
    if method not in ('mad', 'quantile'):
        raise ValueError(f'Unsupported winsorize method {method!r}')
    arr, was_1d = _as_2d(mat)
    out = np.where(np.isfinite(arr), arr, np.nan)
    if arr.shape[0] < 3 or arr.shape[1] == 0:
        return out[0] if was_1d else out

    cnt = np.isfinite(arr).sum(axis=0)
    cols = np.where(cnt >= 3)[0]
    if len(cols) == 0:
        return out[0] if was_1d else out

    sub = out[:, cols]
    if method == 'mad':
        med = np.nanmedian(sub, axis=0)
        mad = np.nanmedian(np.abs(sub - med[None, :]), axis=0)
        span = float(k) * 1.4826 * mad
        has_mad = mad > 1e-12
        lo = np.where(has_mad, med - span, -np.inf)[None, :]
        hi = np.where(has_mad, med + span, np.inf)[None, :]
        out[:, cols] = np.where(np.isfinite(sub), np.clip(sub, lo, hi), np.nan)
    else:
        lo_q = max(0.0, min(0.49, float(k)))
        qs = np.nanquantile(sub, [lo_q, 1.0 - lo_q], axis=0)
        out[:, cols] = np.where(np.isfinite(sub), np.clip(sub, qs[0][None, :], qs[1][None, :]), np.nan)
    return out[0] if was_1d else out


def cs_zscore(
    mat: np.ndarray,
    *,
    winsorize_k: float | None = 3.0,
    clip: float | None = 3.0,
) -> np.ndarray:
    """Vectorized cross-sectional z-score per bar (optionally MAD-winsorized and clipped)."""
    arr, was_1d = _as_2d(mat)
    work = cs_winsorize(arr, method='mad', k=winsorize_k) if (winsorize_k and winsorize_k > 0) else arr
    ok = np.isfinite(work)
    cnt = ok.sum(axis=0)
    n = np.maximum(cnt.astype('float64'), 1.0)
    mu = np.where(ok, work, 0.0).sum(axis=0) / n
    diff = np.where(ok, work - mu[None, :], 0.0)
    sd = np.sqrt((diff * diff).sum(axis=0) / n)
    good = ok & (cnt[None, :] >= 2) & (sd[None, :] > 1e-12)
    with np.errstate(divide='ignore', invalid='ignore'):
        z = np.where(good, diff / np.where(good, sd[None, :], 1.0), np.nan)
    if clip is not None and clip > 0:
        z = np.where(np.isfinite(z), np.clip(z, -float(clip), float(clip)), np.nan)
    return z[0] if was_1d else z


def cs_demean(mat: np.ndarray) -> np.ndarray:
    """Vectorized cross-sectional demeaning independently on each bar."""
    arr, was_1d = _as_2d(mat)
    ok = np.isfinite(arr)
    cnt = ok.sum(axis=0)
    n = np.maximum(cnt.astype('float64'), 1.0)
    mu = np.where(ok, arr, 0.0).sum(axis=0) / n
    out = np.where(ok & (cnt[None, :] >= 2), arr - mu[None, :], np.nan)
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
