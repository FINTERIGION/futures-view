"""Cross-sectional momentum strategy tests on a synthetic multi-product market.

Five products with constant per-bar growth rates (SA strongest up, RB
strongest down, AG/CF/JM in between) give a momentum ranking that is exactly
constant from the first valid bar onward -- ``close[t]/close[t-lookback]``
for a geometric series depends only on the growth rate, not on ``t``. That
determinism is what lets these tests assert exact long/short/flat outcomes
without hand-tuning tolerances.
"""

import numpy as np
import pandas as pd
import pytest

from core.engine import Engine
from strategies.base import BarContext, SetupContext
from strategies.cross_sectional_momentum import CrossSectionalMomentumStrategy
from tests.conftest import build_market, build_panel

_GROWTH = {'SA': 0.02, 'AG': 0.01, 'CF': 0.0, 'JM': -0.01, 'RB': -0.02}
_PARAMS = {
    'lookback': 10, 'skip': 0, 'atr_period': 5, 'top_k': 1,
    'rebalance_days': 5, 'risk_budget': 0.5, 'max_gross_margin': 0.9,
    'min_universe': 4,
}


def _trend_panel(symbol, n_bars, rate, tradable=True, base=100.0):
    close = base * (1.0 + rate) ** np.arange(n_bars)
    high, low = close * 1.01, close * 0.99
    weighted = {
        'open': close, 'high': high, 'low': low, 'close': close, 'settle': close,
        'oi': np.full(n_bars, 100.0), 'volume': np.full(n_bars, 100.0),
        'session': np.full(n_bars, 1.0 if tradable else 0.0),
    }
    code = f'{symbol}509'
    contracts = {code: {
        i: (close[i], high[i], low[i], close[i], close[i], 100.0, 100.0) for i in range(n_bars)
    }}
    return build_panel(symbol, n_bars, weighted=weighted, contracts=contracts,
                        contract_by_bar=[code] * n_bars, first_bar=0)


def _build_universe(n_bars=40, untradable=()):
    products = {
        sym: _trend_panel(sym, n_bars, rate, tradable=sym not in untradable)
        for sym, rate in _GROWTH.items()
    }
    return build_market(products, n_bars)


def _run(market, strategy_cls=CrossSectionalMomentumStrategy, **overrides):
    params = {**_PARAMS, **overrides}
    strategy = strategy_cls(**params)
    eng = Engine(market, strategy, initial_cash=100_000.0)
    eng.run_backtest(SetupContext, BarContext)
    return eng, strategy


def test_ranks_and_takes_both_sides():
    eng, _ = _run(_build_universe())
    assert eng.broker.net_position('SA') > 0     # strongest uptrend -> long
    assert eng.broker.net_position('RB') < 0     # strongest downtrend -> short
    for sym in ('AG', 'CF', 'JM'):
        assert eng.broker.net_position(sym) == 0


class _TrackingStrategy(CrossSectionalMomentumStrategy):
    """Records every bar where a rebalance decision actually ran."""

    def __init__(self, **overrides):
        super().__init__(**overrides)
        self.decision_bars = []

    def on_bar(self, ctx):
        before = self._next_rebalance
        super().on_bar(ctx)
        if self._next_rebalance != before:
            self.decision_bars.append(ctx.i)


def test_holds_between_rebalances():
    eng, strat = _run(_build_universe(), strategy_cls=_TrackingStrategy)
    assert strat.decision_bars   # sanity: at least one rebalance actually ran

    date_to_bar = {pd.Timestamp(d).date(): i for i, d in enumerate(eng.market.dates)}
    fill_bars = {date_to_bar[entry['date']] for entry in eng.signal_log}
    allowed = {b + 1 for b in strat.decision_bars}
    assert fill_bars <= allowed   # every fill traces back to the bar right after a decision


def test_legs_share_margin_budget():
    eng, _ = _run(_build_universe())
    entry_date = min(t['open_date'] for t in eng.ledger.trades)
    record = next(r for r in eng.equity_records if r['date'] == entry_date)

    assert record['margin_used'] <= 100_000.0 * _PARAMS['max_gross_margin'] * 1.1
    assert eng.broker.liquidation_count == 0


def test_skips_untradable_symbol():
    eng, _ = _run(_build_universe(untradable={'CF'}))
    assert eng.broker.net_position('CF') == 0
    assert 'CF' not in {entry['symbol'] for entry in eng.signal_log}


def _roll_gap_panel(symbol, n_bars, rate, *, roll_at, roll_mult, dark_bar=None, weighted_close=None):
    """Two-contract panel whose physical contracts move at ``rate`` per bar
    across a ``roll_mult`` level jump at ``roll_at``, optionally with a dark
    bar and a deliberately conflicting weighted close series."""
    old = {}
    new = {}
    for i in range(n_bars):
        if dark_bar is not None and i == dark_bar:
            continue
        base_c = 100.0 * ((1.0 + rate) ** i)
        if i <= roll_at:
            old[i] = (base_c, base_c * 1.01, base_c * 0.99, base_c, base_c, 5000.0, 1000.0)
        if i >= roll_at - 1:
            c2 = base_c * roll_mult
            new[i] = (c2, c2 * 1.01, c2 * 0.99, c2, c2, 8000.0, 2000.0)

    cbb = []
    session = []
    for i in range(n_bars):
        if dark_bar is not None and i == dark_bar:
            cbb.append('')
            session.append(0.0)
        elif i < roll_at:
            cbb.append(f'{symbol}505')
            session.append(1.0)
        else:
            cbb.append(f'{symbol}509')
            session.append(1.0)

    w_c = (
        np.asarray(weighted_close, dtype='float64')
        if weighted_close is not None
        else np.full(n_bars, 100.0, dtype='float64')
    )
    weighted = {
        'open': w_c, 'high': w_c * 1.01, 'low': w_c * 0.99, 'close': w_c, 'settle': w_c,
        'oi': np.full(n_bars, 10000.0), 'volume': np.full(n_bars, 2000.0),
        'session': np.asarray(session, dtype='float64'),
    }
    return build_panel(
        symbol, n_bars,
        weighted=weighted,
        contracts={f'{symbol}505': old, f'{symbol}509': new},
        contract_by_bar=cbb,
        first_bar=0,
    )


def test_double_ma_and_rsi_use_roll_adjusted_close_and_handle_dark_bars():
    from strategies.double_ma import DoubleMaStrategy
    from strategies.rsi_mean_reversion import RsiMeanReversionStrategy

    n_bars = 30
    # Weighted close falls steeply, AND the contract rolls down -50% at bar 15,
    # while true within-contract returns are a steady +2%/bar with a dark day at bar 10.
    falling_weighted = 200.0 * (0.97 ** np.arange(n_bars))
    panel = _roll_gap_panel(
        'SA', n_bars, rate=0.02, roll_at=15, roll_mult=0.5,
        dark_bar=10, weighted_close=falling_weighted,
    )
    market = build_market({'SA': panel}, n_bars)

    eng_ma = Engine(market, DoubleMaStrategy(fast_period=3, slow_period=8, lots=1), initial_cash=100_000.0)
    eng_ma.run_backtest(SetupContext, BarContext)
    # True trend is monotonically rising -> must stay long despite -50% roll drop & falling weighted close.
    assert eng_ma.broker.net_position('SA') == 1
    assert np.isfinite(eng_ma.indicators[('fast', 'SA')][-1])
    assert np.isfinite(eng_ma.indicators[('slow', 'SA')][-1])

    eng_rsi = Engine(
        market,
        RsiMeanReversionStrategy(rsi_period=5, oversold=30, overbought=70, lots=1),
        initial_cash=100_000.0,
    )
    eng_rsi.run_backtest(SetupContext, BarContext)
    # Purely rising adjusted closes -> RSI == 100 (overbought) -> must be short, never tricked into long.
    assert eng_rsi.broker.net_position('SA') == -1
    assert eng_rsi.indicators[('rsi', 'SA')][-1] > 90.0


def test_cross_sectional_momentum_uses_roll_adjusted_returns_and_real_scaled_atr():
    n_bars = 35
    roll_at = 15
    # Invert weighted closes relative to true within-contract growth rates so a
    # strategy reading weighted data would pick the exact opposite sides.
    # Also apply a 2x roll multiplier on SA to verify ATR is scaled back to real
    # contract price units (`real_close / adj_close`).
    products = {}
    for sym, rate in _GROWTH.items():
        inverted_weighted = 100.0 * ((1.0 - rate) ** np.arange(n_bars))
        mult = 2.0 if sym == 'SA' else 1.0
        products[sym] = _roll_gap_panel(
            sym, n_bars, rate=rate, roll_at=roll_at, roll_mult=mult,
            weighted_close=inverted_weighted,
        )
    market = build_market(products, n_bars)

    eng, _ = _run(market)
    assert eng.broker.net_position('SA') > 0
    assert eng.broker.net_position('RB') < 0

    # On the final bar, SA's real contract price is 2x its forward-anchored adjusted close;
    # real-scaled ATR (~2% of real close) must reflect the 2x real scale, not the 1x adjusted scale.
    sa_panel = market.products['SA']
    adj = sa_panel.adjusted_ohlc(anchor='first')
    atr_last = eng.indicators[('atr', 'SA')][-1]
    real_last = adj['real_close'][-1]
    adj_last = adj['close'][-1]
    assert real_last == pytest.approx(2.0 * adj_last, rel=1e-9)
    # True range per bar is ~2% of price (high=1.01*c, low=0.99*c, prev_c=c/1.02 -> ~0.0296*c).
    assert atr_last / real_last == pytest.approx(0.0296, rel=0.15)
