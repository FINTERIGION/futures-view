"""Basis momentum factor (Boons & Prado 2019, CS + TS).

Captures the slope change of the futures curve as the roll-free trailing excess
log return of the active near contract over the highest-OI deferred contract
(``sum_{u=t-lookback+1..t} (r_near[u] - r_far[u])``), where each day's leg
return is measured strictly within the same physical contract pair so contract
rolls and deferred-leg OI switches never inject spurious jumps.
"""

from __future__ import annotations

import math

import numpy as np

from core.factor_ops import ts_ema
from core.series import parse_feed_expiry

from .base import Factor, Int


def _roll_free_basis_daily_returns(
    panel,
    dates: np.ndarray,
    *,
    min_months: int,
    max_months: int,
) -> np.ndarray:
    """Strictly causal within-contract daily near-minus-far log return series."""
    n_total = len(dates)
    out = np.full(n_total, np.nan, dtype='float64')
    contracts = [cs for cs in panel.contracts.values() if len(cs.live_bars)]
    if len(contracts) < 2 or n_total < 2:
        return out

    # Index contracts printing on each bar with their parsed expiry and close price.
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

        # Fast path: both contracts printed on bar i - 1 (exact 1-bar within-contract pair).
        if (
            near_pos > 0
            and best_pos > 0
            and int(near_cs.live_bars[near_pos - 1]) == i - 1
            and int(far_cs.live_bars[best_pos - 1]) == i - 1
        ):
            prev_near_px = float(near_cs.ohlcv[near_pos - 1, 3])
            prev_far_px = float(far_cs.ohlcv[best_pos - 1, 3])
        elif last_valid_bar >= 0:
            # Dark-bar bridge: use the last valid pair bar if both physical contracts printed there.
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
        elif last_valid_bar < 0:
            # Seed the reference bar on the first session where a valid pair exists.
            last_valid_bar = i
    return out


class BasisMomentumFactor(Factor):
    label = 'Basis Momentum'
    category = 'carry'
    mode = 'both'
    direction = 1
    params = {
        'lookback': 20,
        'smooth': 5,
        'min_months': 1,
        'max_months': 14,
    }
    space = {
        'lookback': Int(5, 120),
        'smooth': Int(1, 30),
        'min_months': Int(1, 6),
        'max_months': Int(4, 18),
    }
    constraints = (
        lambda p: p['min_months'] < p['max_months'],
    )

    def compute(self, ctx):
        lookback = int(self.p['lookback'])
        smooth = int(self.p['smooth'])
        min_m = int(self.p['min_months'])
        max_m = int(self.p['max_months'])

        daily_bm = np.full((ctx.n_symbols, ctx.n_bars), np.nan, dtype='float64')
        for si, sym in enumerate(ctx.symbols):
            daily_bm[si] = _roll_free_basis_daily_returns(
                ctx.market.products[sym],
                ctx.dates,
                min_months=min_m,
                max_months=max_m,
            )

        # Causal rolling sum of daily near-minus-far log returns over ``lookback`` bars.
        finite = np.isfinite(daily_bm)
        vals = np.where(finite, daily_bm, 0.0)
        csum = np.cumsum(vals, axis=1)
        ccnt = np.cumsum(finite.astype('int64'), axis=1)
        win_sum = csum.copy()
        win_cnt = ccnt.copy()
        if ctx.n_bars > lookback:
            win_sum[:, lookback:] -= csum[:, :-lookback]
            win_cnt[:, lookback:] -= ccnt[:, :-lookback]
        min_req = max(2, lookback // 2)
        out = np.where(finite & (win_cnt >= min_req), win_sum, np.nan)
        # Mask initial warmup before a full lookback window has elapsed (matching prior bar indexing).
        if ctx.n_bars > 0:
            out[:, :min(ctx.n_bars, lookback)] = np.nan
        if smooth > 1:
            out = ts_ema(out, smooth)
        return out
