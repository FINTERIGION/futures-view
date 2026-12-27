"""Strategy API: lifecycle base class plus the two context objects.

See docs/strategy.md. Signals typically use each product's causal
roll-adjusted continuous OHLC (``SetupContext.adjusted_ohlc`` /
``BarContext.adjusted_bar``) alongside market-wide volume/OI from the
OI-weighted series (which also remains available via ``ctx.close`` /
``ctx.bar``). Fills happen on that day's active physical contract, resolved
by the engine only at fill time -- strategy code never has to think about
which physical contract an order lands on.
"""

from __future__ import annotations

import logging
import math
from typing import Optional

import numpy as np

from datafeed.products import product_costs

from core.indicators import guard
from core.params import Categorical, Float, Int, Spec, Str
from core.types import Bar

__all__ = [
    'Strategy', 'SetupContext', 'BarContext', 'Int', 'Float', 'Categorical', 'Str', 'Spec',
]

logger = logging.getLogger(__name__)


class Strategy:
    """Subclass and implement ``setup``/``on_bar``. ``params`` is a class-level
    dict of defaults; instantiate with ``MyStrategy(**overrides)``.

    ``space`` declares which params are tunable, and the range each is
    plausible over: ``{param_name: Int(...) | Float(...) | Categorical(...)}``.
    The web panel's backtest form edits exactly these. A param left out of
    ``space`` (position sizing, a risk budget) runs at its default for every
    web request; only the CLI's ``--param`` can still override it.
    """

    params: dict = {}
    space: dict = {}

    def __init__(self, **overrides):
        self.p = {**type(self).params, **overrides}

    def setup(self, ctx: "SetupContext") -> None:
        """Called once before the day loop. Precompute full-series indicators here."""

    def on_bar(self, ctx: "BarContext") -> None:
        """Called once per trading day, after warmup. Orders placed here fill
        at the *next* OPEN."""

    def on_finish(self, engine) -> None:
        """Optional: called once after the day loop ends."""


def _first_valid_index(arr: np.ndarray) -> int:
    mask = ~np.isnan(arr)
    if not mask.any():
        return len(arr)
    return int(np.argmax(mask))


class SetupContext:
    """Full-series (numpy) view handed to ``Strategy.setup``."""

    def __init__(self, engine):
        self._engine = engine
        self.symbols = list(engine.symbols)
        self.dates = engine.market.dates
        self._sym_index = {sym: idx for idx, sym in enumerate(self.symbols)}
        self._factor_ctx = None

    @property
    def market(self):
        """The full ``MarketData`` this run is trading -- the whole panel,
        not a per-symbol slice. Needed to score the whole universe at once,
        the way ``CrossSectionalMomentumStrategy`` ranks it; most strategies
        want the per-symbol accessors below instead."""
        return self._engine.market

    def _weighted(self, sym: str, field: str) -> np.ndarray:
        return self._engine.market.products[sym].weighted[field]

    def open(self, sym: str) -> np.ndarray:
        return guard(self._weighted(sym, 'open'), name=f'{sym}.open')

    def high(self, sym: str) -> np.ndarray:
        return guard(self._weighted(sym, 'high'), name=f'{sym}.high')

    def low(self, sym: str) -> np.ndarray:
        return guard(self._weighted(sym, 'low'), name=f'{sym}.low')

    def close(self, sym: str) -> np.ndarray:
        return guard(self._weighted(sym, 'close'), name=f'{sym}.close')

    def settle(self, sym: str) -> np.ndarray:
        return guard(self._weighted(sym, 'settle'), name=f'{sym}.settle')

    def volume(self, sym: str) -> np.ndarray:
        return guard(self._weighted(sym, 'volume'), name=f'{sym}.volume')

    def oi(self, sym: str) -> np.ndarray:
        return guard(self._weighted(sym, 'oi'), name=f'{sym}.oi')

    def adjusted_ohlc(self, sym: str, *, anchor: str = 'first') -> dict[str, np.ndarray]:
        """Multiplicatively roll-adjusted OHLC+settle of ``sym``'s execution leg.

        ``anchor='first'`` (default) is strictly causal (appending future bars
        never alters historical prices). Returns ``open``, ``high``, ``low``,
        ``close``, ``settle``, ``real_close``, ``scale``, and ``valid``.
        """
        return self._engine.market.products[sym].adjusted_ohlc(anchor=anchor)

    def carry(
        self, sym: str, *, min_months: int = 1, max_months: int = 14,
    ) -> np.ndarray:
        """Strictly causal annualized near-vs-far log carry ``log(near/far)*(12/dm)``."""
        return self._engine.market.products[sym].carry(
            self.dates, min_months=min_months, max_months=max_months,
        )

    def factor_context(self):
        """Lazily cached :class:`factors.base.FactorContext` bound to this run's ``MarketData``."""
        if self._factor_ctx is None:
            from factors.base import FactorContext
            self._factor_ctx = FactorContext(self._engine.market)
        return self._factor_ctx

    def factor(self, key: str, **overrides) -> np.ndarray:
        """Compute registered factor ``key`` as ``float64[n_symbols, n_bars]``."""
        return self.factor_context().factor(key, **overrides)

    def factor_for(self, key: str, sym: str, **overrides) -> np.ndarray:
        """1D causal factor series for ``sym`` aligned to ``ctx.dates``."""
        mat = self.factor(key, **overrides)
        return mat[self._sym_index[sym]]

    def add_indicator(self, name: str, sym: str, array, *, allow_gaps: bool = False) -> None:
        """Register a precomputed full-series indicator.

        Warmup is per product: this pushes out the bar from which ``sym``
        becomes tradable, and leaves every other product alone. A product whose
        history starts late therefore sits out until its own indicators are
        valid, while the rest of the universe trades from their own first
        valid bar.

        ``allow_gaps`` skips ``guard``'s embedded-NaN check. That check exists
        because TA-Lib silently returns an all-NaN array when a NaN sits
        *inside* the input -- a failure mode specific to TA-Lib's C core, not
        a property indicators in general must have. A cross-sectional score is
        exactly the counterexample: it legitimately has a hole on any bar a
        product could not be scored, and a ranking strategy drops non-finite
        scores per bar (see ``CrossSectionalMomentumStrategy.on_bar``) rather
        than assuming a dense series. Series derived from open interest
        or volume, which go flat or absent around a roll, are the same shape.
        """
        if allow_gaps:
            arr = np.asarray(array, dtype='float64')
        else:
            arr = guard(np.asarray(array, dtype='float64'), name=f'indicator {name}/{sym}')
        self._engine.indicators[(name, sym)] = arr
        self._engine.require_warmup(sym, _first_valid_index(arr))


class BarContext:
    """Per-bar view handed to ``Strategy.on_bar``, after INTRABAR, before SETTLE."""

    def __init__(self, engine, i: int, date):
        self._engine = engine
        self.i = i
        self.date = date
        self.symbols = list(engine.symbols)

    # ------------------------------------------------------------------
    # Read-only state
    # ------------------------------------------------------------------

    def bar(self, sym: str) -> Bar:
        w = self._engine.market.products[sym].weighted
        i = self.i
        return Bar(
            open=float(w['open'][i]), high=float(w['high'][i]), low=float(w['low'][i]),
            close=float(w['close'][i]), settle=float(w['settle'][i]),
            volume=float(w['volume'][i]), oi=float(w['oi'][i]),
        )

    def adjusted_bar(self, sym: str, *, anchor: str = 'first') -> Optional[Bar]:
        """Today's roll-adjusted ``Bar`` (prices from ``adjusted_ohlc``, total
        ``volume`` and ``oi`` from the OI-weighted series), or None if no
        physical execution contract printed on this bar."""
        panel = self._engine.market.products[sym]
        adj = panel._adjusted_ohlc_cached(anchor=anchor)
        i = self.i
        if not bool(adj['valid'][i]):
            return None
        w = panel.weighted
        return Bar(
            open=float(adj['open'][i]),
            high=float(adj['high'][i]),
            low=float(adj['low'][i]),
            close=float(adj['close'][i]),
            settle=float(adj['settle'][i]),
            volume=float(w['volume'][i]),
            oi=float(w['oi'][i]),
        )

    def ind(self, name: str, sym: str) -> float:
        return float(self._engine.indicators[(name, sym)][self.i])

    def position(self, sym: str) -> int:
        """Lots currently held. Deliberately the *actual* exposure, so it
        excludes any order still deferred for want of a session -- use
        ``set_target``, which nets those out for you, rather than
        differencing this by hand."""
        return self._engine.broker.net_position(sym)

    def can_trade(self, sym: str) -> bool:
        """True when ``sym`` has a session today *and* its own warmup is done."""
        if self.i < self._engine.warmup_by_symbol.get(sym, 0):
            return False
        return self._engine.market.products[sym].can_trade(self.i)

    def queued_orders(self) -> dict:
        """``{symbol: lot delta}`` queued so far this bar, as a copy.

        Empty at the top of every ``on_bar``; the engine folds it into
        ``pending`` afterwards. Reading it is what lets one strategy wrap
        another and veto or shrink its orders without the two having to know
        about each other. Pair it with ``set_target``, which is idempotent per
        bar, to rewrite a decision the wrapped strategy just made.
        """
        return dict(self._engine.queued)

    def contract(self, sym: str) -> str:
        return self._engine.market.products[sym].active_contract(self.i)

    def held_contract(self, sym: str) -> Optional[str]:
        """Physical contract ``sym`` is currently positioned in, or None when flat."""
        return self._engine._current_contract(sym)

    def avg_entry(self, sym: str) -> Optional[float]:
        """Weighted-average entry price on ``sym``'s held contract, or None when flat."""
        code = self._engine._current_contract(sym)
        if not code:
            return None
        pos = self._engine.broker.positions.get((sym, code))
        return float(pos.avg_entry) if pos is not None and pos.size != 0 else None

    def last_mark(self, sym: str) -> Optional[float]:
        """Most recent carried mark price on ``sym``'s held contract, or None when flat."""
        code = self._engine._current_contract(sym)
        if not code:
            return None
        pos = self._engine.broker.positions.get((sym, code))
        return float(pos.last_mark) if pos is not None and pos.size != 0 else None

    def real_bar(self, sym: str, contract: Optional[str] = None) -> Optional[Bar]:
        """Today's physical OHLCV ``Bar`` on ``contract`` (default: held leg,
        else today's active calendar contract), or None if it did not print."""
        code = contract or self._engine._current_contract(sym) or self.contract(sym)
        if not code:
            return None
        row = self._engine._row_for(sym, code, self.i)
        if row is None:
            return None
        # ContractSeries.ohlcv order: open, high, low, close, settle, oi, volume
        return Bar(
            open=float(row[0]), high=float(row[1]), low=float(row[2]),
            close=float(row[3]), settle=float(row[4]),
            volume=float(row[6]), oi=float(row[5]),
        )

    def _valuation(self):
        lookup = self._engine.settle_lookup(self.i)
        sim_eq, margin_used, sim_avail = self._engine.broker.mark_to_market(lookup)
        pinned = self._engine._pinned_equity
        if pinned is not None:
            return pinned, margin_used, pinned - margin_used, sim_eq
        return sim_eq, margin_used, sim_avail, sim_eq

    @property
    def equity(self) -> float:
        return self._valuation()[0]

    @property
    def sim_equity(self) -> float:
        """Unpinned cumulative simulated broker equity (initial_cash + cumulative PnL)."""
        return self._valuation()[3]

    @property
    def compound(self) -> bool:
        """True when sizing equity compounds with P&L; False when pinned to initial_cash."""
        return self._engine.compound

    @property
    def cash(self) -> float:
        pinned = self._engine._pinned_equity
        if pinned is not None:
            sim_eq = self._valuation()[3]
            return pinned - (sim_eq - self._engine.broker.cash)
        return self._engine.broker.cash

    @property
    def margin_used(self) -> float:
        return self._valuation()[1]

    @property
    def available(self) -> float:
        return self._valuation()[2]

    # ------------------------------------------------------------------
    # Orders (target-position semantics)
    # ------------------------------------------------------------------

    def set_target(self, sym: str, lots: int) -> None:
        """Queue whatever delta is needed so the position becomes ``lots``
        after the next OPEN. Idempotent: a repeat call with the same target
        this bar is a no-op; a later call this bar overrides an earlier one.

        The delta is measured against the position *plus anything already in
        flight*, not against the broker alone. An order the market could not
        fill sits in ``Engine.deferred`` and replays on the next tradable
        open, ahead of whatever is queued here -- so a target computed off
        ``net_position`` on its own silently double-counts it. Setting a
        target of 0 while a deferred +2 waited queued nothing at all, and the
        deferred lots then filled anyway: the strategy's last instruction was
        "be flat" and the run ended long 2. Subtracting the in-flight amount
        is what makes this a target rather than a delta that happens to be
        right whenever nothing was held over.

        ``pending`` is not in the sum on purpose. It is empty by the time
        ``on_bar`` runs -- ``Engine._open_phase`` either fills it or moves it
        into ``deferred`` for every symbol before the signal phase starts --
        so reading it here would be adding a term that is always zero.
        """
        net_now = self._engine.broker.net_position(sym)
        in_flight = self._engine.deferred.get(sym, 0)
        self._engine.queued[sym] = int(lots) - net_now - in_flight

    def close(self, sym: str) -> None:
        self.set_target(sym, 0)

    def buy(self, sym: str, lots: int = 1) -> None:
        self._engine.queued[sym] = self._engine.queued.get(sym, 0) + int(lots)

    def sell(self, sym: str, lots: int = 1) -> None:
        self._engine.queued[sym] = self._engine.queued.get(sym, 0) - int(lots)

    # ------------------------------------------------------------------
    # Protective bracket: stop and take-profit
    # ------------------------------------------------------------------
    #
    # Both legs arm at the *next* OPEN, against the fill that just happened,
    # and are then checked intrabar against the execution contract's high/low.
    # Prefer ``distance`` to ``price``: signals come off the OI-weighted
    # continuous series but fills land on a real contract, and a distance is
    # anchored on the actual fill so the basis between the two cancels.
    #
    # The two form an OCO pair -- whichever trips first flattens the position
    # and cancels the other. A bar that touches both is resolved by
    # ``Engine._bracket_hit``, which prefers the stop.
    #
    # A ``distance`` rule carries into the next trade; a ``price`` rule is
    # dropped with the trade it first armed on, since one absolute level lands
    # on the wrong side of the next position (``Engine._price_level_spent``).

    @staticmethod
    def _bracket_spec(kind: str, price: Optional[float], distance: Optional[float]) -> dict:
        """One leg's rule, or a ``ValueError`` naming what was missing.

        Both arguments default to ``None`` because either one alone is a
        complete instruction -- but *neither* is not, and it used to fall
        through to no spec at all. A mistyped keyword (``dist=``) or a
        distance computed as ``None`` from an indicator that was not ready
        therefore left the position with no protective leg, and nothing said
        so: the strategy ran on to the next bar believing it was covered.
        """
        if price is not None:
            return {'price': float(price)}
        if distance is not None:
            return {'distance': float(distance)}
        raise ValueError(
            f'{kind} needs either price= or distance=; got neither. Pass a '
            f'distance wherever you can -- signals come off the weighted '
            f'series and fills land on a real contract, and a distance is '
            f'anchored on the fill so the basis between the two cancels.'
        )

    def set_stop(self, sym: str, price: Optional[float] = None, distance: Optional[float] = None) -> None:
        self._engine.stop_spec[sym] = self._bracket_spec('set_stop', price, distance)

    def cancel_stop(self, sym: str) -> None:
        self._engine.stop_spec.pop(sym, None)
        self._engine.live_stop.pop(sym, None)

    def stop_price(self, sym: str) -> Optional[float]:
        """Price of ``sym``'s currently resting stop on the held contract, or None.

        Already resolved from a ``distance`` spec on the first bar after entry
        and shifted by the realized roll basis across every roll, so a trailing
        stop can tighten against it directly without tracking contract codes or
        roll basis in strategy state.
        """
        live = self._engine.live_stop.get(sym)
        return float(live['price']) if live is not None else None

    def extreme(self, sym: str) -> Optional[float]:
        """Best price ``sym``'s open trade has reached since entry, or None when flat.

        Highest high for a long, lowest low for a short, measured on the
        execution contract (seeded from ``avg_entry`` at the fill and updated
        each session after ``INTRABAR``, entry bar included) and shifted by the
        realized roll basis whenever the position rolls.
        """
        ext = self._engine.trade_extreme.get(sym)
        return float(ext['price']) if ext is not None else None

    def set_take_profit(self, sym: str, price: Optional[float] = None, distance: Optional[float] = None) -> None:
        """Target that closes the whole position when touched intrabar.

        Note this is a *touch* fill, at the target price (or at the open when
        the bar gapped past it). That is the right model for a resting limit
        order, and it is not the same rule as letting the bar close through
        the target and leaving at the next open (written in ``on_bar``). The
        two can differ by a lot: the trades that blow through a target are
        often the ones worth keeping, and a touch fill caps every one of them.
        Which rule suits a strategy is an empirical question; this one is
        opt-in.
        """
        self._engine.tp_spec[sym] = self._bracket_spec('set_take_profit', price, distance)

    def cancel_take_profit(self, sym: str) -> None:
        self._engine.tp_spec.pop(sym, None)
        self._engine.live_tp.pop(sym, None)

    def take_profit_price(self, sym: str) -> Optional[float]:
        """Price of ``sym``'s currently resting take-profit on the held contract, or None."""
        live = self._engine.live_tp.get(sym)
        return float(live['price']) if live is not None else None

    # ------------------------------------------------------------------
    # Sizing
    # ------------------------------------------------------------------

    def size_for_risk(self, sym: str, stop_distance: float, risk_pct: float) -> int:
        """Lots such that a full stop-out risks ``risk_pct`` of current equity.

        Returns 0 -- silently, as far as trading goes -- whenever the budget
        does not stretch to a single lot. That is the correct sizing answer
        (opening one anyway would spend more risk than ``risk_pct``
        authorized), but it is indistinguishable from "no signal" in the
        results, so each zero is traced at DEBUG. DEBUG rather than WARNING
        because this is called per bar per symbol: run with ``--verbose`` when
        a strategy trades less than expected.
        """
        if not math.isfinite(stop_distance) or stop_distance <= 0:
            logger.debug('%s: stop_distance=%s is not positive/finite; 0 lots', sym, stop_distance)
            return 0
        if not math.isfinite(risk_pct) or risk_pct <= 0:
            logger.debug('%s: risk_pct=%s is not positive/finite; 0 lots', sym, risk_pct)
            return 0
        multiplier = product_costs(sym)['multiplier']
        per_lot_risk = stop_distance * multiplier
        if not math.isfinite(per_lot_risk) or per_lot_risk <= 0:
            logger.debug('%s: per-lot risk=%s is not positive; 0 lots', sym, per_lot_risk)
            return 0
        equity = self.equity
        if not math.isfinite(equity) or equity <= 0:
            logger.debug('%s: equity=%s is not positive; 0 lots', sym, equity)
            return 0
        risk_amount = equity * risk_pct
        lots = int(risk_amount // per_lot_risk)
        if lots <= 0:
            logger.debug(
                '%s: risk budget %.2f is under one lot (stop %.4f x multiplier %s '
                '= %.2f per lot); 0 lots',
                sym, risk_amount, stop_distance, multiplier, per_lot_risk,
            )
            return 0
        return lots
