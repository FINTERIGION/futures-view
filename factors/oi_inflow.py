"""Open-interest inflow factor (CS + TS).

Computes ``log(OI / SMA(OI, window))`` on the OI-weighted continuous series.
When ``signed=True`` (default), multiplies OI expansion by the sign of the
trailing price return over ``ret_window`` bars so rising OI in an uptrend
scores bullish and rising OI in a downtrend scores bearish (capital-flow
confirmation). Set ``signed=False`` for pure unsigned participation expansion.
"""

from __future__ import annotations

import numpy as np

from core.factor_ops import ts_returns, ts_sma

from .base import Categorical, Factor, Int


class OiInflowFactor(Factor):
    label = 'OI Inflow'
    category = 'flow'
    mode = 'both'
    direction = 1
    params = {
        'window': 60,
        'ret_window': 20,
        'signed': True,
    }
    space = {
        'window': Int(10, 180),
        'ret_window': Int(5, 120),
        'signed': Categorical([True, False]),
    }

    def compute(self, ctx):
        window = int(self.p['window'])
        ret_win = int(self.p['ret_window'])
        signed = bool(self.p['signed'])

        oi = ctx.panel_weighted('oi')
        oi_pos = np.where(np.isfinite(oi) & (oi > 0.0), oi, np.nan)
        oi_ma = ts_sma(oi_pos, window, min_periods=max(5, window // 3))
        ok = np.isfinite(oi_pos) & np.isfinite(oi_ma) & (oi_ma > 0.0)
        with np.errstate(divide='ignore', invalid='ignore'):
            inflow = np.where(ok, np.log(np.where(ok, oi_pos / oi_ma, 1.0)), np.nan)

        if signed:
            close = ctx.panel_adjusted('close')
            ret = ts_returns(close, ret_win, log=True)
            inflow = np.where(np.isfinite(inflow) & np.isfinite(ret), inflow * np.sign(ret), np.nan)
        return inflow
