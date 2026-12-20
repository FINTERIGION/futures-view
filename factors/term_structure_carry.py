"""Annualized near-vs-far term-structure carry factor (CS + TS).

Positive values indicate backwardation (near contract richer than deferred
contract, positive roll yield for longs); negative values indicate contango.
Uses strictly causal :meth:`FactorContext.carry` with optional causal EMA
smoothing to cut turnover around contract rolls.
"""

from __future__ import annotations

import numpy as np

from core.factor_ops import ts_ema

from .base import Factor, Int


class TermStructureCarryFactor(Factor):
    label = 'Term-Structure Carry'
    category = 'carry'
    mode = 'both'
    direction = 1
    params = {
        'min_months': 1,
        'max_months': 14,
        'smooth': 5,
    }
    space = {
        'min_months': Int(1, 6),
        'max_months': Int(4, 18),
        'smooth': Int(1, 60),
    }
    constraints = (
        lambda p: p['min_months'] < p['max_months'],
    )

    def compute(self, ctx):
        min_m = int(self.p['min_months'])
        max_m = int(self.p['max_months'])
        smooth = int(self.p['smooth'])

        mat = np.full((ctx.n_symbols, ctx.n_bars), np.nan, dtype='float64')
        for si, sym in enumerate(ctx.symbols):
            mat[si] = ctx.carry(sym, min_months=min_m, max_months=max_m)
        if smooth > 1:
            mat = ts_ema(mat, smooth)
        return mat
