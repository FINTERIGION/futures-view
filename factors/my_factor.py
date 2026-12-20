"""Starter template for custom factors.

Copy this file under ``factors/`` (custom files are gitignored automatically),
rename the class, and press Reload in the Factor tab or pass its snake_case
name to ``python main.py factor --factors <name>``.
"""

from __future__ import annotations

from core.factor_ops import ts_returns

from .base import Factor, Int


class MyFactor(Factor):
    """Simple roll-adjusted return factor template."""

    label = 'My Factor'
    category = 'custom'
    mode = 'both'
    direction = 1
    params = {'lookback': 20}
    space = {'lookback': Int(5, 180)}

    def compute(self, ctx):
        close = ctx.panel_adjusted('close')
        return ts_returns(close, int(self.p['lookback']), log=True)
