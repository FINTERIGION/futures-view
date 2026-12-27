"""RSI mean-reversion example strategy."""

from __future__ import annotations

import math

import numpy as np
import talib

from .base import Int, Strategy


class RsiMeanReversionStrategy(Strategy):
    """RSI mean-reversion strategy (example).

    Computes RSI on the causal roll-adjusted close series
    (``ctx.adjusted_ohlc``) so contract rolls never trigger false overbought
    or oversold spikes. RSI < oversold -> go long; RSI > overbought -> go
    short; close when RSI crosses back through the midline (50).
    """

    params = {'rsi_period': 14, 'oversold': 30, 'overbought': 70, 'lots': 1}
    space = {
        'rsi_period': Int(5, 40),
        'oversold': Int(10, 40),
        'overbought': Int(60, 90),
    }

    def setup(self, ctx):
        n_bars = len(ctx.dates)
        for sym in ctx.symbols:
            adj = ctx.adjusted_ohlc(sym)
            idx = np.where(adj['valid'])[0]
            rsi = np.full(n_bars, np.nan, dtype='float64')
            if len(idx):
                rsi[idx] = talib.RSI(adj['close'][idx], self.p['rsi_period'])
            ctx.add_indicator('rsi', sym, rsi, allow_gaps=True)

    def on_bar(self, ctx):
        for sym in ctx.symbols:
            if not ctx.can_trade(sym):
                continue
            rsi_val = ctx.ind('rsi', sym)
            if not math.isfinite(rsi_val):
                continue
            pos = ctx.position(sym)
            lots = self.p['lots']

            if pos == 0:
                if rsi_val < self.p['oversold']:
                    ctx.set_target(sym, lots)
                elif rsi_val > self.p['overbought']:
                    ctx.set_target(sym, -lots)
            elif pos > 0 and rsi_val > 50:
                ctx.close(sym)
            elif pos < 0 and rsi_val < 50:
                ctx.close(sym)
