"""Commodity return skewness factor (Fernandez-Perez et al. 2018, CS + TS).

Computes negative rolling daily log-return skewness ``-skew(r, window)``:
commodities with negatively skewed trailing returns tend to outperform
positively skewed lottery-like commodities on a risk-adjusted basis.
"""

from __future__ import annotations

from core.factor_ops import ts_returns, ts_skew

from .base import Factor, Int


class ReturnSkewnessFactor(Factor):
    label = 'Return Skewness'
    category = 'mean_reversion'
    mode = 'both'
    direction = 1
    params = {
        'window': 60,
    }
    space = {
        'window': Int(20, 240),
    }

    def compute(self, ctx):
        window = int(self.p['window'])
        close = ctx.panel_adjusted('close')
        dret = ts_returns(close, 1, log=True)
        return -ts_skew(dret, window)
