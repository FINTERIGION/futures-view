"""Custom strategy template. Copy or edit for private research."""

# Unused here on purpose: this is a template, and the commented
# `ctx.add_indicator` example in `setup` below needs them the moment
# anyone uncomments it. Hence the noqa; leave them alone.
import numpy as np  # noqa: F401
import talib  # noqa: F401

from .base import Strategy


class MyStrategy(Strategy):
    """Custom strategy template.

    Usage:
      1. Precompute indicators in ``setup`` on causal roll-adjusted OHLC
         (``ctx.adjusted_ohlc(sym)``) and register them with
         ``ctx.add_indicator(..., allow_gaps=True)`` (the engine skips
         ``on_bar`` until every registered indicator has a valid value).
         OI-weighted continuous data (``ctx.close(sym)`` / ``ctx.bar(sym)``)
         remains available when you want market-wide ``volume`` / ``oi`` or
         an index-based signal.
      2. When passing ATR or price distances derived from ``adjusted_ohlc``
         into ``ctx.set_stop(distance=...)`` or ``ctx.size_for_risk(...)``,
         convert them back to real contract price units via
         ``* adj['real_close'][idx] / close``.
      3. Implement trading logic in ``on_bar``.
      4. Or add a new file under strategies/ -- it is picked up automatically
         by ``strategies.discover_strategies()`` (used by ``main.py`` and the
         web panel), no registration needed.
      5. Declare a ``space`` alongside ``params`` for the ones worth tuning,
         with the range each is plausible over, e.g.
         ``space = {'period': Int(5, 60)}``. The web panel edits only those;
         the rest run at their defaults.

    Available on ``BarContext``:
      ctx.adjusted_bar(sym)         roll-adjusted Bar (prices adjusted, total volume/oi), or None
      ctx.bar(sym)                  OI-weighted Bar(open, high, low, close, settle, volume, oi)
      ctx.real_bar(sym)             physical execution-contract Bar, or None
      ctx.ind(name, sym)            registered indicator value at this bar
      ctx.position(sym)             net lots (signed)
      ctx.equity / cash / margin_used / available
      ctx.can_trade(sym)            listed + real print today + contract live
      ctx.contract(sym)             today's active contract code, e.g. 'SA509'
      ctx.set_target(sym, lots)     target net position; idempotent
      ctx.buy(sym, lots) / sell(sym, lots) / close(sym)
      ctx.set_stop(sym, price=...) or set_stop(sym, distance=...) / cancel_stop(sym)
      ctx.set_take_profit(sym, price=...) or (sym, distance=...) / cancel_take_profit(sym)
      ctx.stop_price(sym)           active stop price, or None
      ctx.extreme(sym)              favorable extreme since entry (highest high / lowest low), or None
      ctx.size_for_risk(sym, stop_distance, risk_pct)

    Multi-product sketch (one independent signal per product)::

        for sym in ctx.symbols:
            if not ctx.can_trade(sym):
                continue
            bar = ctx.adjusted_bar(sym)
            if bar is None:
                continue
            pos = ctx.position(sym)
            if pos == 0 and bar.close > ctx.ind('sma', sym):
                ctx.set_target(sym, self.p['lots'])
    """

    params = {
        # Add strategy parameters here, e.g.:
        # 'fast': 5,
        # 'slow': 20,
    }

    def setup(self, ctx):
        # Define indicators on causal roll-adjusted OHLC here, e.g.:
        # n_bars = len(ctx.dates)
        # for sym in ctx.symbols:
        #     adj = ctx.adjusted_ohlc(sym)
        #     idx = np.where(adj['valid'])[0]
        #     sma = np.full(n_bars, np.nan, dtype='float64')
        #     if len(idx):
        #         sma[idx] = talib.SMA(adj['close'][idx], self.p['period'])
        #     ctx.add_indicator('sma', sym, sma, allow_gaps=True)
        pass

    def on_bar(self, ctx):
        # -------------------------------------------------------
        # Write your trading logic here.
        # Example: simple roll-adjusted price momentum.
        # -------------------------------------------------------
        # for sym in ctx.symbols:
        #     if not ctx.can_trade(sym):
        #         continue
        #     bar = ctx.adjusted_bar(sym)
        #     if bar is None:
        #         continue
        #     pos = ctx.position(sym)
        #     if bar.close > bar.open and pos <= 0:
        #         ctx.set_target(sym, 1)
        #     elif bar.close < bar.open and pos >= 0:
        #         ctx.set_target(sym, -1)
        pass
