"""EWMAC (Exponentially Weighted Moving Average Crossover) trend factor (TS + CS).

Classic Rob Carver / PySystemTrade CTA trading rule:
``(EMA(close, fast) - EMA(close, slow)) / (close * ewma_vol(dret, vol_window))``
computed on strictly causal roll-adjusted close prices.
"""

from __future__ import annotations

import numpy as np

from core.factor_ops import ts_ema, ts_ewma_vol, ts_returns

from .base import Factor, Int


class Ewmac(Factor):
    label = 'EWMAC'
    category = 'momentum'
    mode = 'both'
    direction = 1
    params = {
        'fast': 16,
        'slow': 64,
        'vol_window': 25,
    }
    space = {
        'fast': Int(2, 128),
        'slow': Int(8, 256),
        'vol_window': Int(10, 120),
    }
    constraints = (
        lambda p: p['fast'] < p['slow'],
    )

    def compute(self, ctx):
        fast = int(self.p['fast'])
        slow = int(self.p['slow'])
        vol_win = int(self.p['vol_window'])

        close = ctx.panel_adjusted('close')
        ema_fast = ts_ema(close, fast)
        ema_slow = ts_ema(close, slow)
        dret = ts_returns(close, 1, log=True)
        vol = ts_ewma_vol(dret, span=vol_win, annualize=False)

        px_vol = close * vol
        ok = (
            np.isfinite(ema_fast)
            & np.isfinite(ema_slow)
            & np.isfinite(px_vol)
            & (px_vol > 1e-12)
        )
        with np.errstate(divide='ignore', invalid='ignore'):
            out = np.where(ok, (ema_fast - ema_slow) / np.where(ok, px_vol, 1.0), np.nan)
        # Mask initial slow-EMA warmup so the early bars don't emit noisy zeroes.
        if slow > 1 and out.shape[1] > 0:
            for si in range(out.shape[0]):
                valid_idx = np.where(np.isfinite(close[si]))[0]
                if len(valid_idx) < slow:
                    out[si, :] = np.nan
                else:
                    cut = valid_idx[slow - 1]
                    out[si, :cut] = np.nan
        return out
