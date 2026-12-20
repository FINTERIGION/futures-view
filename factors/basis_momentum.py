"""Basis momentum factor (Boons & Prado 2019, CS + TS).

Captures the slope change of the futures curve by comparing smoothed trailing
carry against its level ``lookback`` bars ago (equivalently the excess return
of near contracts over deferred contracts over the lookback window).
"""

from __future__ import annotations

import numpy as np

from core.factor_ops import ts_ema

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

        carry = np.full((ctx.n_symbols, ctx.n_bars), np.nan, dtype='float64')
        for si, sym in enumerate(ctx.symbols):
            carry[si] = ctx.carry(sym, min_months=min_m, max_months=max_m)
        if smooth > 1:
            carry = ts_ema(carry, smooth)

        out = np.full_like(carry, np.nan)
        if ctx.n_bars > lookback:
            out[:, lookback:] = carry[:, lookback:] - carry[:, :-lookback]
        return out
