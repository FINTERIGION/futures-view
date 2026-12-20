"""Short-vs-medium volatility compression factor (CS).

Measures ``-ATR(fast) / ATR(slow)`` on causal roll-adjusted OHLC: calmer,
compressing varieties score higher than spiked, over-extended volatility
regimes. Useful as a cross-sectional quality / low-vol tilt or multi-factor
stabilizer alongside momentum and carry.
"""

from __future__ import annotations

import numpy as np
import talib

from .base import Factor, Int


class VolCompressionFactor(Factor):
    label = 'Vol Compression'
    category = 'volatility'
    mode = 'cs'
    direction = 1
    params = {
        'fast': 10,
        'slow': 60,
    }
    space = {
        'fast': Int(5, 40),
        'slow': Int(20, 180),
    }
    constraints = (
        lambda p: p['fast'] < p['slow'],
    )

    def compute(self, ctx):
        fast = int(self.p['fast'])
        slow = int(self.p['slow'])
        out = np.full((ctx.n_symbols, ctx.n_bars), np.nan, dtype='float64')

        for si, sym in enumerate(ctx.symbols):
            adj = ctx.adjusted_ohlc(sym)
            valid = adj['valid']
            idx = np.where(valid)[0]
            if len(idx) <= slow:
                continue
            h = adj['high'][idx]
            l = adj['low'][idx]
            c = adj['close'][idx]
            atr_f = talib.ATR(h, l, c, timeperiod=fast)
            atr_s = talib.ATR(h, l, c, timeperiod=slow)
            ok = np.isfinite(atr_f) & np.isfinite(atr_s) & (atr_s > 1e-12)
            vals = np.where(ok, -(atr_f / np.where(ok, atr_s, 1.0)), np.nan)
            out[si, idx] = vals
        return out
