"""Basis momentum factor (Boons & Prado 2019, CS + TS).

Captures the slope change of the futures curve as the roll-free trailing excess
log return of the active near contract over the highest-OI deferred contract
(``sum_{u=t-lookback+1..t} (r_near[u] - r_far[u])``), where each day's leg
return is measured strictly within the same physical contract pair so contract
rolls and deferred-leg OI switches never inject spurious jumps.
"""

from __future__ import annotations

import numpy as np

from core.factor_ops import ts_ema
from core.series import basis_daily_returns as _roll_free_basis_daily_returns

from .base import Factor, Int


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

        daily_bm = ctx.panel_basis_returns(min_months=min_m, max_months=max_m)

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
