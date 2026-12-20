"""Volatility-adjusted momentum factor (CS + TS).

Measures trailing roll-adjusted log return scaled by realized daily volatility:
``log(close[t-skip] / close[t-skip-lookback]) / (vol[t] * sqrt(lookback))``.
Optional causal half-window fallback fills earlier bars before ``lookback``
completes, mirroring systematic CTA practice on newly listed futures.
"""

from __future__ import annotations

import math

import numpy as np

from core.factor_ops import ts_ewma_vol, ts_returns

from .base import Categorical, Factor, Int


class VolAdjMomentumFactor(Factor):
    label = 'Vol-Adj Momentum'
    category = 'momentum'
    mode = 'both'
    direction = 1
    params = {
        'lookback': 60,
        'skip': 5,
        'vol_window': 20,
        'use_fallback': False,
    }
    space = {
        'lookback': Int(10, 300),
        'skip': Int(0, 20),
        'vol_window': Int(10, 120),
        'use_fallback': Categorical([False, True]),
    }

    def compute(self, ctx):
        lookback = int(self.p['lookback'])
        skip = int(self.p['skip'])
        vol_win = int(self.p['vol_window'])
        use_fb = bool(self.p['use_fallback'])

        close = ctx.panel_adjusted('close')
        dret = ts_returns(close, 1, log=True)
        vol = ts_ewma_vol(dret, span=vol_win, annualize=False)

        ret_main = ts_returns(close, lookback, log=True)
        if skip > 0:
            shifted = np.full_like(ret_main, np.nan)
            if close.shape[1] > skip:
                shifted[:, skip:] = ret_main[:, :-skip]
            ret_main = shifted

        ok_vol = np.isfinite(vol) & (vol > 1e-12)
        with np.errstate(divide='ignore', invalid='ignore'):
            score = np.where(
                ok_vol & np.isfinite(ret_main),
                ret_main / (vol * math.sqrt(float(lookback))),
                np.nan,
            )
            if use_fb and lookback >= 40:
                fb = max(20, lookback // 2)
                ret_fb = ts_returns(close, fb, log=True)
                if skip > 0:
                    s_fb = np.full_like(ret_fb, np.nan)
                    if close.shape[1] > skip:
                        s_fb[:, skip:] = ret_fb[:, :-skip]
                    ret_fb = s_fb
                score_fb = np.where(
                    ok_vol & np.isfinite(ret_fb),
                    ret_fb / (vol * math.sqrt(float(fb))),
                    np.nan,
                )
                score = np.where(np.isfinite(score), score, score_fb)
        return score
