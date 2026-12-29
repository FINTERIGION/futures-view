"""Shared futures continuous-series and term-structure primitives.

Centralizes two derived series that systematic futures strategies routinely
need and previously had to re-implement by reaching into ``ProductPanel``:

1. :func:`adjusted_ohlc` -- multiplicatively roll-adjusted OHLCV of the active
   execution contract. Each bar's return is measured strictly within a single
   physical contract (today's close over that same contract's previous print),
   so contract rolls introduce zero price gap.
   - ``anchor='first'`` (default): forward-anchored to the first valid bar,
     strictly causal so appending new sessions never alters historical values.
   - ``anchor='last'``: backward-anchored to the last valid bar so the latest
     price equals the live execution contract's price (useful for charting).
2. :func:`term_structure_carry` -- strictly causal annualized log carry
   ``log(near / far) * (12 / dm)`` between the active execution contract and
   the highest-OI deferred contract expiring ``min_months..max_months`` later.
"""

from __future__ import annotations

import math
from typing import Dict, Optional, Tuple

import numpy as np

from datafeed.roll_calendar import parse_contract_expiry

__all__ = ['adjusted_ohlc', 'basis_daily_returns', 'parse_feed_expiry', 'term_structure_carry']


def parse_feed_expiry(code: str, asof) -> Optional[Tuple[int, int]]:
    """Resolve a feed contract name into ``(year, month)``.

    Handles both decade-disambiguated CZCE feed names (``SR601_202601``) and
    ordinary 3-digit / 4-digit exchange codes (``SA509``, ``RB2601``).
    """
    if not code:
        return None
    if '_' in code:
        tail = code.rsplit('_', 1)[-1]
        if len(tail) == 6 and tail.isdigit():
            year, month = int(tail[:4]), int(tail[4:])
            if 1 <= month <= 12:
                return year, month
    return parse_contract_expiry(code, asof)


def adjusted_ohlc(panel, *, anchor: str = 'first') -> Dict[str, np.ndarray]:
    """Multiplicatively roll-adjusted OHLC+settle of ``panel``'s execution leg.

    Parameters
    ----------
    panel : core.market.ProductPanel
        Per-product panel containing ``contracts`` and ``contract_by_bar``.
    anchor : {'first', 'last'}
        ``'first'`` (default) anchors the multiplicative scale to the first
        valid bar (strictly causal); ``'last'`` anchors to the final valid bar
        so the latest adjusted close equals the live contract's close.

    Returns
    -------
    dict[str, np.ndarray]
        Arrays aligned to ``panel.contract_by_bar``:
        ``open``, ``high``, ``low``, ``close``, ``settle`` (adjusted prices),
        ``real_close`` (unadjusted execution-contract close),
        ``scale`` (``adj_close / real_close``), and ``valid`` (bool mask).
    """
    if anchor not in ('first', 'last'):
        raise ValueError(f"anchor must be 'first' or 'last', got {anchor!r}")

    n = len(panel.contract_by_bar)
    rows = np.full((n, 5), np.nan, dtype='float64')
    logret = np.zeros(n, dtype='float64')

    prev_valid_bar = -1
    prev_code = ''
    for i in range(n):
        code = panel.contract_by_bar[i]
        series = panel.contracts.get(code) if code else None
        if series is None or not len(series.live_bars):
            continue
        pos = int(np.searchsorted(series.live_bars, i))
        if pos >= len(series.live_bars) or series.live_bars[pos] != i:
            continue
        row = series.ohlcv[pos]
        close_px = float(row[3])
        if not (math.isfinite(close_px) and close_px > 0):
            continue
        rows[i] = row[:5]
        # Only take the within-contract return from ``prev_valid_bar`` so a sparse
        # contract that printed weeks ago never double-counts returns already
        # accumulated by the prior active contract across the gap. When the
        # incoming contract had no print on ``prev_valid_bar``, decompose the
        # bar into overnight on ``prev_code`` (if available) + intraday on ``code``
        # so roll-day moves are not frozen at 0% without injecting roll basis.
        if prev_valid_bar >= 0:
            prev_row = series.row_at(prev_valid_bar)
            if prev_row is not None:
                prev_close = float(prev_row[3])
                if math.isfinite(prev_close) and prev_close > 0:
                    logret[i] = math.log(close_px / prev_close)
            else:
                overnight_lr = 0.0
                if prev_code:
                    prev_series = panel.contracts.get(prev_code)
                    if prev_series is not None:
                        old_prev_row = prev_series.row_at(prev_valid_bar)
                        old_cur_row = prev_series.row_at(i)
                        if old_prev_row is not None and old_cur_row is not None:
                            old_prev_c = float(old_prev_row[3])
                            old_cur_o = float(old_cur_row[0])
                            if (
                                math.isfinite(old_prev_c) and old_prev_c > 0
                                and math.isfinite(old_cur_o) and old_cur_o > 0
                            ):
                                overnight_lr = math.log(old_cur_o / old_prev_c)
                open_px = float(row[0])
                intraday_lr = (
                    math.log(close_px / open_px)
                    if (math.isfinite(open_px) and open_px > 0)
                    else 0.0
                )
                logret[i] = overnight_lr + intraday_lr
        prev_valid_bar = i
        prev_code = code

    valid = ~np.isnan(rows[:, 3])
    out: Dict[str, np.ndarray] = {
        'valid': valid,
        'real_close': rows[:, 3].copy(),
    }
    if not valid.any():
        for key in ('open', 'high', 'low', 'close', 'settle', 'scale'):
            out[key] = np.full(n, np.nan, dtype='float64')
        return out

    cum = np.cumsum(logret)
    valid_idx = np.where(valid)[0]
    ref_idx = int(valid_idx[0] if anchor == 'first' else valid_idx[-1])
    adj_close = rows[ref_idx, 3] * np.exp(cum - cum[ref_idx])
    with np.errstate(divide='ignore', invalid='ignore'):
        scale = np.where(valid, adj_close / rows[:, 3], np.nan)
    out['scale'] = scale
    for j, key in enumerate(('open', 'high', 'low', 'close', 'settle')):
        out[key] = rows[:, j] * scale
    return out


def term_structure_carry(
    panel,
    dates: np.ndarray,
    *,
    min_months: int = 1,
    max_months: int = 14,
) -> np.ndarray:
    """Strictly causal annualized log carry ``log(near / far) * (12 / dm)``.

    Uses only contracts printing on bar ``i``. ``near`` is the active calendar
    contract on bar ``i`` and ``far`` is the highest-OI deferred contract
    expiring ``min_months..max_months`` after ``near``. Returns ``NaN`` when
    fewer than two contracts print or delivery months cannot be parsed.
    """
    n_total = len(dates)
    out = np.full(n_total, np.nan, dtype='float64')
    contracts = [cs for cs in panel.contracts.values() if len(cs.live_bars)]
    if len(contracts) < 2 or n_total == 0:
        return out

    by_bar: list[list[tuple[int, float, float, str]]] = [[] for _ in range(n_total)]
    for cs in contracts:
        first_bar = int(cs.live_bars[0])
        if not (0 <= first_bar < n_total):
            continue
        exp = parse_feed_expiry(cs.code, dates[first_bar])
        if exp is None:
            continue
        exp_months = exp[0] * 12 + exp[1]
        for pos, bar in enumerate(cs.live_bars):
            bi = int(bar)
            if 0 <= bi < n_total:
                c_px = float(cs.ohlcv[pos, 3])
                oi = float(cs.ohlcv[pos, 5])
                if math.isfinite(c_px) and c_px > 0:
                    by_bar[bi].append((exp_months, c_px, oi, cs.code))

    for i in range(n_total):
        active = panel.contract_by_bar[i]
        items = by_bar[i]
        if not active or len(items) < 2:
            continue
        near = next((it for it in items if it[3] == active), None)
        if near is None:
            continue
        near_m, near_px = near[0], near[1]
        best_dm = 0
        best_px = 0.0
        best_oi = -1.0
        for exp_m, px, oi, code in items:
            if code == active or not (math.isfinite(oi) and oi > 0):
                continue
            dm = exp_m - near_m
            if min_months <= dm <= max_months and oi > best_oi:
                best_dm = dm
                best_px = px
                best_oi = oi
        if best_dm > 0 and best_px > 0:
            out[i] = math.log(near_px / best_px) * (12.0 / best_dm)
    return out


def basis_daily_returns(
    panel,
    dates: np.ndarray,
    *,
    min_months: int = 1,
    max_months: int = 14,
) -> np.ndarray:
    """Strictly causal within-contract daily near-minus-far log return series.

    Measures ``log(near[i] / near[prev]) - log(far[i] / far[prev])`` strictly
    within the same physical contract pair so contract rolls and deferred-leg
    OI switches never inject spurious jumps.
    """
    n_total = len(dates)
    out = np.full(n_total, np.nan, dtype='float64')
    contracts = [cs for cs in panel.contracts.values() if len(cs.live_bars)]
    if len(contracts) < 2 or n_total < 2:
        return out

    by_bar: list[list[tuple[int, float, float, str, int]]] = [[] for _ in range(n_total)]
    for cs in contracts:
        first_bar = int(cs.live_bars[0])
        if not (0 <= first_bar < n_total):
            continue
        exp = parse_feed_expiry(cs.code, dates[first_bar])
        if exp is None:
            continue
        exp_months = exp[0] * 12 + exp[1]
        for pos, bar in enumerate(cs.live_bars):
            bi = int(bar)
            if 0 <= bi < n_total:
                c_px = float(cs.ohlcv[pos, 3])
                oi = float(cs.ohlcv[pos, 5])
                if math.isfinite(c_px) and c_px > 0.0:
                    by_bar[bi].append((exp_months, c_px, oi, cs.code, pos))

    last_valid_bar = -1
    for i in range(n_total):
        active = panel.contract_by_bar[i]
        items = by_bar[i]
        if not active or len(items) < 2:
            continue
        near = next((it for it in items if it[3] == active), None)
        if near is None:
            continue
        near_m, near_px, _, near_code, near_pos = near
        best_px = 0.0
        best_oi = -1.0
        best_code = ''
        best_pos = -1
        for exp_m, px, oi, code, pos in items:
            if code == active or not (math.isfinite(oi) and oi > 0.0):
                continue
            dm = exp_m - near_m
            if min_months <= dm <= max_months and oi > best_oi:
                best_px = px
                best_oi = oi
                best_code = code
                best_pos = pos
        if not best_code or best_px <= 0.0:
            continue

        near_cs = panel.contracts[near_code]
        far_cs = panel.contracts[best_code]
        prev_near_px = math.nan
        prev_far_px = math.nan

        if (
            near_pos > 0
            and best_pos > 0
            and int(near_cs.live_bars[near_pos - 1]) == i - 1
            and int(far_cs.live_bars[best_pos - 1]) == i - 1
        ):
            prev_near_px = float(near_cs.ohlcv[near_pos - 1, 3])
            prev_far_px = float(far_cs.ohlcv[best_pos - 1, 3])
        elif (
            last_valid_bar >= 0
            and 1 < (i - last_valid_bar) <= 3
            and near_pos > 0
            and int(near_cs.live_bars[near_pos - 1]) == last_valid_bar
        ):
            # Brief product-dark pause (near itself had no prints in between);
            # never turn a multi-week deferred-leg gap into a single-day spike.
            rn = near_cs.row_at(last_valid_bar)
            rf = far_cs.row_at(last_valid_bar)
            if rn is not None and rf is not None:
                prev_near_px = float(rn[3])
                prev_far_px = float(rf[3])

        if (
            math.isfinite(prev_near_px)
            and prev_near_px > 0.0
            and math.isfinite(prev_far_px)
            and prev_far_px > 0.0
        ):
            out[i] = math.log(near_px / prev_near_px) - math.log(best_px / prev_far_px)
        last_valid_bar = i
    return out
