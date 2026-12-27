"""Dual moving-average crossover example strategy."""

from __future__ import annotations

import math

import numpy as np
import talib

from .base import Int, Strategy


class DoubleMaStrategy(Strategy):
    """Dual moving-average trend-following strategy (example).

    Computes fast and slow SMAs on the causal roll-adjusted close series
    (``ctx.adjusted_ohlc``) so contract rolls introduce zero price gap.
    Fast MA above slow MA -> long; fast MA below slow MA -> short.
    ``set_target`` flips directly from one side to the other in a single
    order (no separate close-then-reopen bar).
    """

    params = {'fast_period': 5, 'slow_period': 20, 'lots': 1}
    space = {'fast_period': Int(3, 30), 'slow_period': Int(20, 150)}
    constraints = (lambda p: p['fast_period'] < p['slow_period'],)

    def setup(self, ctx):
        n_bars = len(ctx.dates)
        for sym in ctx.symbols:
            adj = ctx.adjusted_ohlc(sym)
            idx = np.where(adj['valid'])[0]
            fast = np.full(n_bars, np.nan, dtype='float64')
            slow = np.full(n_bars, np.nan, dtype='float64')
            if len(idx):
                close = adj['close'][idx]
                fast[idx] = talib.SMA(close, self.p['fast_period'])
                slow[idx] = talib.SMA(close, self.p['slow_period'])
            ctx.add_indicator('fast', sym, fast, allow_gaps=True)
            ctx.add_indicator('slow', sym, slow, allow_gaps=True)

    def on_bar(self, ctx):
        for sym in ctx.symbols:
            if not ctx.can_trade(sym):
                continue
            fast = ctx.ind('fast', sym)
            slow = ctx.ind('slow', sym)
            if not (math.isfinite(fast) and math.isfinite(slow)):
                continue
            lots = self.p['lots']
            want_long = fast > slow
            ctx.set_target(sym, lots if want_long else -lots)
