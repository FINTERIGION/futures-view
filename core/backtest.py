"""Run one backtest and score it: engine + metrics, nothing else.

This lives in ``core`` rather than next to the CLI that used to own it
because ``web.routers.backtest`` calls it per request as well as ``main.py``.
The web layer wants no argparse, results directory, or plotter, and should
not have to import a top-level script to reach a function with no CLI in it.
That import was also a packaging bug: ``pyproject.toml`` ships
``core``/``web`` as packages while the CLI stays a loose module
at the repo root, so an installed copy raised ``ModuleNotFoundError`` the
first time any of them was used.
"""

from __future__ import annotations

from typing import Callable, Optional

from core.engine import Engine
from core.market import MarketData
from core.metrics import compute_metrics
from strategies.base import BarContext, SetupContext

__all__ = ['run_single_backtest']


def run_single_backtest(
    market: MarketData,
    strategy_cls: type,
    params: dict,
    cash: float,
    slippage: float = 0.0,
    *,
    limit_lock_pct: float = 0.0,
    min_volume: float = 0.0,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict:
    """Run one backtest with no side effects (no plotting, no file writes).

    Returns ``{'result', 'metrics'}``.
    """
    strategy = strategy_cls(**params)
    engine = Engine(
        market,
        strategy,
        initial_cash=cash,
        slippage=slippage,
        limit_lock_pct=limit_lock_pct,
        min_volume=min_volume,
    )
    result = engine.run_backtest(SetupContext, BarContext, cancel_check=cancel_check)
    if result.get('cancelled'):
        return {'result': result, 'metrics': {}}
    metrics = compute_metrics(
        result['equity_records'], result['trade_logs'], cash,
        liquidation_count=result['liquidation_count'],
        rejected_count=len(result['rejections']),
        blown_up=result['blown_up'],
        limit_block_count=len(result['limit_blocks']),
        liquidity_skip_count=len(result['liquidity_skips']),
    )
    return {'result': result, 'metrics': metrics}
