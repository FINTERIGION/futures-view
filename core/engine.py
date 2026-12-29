"""Four-phase day loop: OPEN -> INTRABAR -> SIGNAL -> SETTLE.

See Execution model in docs/backtest.md. Order routing is contract-agnostic at the point
a strategy calls ``ctx.set_target`` / ``ctx.buy`` / ``ctx.sell`` -- the
engine only resolves *which* calendar contract an order lands on at the
moment it actually fills (``MarketData.contract_by_bar``), so there is no
need to detect and re-route a "signal placed the day before a roll" the way
the old backtrader strategy base had to.
"""

from __future__ import annotations

import logging
import math
from datetime import date as Date
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from datafeed.products import tick_size

from .broker import Broker
from .ledger import Ledger
from .market import MarketData
from .types import Reason

logger = logging.getLogger(__name__)


def _to_date(np_date) -> Date:
    return pd.Timestamp(np_date).date()


class Engine:
    def __init__(
        self,
        market: MarketData,
        strategy,
        initial_cash: float = 100_000.0,
        slippage: float = 0.0,
        limit_lock_pct: float = 0.0,
        min_volume: float = 0.0,
        compound: bool = True,
    ):
        self.market = market
        self.symbols = market.symbols
        self.strategy = strategy
        # In ticks, not price points: a fill is charged
        # ``slippage × tick_size(symbol)``, so one setting means the same thing
        # on gold (0.02 per tick) as on copper (10 per tick).
        self.slippage = float(slippage)
        limit_pct = float(limit_lock_pct)
        if not math.isfinite(limit_pct) or not (0.0 <= limit_pct < 1.0):
            raise ValueError(f'limit_lock_pct must be finite in [0, 1), got {limit_lock_pct!r}')
        self.limit_lock_pct = limit_pct
        min_vol = float(min_volume)
        if not math.isfinite(min_vol) or min_vol < 0.0:
            raise ValueError(f'min_volume must be finite >= 0, got {min_volume!r}')
        self.min_volume = min_vol
        self.compound = bool(compound)
        if not self.compound:
            ic = float(initial_cash)
            if not math.isfinite(ic) or ic <= 0.0:
                raise ValueError(
                    f'initial_cash must be finite > 0 when compound=False, got {initial_cash!r}'
                )
            self._pinned_equity: Optional[float] = ic
        else:
            self._pinned_equity = None

        self.broker = Broker(initial_cash)
        self.ledger = Ledger()

        # Orders the account could not fund, and the bar the account died on.
        # Both are engine-only facts: a strategy sees neither its own rejected
        # order nor the run ending early, so they are reported at the end.
        self.rejections: List[dict] = []
        # Orders, rolls, brackets, or liquidations blocked by a one-tick
        # limit-up/down lock when ``limit_lock_pct > 0``.
        self.limit_blocks: List[dict] = []
        # Non-reducing signal orders skipped because the execution contract's
        # session volume fell below ``min_volume``.
        self.liquidity_skips: List[dict] = []
        # Rolls that had to leave a contract at its carried mark because the
        # leg being rolled out of had already printed for the last time. Those
        # fills happened at a price nobody traded, so they are disclosed rather
        # than buried -- see ``_maybe_roll``.
        self.stranded_rolls: List[dict] = []
        # Orders dropped because the product's own indicators were not valid
        # yet, aggregated per product. Invisible to the strategy that placed
        # them, so they are counted here and reported at the end.
        self.warmup_skips: Dict[str, dict] = {}
        self.blown_up = False
        self.blown_up_date: Optional[Date] = None
        self.blown_up_bar: Optional[int] = None

        self.pending: Dict[str, int] = {}      # queued from last SIGNAL phase, fills this OPEN
        self.deferred: Dict[str, int] = {}      # accumulated while dark, replays once live
        self.queued: Dict[str, int] = {}        # this bar's SIGNAL-phase order deltas
        # Two protective legs of one bracket. The ``*_spec`` half is the rule
        # -- it survives a dark bar, and a ``distance`` rule re-arms after a
        # close and reopen -- while the ``live_*`` half is the order actually
        # resting on a contract right now. A resting order carries the
        # ``anchor`` it was resolved from (see ``_bracket_anchor``), and
        # ``_arm_brackets`` re-resolves it whenever that anchor moves, so the
        # level always reflects the current rule and the current position
        # rather than whichever of the two happened to come first. Either leg
        # filling cancels both (OCO), in ``_intrabar_phase``.
        self.stop_spec: Dict[str, dict] = {}    # {'distance': x} or {'price': x}
        self.live_stop: Dict[str, dict] = {}    # {'price','contract','anchor'} currently resting
        self.tp_spec: Dict[str, dict] = {}      # take-profit, same shape as stop_spec
        self.live_tp: Dict[str, dict] = {}
        # ``(spec, trade_id)`` for each ``price`` rule, recorded the first time
        # it arms: the trade that level was named for. See ``_price_level_spent``.
        self.stop_owner: Dict[str, tuple] = {}
        self.tp_owner: Dict[str, tuple] = {}
        # ``{'trade_id': id, 'price': ext}`` for each open position: the best
        # price reached on the execution contract since entry, shifted by the
        # roll basis alongside the brackets.
        self.trade_extreme: Dict[str, dict] = {}
        # ``{'trade_id': id, 'price': base}`` for each open position: the entry
        # price anchor used to resolve ``distance`` brackets, shifted by the
        # roll basis on a roll so original risk distance is preserved on the
        # new contract rather than reset to roll-day open.
        self.trade_anchor: Dict[str, dict] = {}

        self.indicators: Dict[tuple, "object"] = {}
        # Warmup is tracked per product, not once for the whole universe: a
        # product listed late (or simply missing early history) must not hold
        # the rest of the universe out of the market. ``require_warmup`` only
        # ever raises a symbol's entry, never lowers it.
        self.warmup_by_symbol: Dict[str, int] = {sym: 0 for sym in self.symbols}

        self.equity_records: List[dict] = []
        self.signal_log: List[dict] = []
        self._prev_equity = initial_cash

    @property
    def warmup_index(self) -> int:
        """First bar on which *any* product can trade.

        This gates the signal phase as a whole: there is no point calling
        ``on_bar`` before the earliest-warming product is ready, but waiting
        for the slowest one would throw away every other product's history.
        Per-product readiness is enforced separately, in ``warmup_by_symbol``.
        """
        if not self.warmup_by_symbol:
            return 0
        return min(self.warmup_by_symbol.values())

    @property
    def warmup_full(self) -> int:
        """First bar on which *every* product can trade.

        An absolute bar index, so it includes however long the last product
        took to *list*, not only its indicator warmup.
        """
        if not self.warmup_by_symbol:
            return 0
        return max(self.warmup_by_symbol.values())

    def require_warmup(self, sym: str, first_valid: int) -> int:
        """Hold ``sym`` out of the market until bar ``first_valid``.

        Monotonic on purpose -- it raises a product's warmup and never lowers
        it -- so indicators registered in any order settle on the strictest
        one. This is the only supported way to move ``warmup_by_symbol``.
        """
        current = self.warmup_by_symbol.get(sym, 0)
        bar = max(current, int(first_valid))
        self.warmup_by_symbol[sym] = bar
        return bar

    @property
    def record_start(self) -> int:
        """First bar that appears in ``equity_records``: ``warmup_index``.

        Bars before it are ones ``_signal_phase`` skips entirely, so recording
        them would prepend a run of flat, zero-return bars that no decision of
        the strategy's produced -- deflating Sharpe, volatility and capital
        exposure by an amount that varies with the strategy's lookback.
        """
        return self.warmup_index

    # ------------------------------------------------------------------
    # Contract / price helpers
    # ------------------------------------------------------------------

    def _held_legs(self, sym: str) -> List[tuple]:
        """``[(contract, size)]`` for every contract ``sym`` is positioned in.

        The engine maintains a one-leg-per-product invariant (``_maybe_roll``
        moves the whole position onto the calendar contract, and
        ``_fill_signal`` only ever adds to the leg already held), so this
        returns at most one pair. It returns a list anyway because that
        invariant is worth being able to *check* rather than assume: brackets,
        the ledger and the margin model are all keyed by product, and a second
        leg appearing behind their backs is the kind of thing that shows up as
        a mispriced stop or a reconciliation drift three layers away.
        """
        return [
            (contract, pos.size)
            for (s, contract), pos in self.broker.positions.items()
            if s == sym and pos.size != 0
        ]

    def _current_contract(self, sym: str) -> Optional[str]:
        """The single contract ``sym`` is positioned in, or None when flat."""
        legs = self._held_legs(sym)
        if not legs:
            return None
        if len(legs) > 1:
            # Never expected. Reported rather than silently resolved, because
            # everything downstream (one bracket per product, one ledger row
            # per product) would otherwise describe only part of the book.
            logger.error(
                '%s is split across %d contracts (%s) -- the one-leg invariant '
                'is broken; brackets and the trade log will describe only the '
                'largest leg. The next roll folds them back together.',
                sym, len(legs), ', '.join(f'{c}:{s:+d}' for c, s in legs),
            )
        return max(legs, key=lambda leg: abs(leg[1]))[0]

    def _has_future_print(self, sym: str, contract: str, i: int) -> bool:
        """Whether ``contract`` prints again at or after bar ``i``.

        False means the contract is finished as far as this run can see, so
        waiting for a real price on it is waiting for something that will
        never arrive. A contract still alive past the run's end date is
        finished within it, which is the right answer for a backtest that
        ends there anyway.
        """
        panel = self.market.products.get(sym)
        series = panel.contracts.get(contract) if panel is not None else None
        if series is None or not len(series.live_bars):
            return False
        return int(series.live_bars[-1]) >= i

    def _slipped(self, price: float, size: int, sym: str) -> float:
        """``price`` moved against an order of ``size`` by the slippage, which
        is charged in ticks of ``sym``. Applied to every market-style fill: an
        open, a roll leg, a triggered stop, a forced liquidation."""
        if not self.slippage:
            return price
        offset = self.slippage * tick_size(sym)
        if size > 0:
            return price + offset
        return price - offset

    def _row_for(self, sym: str, contract: str, i: int) -> Optional[np.ndarray]:
        """``contract``'s OHLCV row at bar ``i``, or None if it did not print.

        Also returns None for a contract the panel has no series for at all,
        so callers never have to trust that ``contract_by_bar`` and
        ``ProductPanel.contracts`` agree.
        """
        panel = self.market.products.get(sym)
        if panel is None or not contract:
            return None
        series = panel.contracts.get(contract)
        if series is None:
            return None
        return series.row_at(i)

    def _prev_settle_for(self, sym: str, contract: str, i: int) -> Optional[float]:
        """Prior live session's settle (or close) for ``contract`` before bar ``i``."""
        panel = self.market.products.get(sym)
        if panel is None or not contract:
            return None
        series = panel.contracts.get(contract)
        if series is None or not len(series.live_bars):
            return None
        pos = int(np.searchsorted(series.live_bars, i))
        if pos <= 0 or pos >= len(series.live_bars) or int(series.live_bars[pos]) != i:
            return None
        prev_row = series.ohlcv[pos - 1]
        ref = float(prev_row[4])
        if not (math.isfinite(ref) and ref > 0):
            ref = float(prev_row[3])
        return ref if (math.isfinite(ref) and ref > 0) else None

    def _limit_lock_dir(self, sym: str, contract: str, i: int) -> int:
        """Detect a one-tick limit-up (+1) or limit-down (-1) lock on ``contract``
        at bar ``i``, else 0. Disabled when ``limit_lock_pct == 0``."""
        if self.limit_lock_pct <= 0.0:
            return 0
        row = self._row_for(sym, contract, i)
        if row is None:
            return 0
        o, h, l, c = float(row[0]), float(row[1]), float(row[2]), float(row[3])
        if abs(h - l) > 1e-9 or abs(o - c) > 1e-9 or abs(o - h) > 1e-9:
            return 0
        prev_settle = self._prev_settle_for(sym, contract, i)
        if prev_settle is None:
            return 0
        move = (c - prev_settle) / prev_settle
        if move >= self.limit_lock_pct:
            return 1
        if move <= -self.limit_lock_pct:
            return -1
        return 0

    def _is_order_limit_blocked(self, sym: str, contract: str, i: int, size: int) -> int:
        """Return +1 (limit-up) or -1 (limit-down) when ``size`` cannot fill
        because the bar is locked in that direction, else 0."""
        if not size or self.limit_lock_pct <= 0.0:
            return 0
        lock = self._limit_lock_dir(sym, contract, i)
        if (lock > 0 and size > 0) or (lock < 0 and size < 0):
            return lock
        return 0

    def _record_limit_block(
        self, sym: str, contract: str, size: int, i: int, date: Date, phase: str, lock: int,
    ) -> None:
        self.limit_blocks.append({
            'date': date,
            'bar_index': i,
            'symbol': sym,
            'contract': contract,
            'size': int(size),
            'phase': phase,
            'direction': 'limit_up' if lock > 0 else 'limit_down',
        })

    def open_lookup(self, i: int) -> Callable[[str, str], Optional[float]]:
        def lookup(symbol: str, contract: str) -> Optional[float]:
            row = self._row_for(symbol, contract, i)
            if row is None:
                return None
            px = float(row[0])
            return px if (math.isfinite(px) and px > 0.0) else None

        return lookup

    def settle_lookup(self, i: int) -> Callable[[str, str], Optional[float]]:
        def lookup(symbol: str, contract: str) -> Optional[float]:
            row = self._row_for(symbol, contract, i)
            if row is None:
                return None
            px = float(row[4])  # open high low close settle oi volume
            if not (math.isfinite(px) and px > 0.0):
                px = float(row[3])
            return px if (math.isfinite(px) and px > 0.0) else None

        return lookup

    # ------------------------------------------------------------------
    # OPEN phase
    # ------------------------------------------------------------------

    def _defer_symbol(self, sym: str) -> None:
        """Hold this bar's order over: the product had no session to fill it on.

        The protective bracket is left exactly as it is. A dark bar cannot
        fill either leg anyway -- ``_intrabar_phase`` has no row to check them
        against -- so clearing them here, as this used to, bought nothing and
        cost a good deal: ``_arm_brackets`` put them straight back at the end
        of the same phase, and a ``distance`` leg came back re-resolved
        against whatever the position's cost had since become. Which meant a
        non-trading day could move a stop, and two runs differing only in
        where the holidays fell did not agree.
        """
        amt = self.pending.pop(sym, 0)
        if amt:
            self.deferred[sym] = self.deferred.get(sym, 0) + amt

    def _maybe_roll(self, sym: str, i: int, date: Date) -> None:
        """Move ``sym``'s whole position onto today's calendar contract.

        Each held leg is rolled **by its own size**, never by the product's
        net across contracts: closing ``net_position`` on one leg overshoots
        the moment a product is split across two, which flips that leg short
        and grows the book every bar it repeats.

        A leg whose contract did not print today has no exit price, and what
        happens then depends on whether one is still coming:

        * **Still trading** -- an ordinary dark day. The roll waits, and
          ``_fill_signal`` keeps new orders on this same leg meanwhile, so
          the wait cannot itself split the product.
        * **Finished printing** -- expired, or delisted mid-run. Waiting is
          waiting forever, so the leg is closed at its carried mark and the
          exposure moves on. That fill is at a price nobody traded, so it is
          recorded in ``stranded_rolls`` and warned about at the end of the
          run rather than passed off as an ordinary roll.
        """
        panel = self.market.products[sym]
        target = panel.active_contract(i)
        if not target:
            return
        legs = [(c, size) for c, size in self._held_legs(sym) if c != target]
        if not legs:
            return
        new_row = self._row_for(sym, target, i)
        if new_row is None:
            return  # target has no print today; delay the roll
        new_open = float(new_row[0])

        rolled = []
        for contract, size in legs:
            old_row = self._row_for(sym, contract, i)
            if old_row is not None:
                old_ref = float(old_row[0])
                stranded = False
            elif not self._has_future_print(sym, contract, i):
                old_ref = self.broker.positions[(sym, contract)].last_mark
                stranded = True
            else:
                continue  # alive, just dark today -- its roll waits for a print

            close_size = -size
            if not stranded:
                close_lock = self._is_order_limit_blocked(sym, contract, i, close_size)
                if close_lock:
                    self._record_limit_block(sym, contract, close_size, i, date, 'roll_close', close_lock)
                    continue
            open_lock = self._is_order_limit_blocked(sym, target, i, size)
            if open_lock:
                self._record_limit_block(sym, target, size, i, date, 'roll_open', open_lock)
                continue

            close_price = self._slipped(old_ref, close_size, sym)
            f = self.broker.fill(sym, contract, close_size, close_price, i, date,
                                 reason=Reason.ROLL)
            if f:
                self.ledger.process_fill(f)

            open_price = self._slipped(new_open, size, sym)
            f = self.broker.fill(sym, target, size, open_price, i, date, reason=Reason.ROLL)
            if f:
                self.ledger.process_fill(f)

            if stranded:
                self.stranded_rolls.append({
                    'date': date, 'bar_index': i, 'symbol': sym,
                    'from_contract': contract, 'to_contract': target,
                    'size': size, 'mark': old_ref,
                })
                logger.warning(
                    '%s: %s printed for the last time before bar %d, so its %+d lot(s) '
                    'were rolled into %s at the carried mark %.4f -- a price that was '
                    'never traded.', date, contract, i, size, target, old_ref,
                )
            rolled.append((abs(size), old_ref))

        if rolled:
            # Basis of the leg that actually carries the bracket (the largest,
            # which is what `_current_contract` reports). Unslipped on both
            # sides so the shift is the market's basis, not the fill's.
            _, ref = max(rolled, key=lambda pair: pair[0])
            self._reanchor_brackets(sym, new_open - ref)

    def _reanchor_brackets(self, sym: str, basis: float) -> None:
        """Put both protective legs back on the price scale they now trade on.

        A roll changes which contract the bracket is checked against, and two
        calendar contracts run a basis of a few percent. Both ``price`` rules
        and the ``distance`` entry anchor (``trade_anchor``) are shifted by
        the realized roll basis ``new_open - ref`` so the resting stop and
        take-profit keep their exact distance from the original entry on the
        new contract's scale, rather than resetting to roll-day open.
        """
        for spec_by_sym, live in ((self.stop_spec, self.live_stop),
                                  (self.tp_spec, self.live_tp)):
            spec = spec_by_sym.get(sym)
            if spec is not None and 'price' in spec:
                spec['price'] = float(spec['price']) + basis
            live.pop(sym, None)   # re-armed against the new leg in `_arm_brackets`
        ext = self.trade_extreme.get(sym)
        if ext is not None:
            ext['price'] = float(ext['price']) + basis
        anc = self.trade_anchor.get(sym)
        if anc is not None:
            anc['price'] = float(anc['price']) + basis

    def _clear_unbound_price_specs(self, sym: str) -> None:
        """Drop ``price`` specs set while flat that never armed onto a trade."""
        for spec_by_sym, owner in ((self.stop_spec, self.stop_owner),
                                   (self.tp_spec, self.tp_owner)):
            spec = spec_by_sym.get(sym)
            if spec is not None and 'price' in spec and (owner.get(sym) or (None,))[0] is not spec:
                del spec_by_sym[sym]

    def _distance_base(self, sym: str, contract: str) -> Optional[float]:
        anc = self.trade_anchor.get(sym)
        if anc is not None:
            return float(anc['price'])
        pos = self.broker.positions.get((sym, contract))
        return float(pos.avg_entry) if pos is not None else None

    def _execute_signal_fill(
        self, sym: str, contract: str, i: int, date: Date, size: int, price: float,
    ) -> None:
        """Apply a validated signal fill to broker, ledger, trade anchor, and signal_log."""
        prev_net = self.broker.net_position(sym)
        prev_anchor = self.trade_anchor.get(sym)
        f = self.broker.fill(sym, contract, size, price, i, date, reason=Reason.SIGNAL)
        if f is None:
            return
        self.ledger.process_fill(f)
        new_net = self.broker.net_position(sym)
        if new_net == 0:
            self.trade_anchor.pop(sym, None)
        else:
            trade = self.ledger.open_trade_id(sym)
            if prev_anchor is not None and prev_anchor.get('trade_id') == trade:
                if prev_net != 0 and (prev_net > 0) == (new_net > 0) and abs(new_net) > abs(prev_net):
                    add_qty = abs(new_net) - abs(prev_net)
                    prev_anchor['price'] = float(
                        (abs(prev_net) * prev_anchor['price'] + add_qty * price) / abs(new_net)
                    )
            else:
                pos = self.broker.positions.get((sym, contract))
                if pos is not None:
                    self.trade_anchor[sym] = {'trade_id': trade, 'price': float(pos.avg_entry)}
        self.signal_log.append({
            'date': date, 'price': price,
            'direction': 'buy' if size > 0 else 'sell',
            'size': size, 'comm': f.commission, 'symbol': sym,
        })

    def _fill_signal(self, sym: str, i: int, date: Date, size: int) -> bool:
        """Fill ``size`` at this bar's open; False if there was no price to fill on.

        Orders land on the leg the product is **already** positioned in, and
        only on the calendar contract when it is flat. By the time this runs
        ``_maybe_roll`` has already moved the position onto the calendar
        contract unless the leg it holds is dark today or limit-locked. If a
        roll is still pending (``held_contract != active``), risk-increasing
        adds defer rather than expanding exposure on the expiring contract,
        while reversals close the old contract first and route the new opening
        leg onto the active contract.

        Reversals never trap an existing position behind ``min_volume`` or
        ``can_afford``: if the opening leg is skipped or unaffordable, the
        closing half still executes to flatten the position and only the
        opening half is skipped/rejected.
        """
        if not size:
            return True
        held_contract = self._current_contract(sym)
        active = self.market.products[sym].active_contract(i)
        held = self.broker.net_position(sym)
        is_reversal = held != 0 and (held > 0) != (size > 0) and abs(size) > abs(held)

        # Pending delayed roll (old leg could not roll due to dark bar or limit lock):
        # never add exposure onto the expiring contract; split reversals across old/new legs.
        if held_contract is not None and active and held_contract != active:
            if held != 0 and (held > 0) == (size > 0):
                return False
            if is_reversal:
                close_part = -held
                open_part = held + size
                if not self._fill_signal(sym, i, date, close_part):
                    return False
                if not self._fill_signal(sym, i, date, open_part):
                    self.deferred[sym] = self.deferred.get(sym, 0) + open_part
                return True

        contract = held_contract or active
        row = self._row_for(sym, contract, i)
        if row is None:
            return False  # calendar contract has no print today; nothing to fill against
        lock = self._is_order_limit_blocked(sym, contract, i, size)
        if lock:
            self._record_limit_block(sym, contract, size, i, date, 'signal', lock)
            return False
        if self.min_volume > 0.0 and self._order_priority(sym, size) > 0:
            vol = float(row[6])
            if not math.isfinite(vol) or vol < self.min_volume:
                if is_reversal:
                    close_part = -held
                    open_part = held + size
                    close_price = self._slipped(float(row[0]), close_part, sym)
                    self._execute_signal_fill(sym, contract, i, date, close_part, close_price)
                    skipped_size = int(open_part)
                else:
                    skipped_size = int(size)
                self.liquidity_skips.append({
                    'date': date,
                    'bar_index': i,
                    'symbol': sym,
                    'contract': contract,
                    'size': skipped_size,
                    'volume': vol if math.isfinite(vol) else 0.0,
                    'min_volume': self.min_volume,
                })
                if self.broker.net_position(sym) == 0:
                    self._clear_unbound_price_specs(sym)
                return True
        price = self._slipped(float(row[0]), size, sym)
        if not self.broker.can_afford(
            sym, contract, size, price, bar_index=i, reference_equity=self._pinned_equity,
        ):
            if is_reversal:
                close_part = -held
                open_part = held + size
                self._execute_signal_fill(sym, contract, i, date, close_part, price)
                self._reject(sym, contract, open_part, price, i, date)
            else:
                self._reject(sym, contract, size, price, i, date)
            if self.broker.net_position(sym) == 0:
                self._clear_unbound_price_specs(sym)
            return True
        self._execute_signal_fill(sym, contract, i, date, size, price)
        return True

    def _reject(self, sym: str, contract: str, size: int, price: float,
                i: int, date: Date) -> None:
        """Record an order the account cannot fund.

        Rejected, not deferred: a deferred order is one the *market* could not
        fill and which the same decision still stands behind, so it replays.
        This one the account refused, and replaying it would open the position
        on a later bar at a price no signal chose. A strategy that still wants
        it will ask again next bar, off a fresh signal -- which is also what a
        real rejection leaves you doing.
        """
        sim_equity, margin_used, sim_available = self.broker.valuation()
        equity = self._pinned_equity if self._pinned_equity is not None else sim_equity
        available = (
            self._pinned_equity - margin_used
            if self._pinned_equity is not None
            else sim_available
        )
        self.rejections.append({
            'date': date, 'bar_index': i, 'symbol': sym, 'contract': contract,
            'size': size, 'price': price, 'equity': equity,
            'margin_used': margin_used, 'available': available,
            'margin_required': self.broker.margin_for(sym, size, price),
        })
        logger.debug(
            'Rejected %+d %s @ %.2f: needs %.2f margin, only %.2f available',
            size, contract, price, self.broker.margin_for(sym, size, price), available,
        )

    def _flush_and_fill_pending(self, sym: str, i: int, date: Date) -> None:
        amt = self.deferred.pop(sym, 0) + self.pending.pop(sym, 0)
        if not self._fill_signal(sym, i, date, amt):
            self.deferred[sym] = amt   # keep it queued, same as a dark bar

    def _bracket_anchor(self, sym: str, net: int, contract: str, spec: dict) -> tuple:
        """Everything the resting level was resolved from.

        A live order whose anchor still matches is still the right level; one
        whose anchor moved has to be resolved again. Deciding that on the
        *inputs* rather than on "is an order currently resting" is the whole
        point: the old rule re-armed only when ``live_*`` happened to be empty,
        which made a level depend on unrelated history -- a dark bar cleared
        the resting order and silently re-anchored it, a reversal did not
        clear it and left a short holding the long's stop, and a strategy
        calling ``set_stop`` again while one rested changed nothing at all.
        """
        if 'price' in spec:
            return (contract, float(spec['price']))
        base = self._distance_base(sym, contract)
        return (contract, 1 if net > 0 else -1, base, float(spec['distance']))

    def _arm_one(self, sym: str, net: int, contract: str, spec: dict,
                 live: Dict[str, dict], sign: int, anchor: tuple) -> None:
        """Resolve one protective leg into a resting order on ``contract``.

        ``sign`` is -1 for the stop and +1 for the take-profit: a long's stop
        sits ``distance`` below its cost and its target ``distance`` above,
        and a short mirrors both.

        A ``distance`` is resolved against ``trade_anchor`` -- the entry price
        paid on the real contract, shifted by the realized roll basis on any
        subsequent roll -- rather than against anything from the weighted
        continuous series. An explicit ``price`` is taken at face value.
        """
        if 'price' in spec:
            price = spec['price']
        else:
            base = self._distance_base(sym, contract)
            offset = sign * spec['distance']
            price = base + offset if net > 0 else base - offset
        live[sym] = {'price': float(price), 'contract': contract, 'anchor': anchor}

    @staticmethod
    def _price_level_spent(sym: str, spec: dict, owner: Dict[str, tuple], trade) -> bool:
        """Whether ``spec`` is a ``price`` level named for a trade that is over.

        A ``distance`` is relative to whatever position holds it, so it carries
        from one trade to the next. A ``price`` is one absolute level, placed on
        one side of one position's market. Carried past that trade it lands on
        the wrong side of the next: a long's stop below the market becomes a
        short's stop below the market, which ``_bracket_hit``'s gap tier fills
        at the very next open -- the new position closed on its first bar by a
        rule nobody set for it. The same goes for a reopen on the same side at
        a price the old level is now above.

        So a price rule belongs to the trade it first arms on, recorded here as
        ``(spec, trade_id)``. A rule set while flat has not armed yet and waits
        for the entry it was set for, deferred or not. A fresh ``set_stop`` is
        a new dict, so it is never mistaken for the one already bound.
        """
        if 'price' not in spec:
            return False
        bound = owner.get(sym)
        if bound is None or bound[0] is not spec:
            owner[sym] = (spec, trade)
            return False
        return bound[1] != trade

    def _arm_brackets(self, i: int, date: Date) -> None:
        """Arm stop and take-profit at the end of OPEN, against today's fill.

        Each leg is re-resolved whenever what it was resolved *from* has moved
        -- the position's cost, its side, or the contract it sits on -- and
        left alone otherwise. ``*_spec`` is the source of truth; a spec that
        has gone away takes its resting order with it, and a ``price`` spec
        goes away with the trade it was armed on (see ``_price_level_spent``).
        """
        for sym in self.symbols:
            net = self.broker.net_position(sym)
            if net == 0:
                # stale orders from a position that's since closed
                self.live_stop.pop(sym, None)
                self.live_tp.pop(sym, None)
                self.trade_extreme.pop(sym, None)
                self.trade_anchor.pop(sym, None)
                # ...and any price level that position armed. Only a spec
                # already bound to a trade is dropped; one set while flat is
                # still waiting for its entry.
                for spec_by_sym, owner in ((self.stop_spec, self.stop_owner),
                                           (self.tp_spec, self.tp_owner)):
                    spec = spec_by_sym.get(sym)
                    if spec is not None and (owner.get(sym) or (None,))[0] is spec:
                        del spec_by_sym[sym]
                        del owner[sym]
                continue
            contract = self._current_contract(sym)
            if contract is None:
                continue
            trade = self.ledger.open_trade_id(sym)
            avg_entry = self.broker.positions[(sym, contract)].avg_entry
            ext = self.trade_extreme.get(sym)
            if ext is None or ext.get('trade_id') != trade:
                self.trade_extreme[sym] = {'trade_id': trade, 'price': float(avg_entry)}
            anc = self.trade_anchor.get(sym)
            if anc is None or anc.get('trade_id') != trade:
                self.trade_anchor[sym] = {'trade_id': trade, 'price': float(avg_entry)}
            for spec_by_sym, live, owner, sign in (
                (self.stop_spec, self.live_stop, self.stop_owner, -1),
                (self.tp_spec, self.live_tp, self.tp_owner, +1),
            ):
                spec = spec_by_sym.get(sym)
                if spec and self._price_level_spent(sym, spec, owner, trade):
                    del spec_by_sym[sym]
                    del owner[sym]
                    spec = None
                if not spec:
                    live.pop(sym, None)
                    continue
                anchor = self._bracket_anchor(sym, net, contract, spec)
                resting = live.get(sym)
                if resting is not None and resting.get('anchor') == anchor:
                    continue
                self._arm_one(sym, net, contract, spec, live, sign, anchor)

    def _order_priority(self, sym: str, amt: int) -> int:
        """Execution tier for ``amt`` inside ``_open_phase``.

        Risk-reducing orders run before risk-increasing orders so closing one
        product frees its margin ahead of opening another on the same bar,
        regardless of the order ``self.symbols`` was passed in:
          0: pure close or partial reduction (strictly releases margin)
          1: exposure-shrinking reversal (atomic flip with smaller |size|)
          2: open, add, or equal/larger reversal
        """
        held = self.broker.net_position(sym)
        if held == 0 or (held > 0) == (amt > 0):
            return 2
        after = held + amt
        if after == 0 or ((after > 0) == (held > 0) and abs(after) < abs(held)):
            return 0
        if abs(after) < abs(held):
            return 1
        return 2

    def _open_phase(self, i: int, date: Date) -> None:
        live_syms: List[str] = []
        # Pass 1: defer dark sessions and complete contract rolls first.
        for sym in self.symbols:
            panel = self.market.products[sym]
            if not panel.can_trade(i):
                self._defer_symbol(sym)
                continue
            self._maybe_roll(sym, i, date)
            live_syms.append(sym)

        # Mark all surviving held legs to today's OPEN before Pass 2 affordability
        # checks run, so overnight gaps on non-trading symbols are reflected in
        # portfolio equity and margin.
        if self.broker.positions:
            self.broker.mark_to_market(self.open_lookup(i))

        # Pass 2: execute closes/reductions before opens/adds so freed margin
        # is immediately available to new entries on the same rebalance bar.
        tiered: List[tuple] = []
        for order_idx, sym in enumerate(live_syms):
            amt = self.deferred.pop(sym, 0) + self.pending.pop(sym, 0)
            if amt:
                tiered.append((self._order_priority(sym, amt), order_idx, sym, amt))
        tiered.sort(key=lambda item: (item[0], item[1]))

        for _, _, sym, amt in tiered:
            if not self._fill_signal(sym, i, date, amt):
                self.deferred[sym] = self.deferred.get(sym, 0) + amt

        self._arm_brackets(i, date)

    # ------------------------------------------------------------------
    # INTRABAR phase
    # ------------------------------------------------------------------

    @staticmethod
    def _bracket_hit(net: int, o: float, h: float, l: float,
                     stop: Optional[float], target: Optional[float]):
        """``(fill_price, Reason)`` for whichever leg trips today, else None.

        Two tiers, checked in order, because a daily bar records no path:

        1. **Gapped through at the open.** Whichever level the open is already
           past fills *at the open* -- the bar never traded better than that.
           This tier has to come first: a long that gaps above its target never
           had the chance to trade back down to its stop, so ranking the stop
           ahead of it would book a loss the day the position won.
        2. **Touched during the session.** Here the open sits between the two
           levels and high/low say only that a level was reached, never when.
           The **stop wins** -- the pessimistic read, so a bracket can never
           flatter a backtest by assuming the target came first.

        With ``target`` None this is exactly the old stop-only rule.
        """
        if net > 0:
            if stop is not None and o <= stop:
                return o, Reason.STOP
            if target is not None and o >= target:
                return o, Reason.TAKE_PROFIT
            if stop is not None and l <= stop:
                return stop, Reason.STOP
            if target is not None and h >= target:
                return target, Reason.TAKE_PROFIT
        elif net < 0:
            if stop is not None and o >= stop:
                return o, Reason.STOP
            if target is not None and o <= target:
                return o, Reason.TAKE_PROFIT
            if stop is not None and h >= stop:
                return stop, Reason.STOP
            if target is not None and l <= target:
                return target, Reason.TAKE_PROFIT
        return None

    def _intrabar_phase(self, i: int, date: Date) -> None:
        for sym in sorted(set(self.live_stop) | set(self.live_tp)):
            stop_info = self.live_stop.get(sym)
            tp_info = self.live_tp.get(sym)
            # Both legs are armed off `_current_contract` and both migrate on a
            # roll, so they never disagree; either one names the contract.
            contract = (stop_info or tp_info)['contract']
            row = self._row_for(sym, contract, i)
            if row is None:
                continue
            o, h, l = float(row[0]), float(row[1]), float(row[2])
            # The position on the contract the bracket is actually resting on,
            # not the product's net across contracts: filling `-net` on one leg
            # of a split product overshoots it into the opposite direction.
            pos = self.broker.positions.get((sym, contract))
            net = pos.size if pos is not None else 0
            if net == 0:
                self.live_stop.pop(sym, None)
                self.live_tp.pop(sym, None)
                continue
            hit = self._bracket_hit(
                net, o, h, l,
                stop_info['price'] if stop_info else None,
                tp_info['price'] if tp_info else None,
            )
            if hit is None:
                continue
            fill_price, reason = hit
            fsize = -net
            lock = self._is_order_limit_blocked(sym, contract, i, fsize)
            if lock:
                self._record_limit_block(sym, contract, fsize, i, date, reason.value, lock)
                continue
            if reason == Reason.STOP:
                # A triggered stop is a market order, touched or gapped, and
                # pays slippage like every other market fill -- this is where
                # it bites hardest, so leaving it out flattered every
                # stop-driven strategy run with `--slippage`. A take-profit
                # rests at its level like a limit order and fills there (or at
                # a better, gapped open), so it is left unslipped.
                fill_price = self._slipped(fill_price, fsize, sym)
            f = self.broker.fill(sym, contract, fsize, fill_price, i, date, reason=reason)
            if f:
                self.ledger.process_fill(f)
                self.signal_log.append({
                    'date': date, 'price': fill_price,
                    'direction': 'buy' if fsize > 0 else 'sell',
                    'size': fsize, 'comm': f.commission, 'symbol': sym,
                })
            # OCO: one leg filling flattens the position, so both resting orders
            # and any absolute ``price`` specs bound to this trade are cleared;
            # sticky ``distance`` specs stay armed for future entries.
            self.live_stop.pop(sym, None)
            self.live_tp.pop(sym, None)
            for spec_by_sym, owner in ((self.stop_spec, self.stop_owner),
                                       (self.tp_spec, self.tp_owner)):
                spec = spec_by_sym.get(sym)
                if spec is not None and 'price' in spec:
                    del spec_by_sym[sym]
                    owner.pop(sym, None)
            self.trade_extreme.pop(sym, None)
            self.trade_anchor.pop(sym, None)

        # Update each surviving position's extreme since entry with today's
        # session high (long) or low (short) on the held contract -- including
        # the entry bar itself, after its initial bracket check has run.
        for sym, ext in list(self.trade_extreme.items()):
            contract = self._current_contract(sym)
            pos = self.broker.positions.get((sym, contract)) if contract else None
            if pos is None or pos.size == 0:
                self.trade_extreme.pop(sym, None)
                continue
            row = self._row_for(sym, contract, i)
            if row is None:
                continue
            if pos.size > 0:
                ext['price'] = max(ext['price'], float(row[1]))
            else:
                ext['price'] = min(ext['price'], float(row[2]))

    # ------------------------------------------------------------------
    # SIGNAL phase
    # ------------------------------------------------------------------

    def _signal_phase(self, i: int, date: Date, bar_context_cls) -> None:
        self.queued = {}
        if i >= self.warmup_index:
            ctx = bar_context_cls(self, i, date)
            self.strategy.on_bar(ctx)
        for sym, delta in self.queued.items():
            if not delta:
                continue
            # ``ctx.can_trade`` already reports a still-warming product as
            # untradable, but a strategy is free not to ask; dropping the order
            # here makes per-product warmup hold whatever the strategy does.
            # Dropped, and *counted*: this is the one order the engine refuses
            # that the strategy has no way of noticing, and until it was
            # reported it looked from the outside exactly like a signal that
            # never fired -- see ``_report_unfinished``.
            if i < self.warmup_by_symbol.get(sym, 0):
                self._note_warmup_skip(sym, i, delta)
                continue
            self.pending[sym] = self.pending.get(sym, 0) + delta

    def _note_warmup_skip(self, sym: str, i: int, delta: int) -> None:
        """Book one order dropped because ``sym``'s own warmup is not done.

        Aggregated per product rather than kept row by row: a strategy with no
        ``can_trade`` guard signals on every bar of its warmup for every
        product, so a list would grow with the universe and tell the reader
        nothing a count and a bar range do not.
        """
        row = self.warmup_skips.get(sym)
        if row is None:
            self.warmup_skips[sym] = {
                'symbol': sym, 'n_orders': 1, 'lots': abs(delta),
                'first_bar': i, 'last_bar': i, 'ready_at': self.warmup_by_symbol.get(sym, 0),
            }
            return
        row['n_orders'] += 1
        row['lots'] += abs(delta)
        row['last_bar'] = i

    # ------------------------------------------------------------------
    # SETTLE phase
    # ------------------------------------------------------------------

    def _settle_phase(self, i: int, date: Date) -> None:
        lookup = self.settle_lookup(i)
        equity, margin_used, available = self.broker.mark_to_market(lookup)
        if self._pinned_equity is not None:
            unrealized_pnl = equity - self.broker.cash
            eff_available = self._pinned_equity + min(0.0, unrealized_pnl) - margin_used
        else:
            eff_available = available

        if eff_available < 0 and self.broker.positions:
            # A margin call closes at market, so it pays slippage like any
            # other market order. Limit-locked legs cannot be exited today.
            def _can_liq(sym: str, contract: str, size: int) -> bool:
                lock = self._is_order_limit_blocked(sym, contract, i, size)
                if lock:
                    self._record_limit_block(sym, contract, size, i, date, 'liquidation', lock)
                    return False
                return True

            liq_fills = self.broker.force_liquidate(
                i, date,
                price_for=lambda sym, size, mark: self._slipped(mark, size, sym),
                can_liquidate=_can_liq,
                stop_when_solvent=True,
                reference_equity=self._pinned_equity,
            )
            for f in liq_fills:
                self.ledger.process_fill(f)
                self.signal_log.append({
                    'date': date, 'price': f.price,
                    'direction': 'buy' if f.size > 0 else 'sell',
                    'size': f.size, 'comm': f.commission, 'symbol': f.symbol,
                })
            liquidated_syms = {f.symbol for f in liq_fills}
            for sym in liquidated_syms:
                if self.broker.net_position(sym) == 0:
                    self.trade_extreme.pop(sym, None)
                    self.trade_anchor.pop(sym, None)
                    self.live_stop.pop(sym, None)
                    self.live_tp.pop(sym, None)
                    self.pending.pop(sym, None)
                    self.deferred.pop(sym, None)
                    for spec_by_sym, owner in ((self.stop_spec, self.stop_owner),
                                               (self.tp_spec, self.tp_owner)):
                        spec = spec_by_sym.get(sym)
                        if spec is not None and 'price' in spec:
                            del spec_by_sym[sym]
                            owner.pop(sym, None)
            if not self.broker.positions:
                # Fully liquidated flat: drop any remaining queued deltas so
                # next OPEN does not open phantom positions on a wiped account.
                self.pending.clear()
                self.deferred.clear()
            equity, margin_used, available = self.broker.mark_to_market(lookup)

        # Insolvent even after the forced liquidation had its chance. Every bar
        # after this one would be fiction -- positions opened on capital that
        # does not exist -- so the run stops here and says so. When
        # ``compound=False``, each session is re-anchored to ``initial_cash``,
        # so historical cumulative P&L dips never permanently halt replay.
        if self._pinned_equity is None and equity <= 0 and not self.blown_up:
            self.blown_up = True
            self.blown_up_date = date
            self.blown_up_bar = i
            self.pending.clear()
            self.deferred.clear()

        if i < self.record_start:
            # Warmup window: valued for bookkeeping continuity only. Excluded
            # from the equity curve so the metrics reflect only bars the
            # strategy actually traded on, not its indicators' lookback.
            self._prev_equity = equity
            return

        prev = self._prev_equity
        denom = self._pinned_equity if self._pinned_equity is not None else prev
        daily_return = (equity - prev) / denom if denom else 0.0
        rec_available = (
            self._pinned_equity - margin_used
            if self._pinned_equity is not None
            else available
        )
        position = {sym: self.broker.net_position(sym) for sym in self.symbols}
        self.equity_records.append({
            'date': date, 'equity': equity, 'position': position,
            'daily_return': daily_return, 'margin_used': margin_used, 'available': rec_available,
        })
        self._prev_equity = equity

    # ------------------------------------------------------------------
    # Driver
    # ------------------------------------------------------------------

    def run_backtest(
        self,
        setup_context_cls,
        bar_context_cls,
        *,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict:
        setup_ctx = setup_context_cls(self)
        self.strategy.setup(setup_ctx)

        n = self.market.n_bars
        last_bar = n - 1
        cancelled = False
        for i in range(n):
            if cancel_check is not None and (i & 31) == 0 and cancel_check():
                cancelled = True
                break
            date = _to_date(self.market.dates[i])
            self._open_phase(i, date)
            self._intrabar_phase(i, date)
            self._signal_phase(i, date, bar_context_cls)
            self._settle_phase(i, date)
            if self.blown_up:
                last_bar = i
                break

        if not cancelled:
            if self.market.n_bars:
                last_date = _to_date(self.market.dates[last_bar])
                self.ledger.finish(self.broker, last_date, last_bar=last_bar)

            self._report_unfinished()

            on_finish = getattr(self.strategy, 'on_finish', None)
            if callable(on_finish):
                on_finish(self)

        return {
            'equity_records': self.equity_records,
            'trade_logs': self.ledger.trades,
            'signal_log': self.signal_log,
            'broker': self.broker,
            'ledger': self.ledger,
            'liquidation_count': self.broker.liquidation_count,
            'deferred': {sym: amt for sym, amt in self.deferred.items() if amt},
            'rejections': self.rejections,
            'limit_blocks': self.limit_blocks,
            'liquidity_skips': self.liquidity_skips,
            'stranded_rolls': self.stranded_rolls,
            'warmup_skips': dict(self.warmup_skips),
            'blown_up': self.blown_up,
            'blown_up_date': self.blown_up_date,
            'cancelled': cancelled,
        }

    def _report_unfinished(self) -> None:
        """Warn about the two ways a run can end with nothing to show for
        itself that neither the metrics nor the trade log can explain.

        Both are facts only the engine holds -- a strategy cannot see either
        one -- and both otherwise surface as a silent zero-trade result, which
        reads like "the signal never fired" when the truth is "the run never
        gave it the chance to". ``compute_metrics`` returns ``{}`` for the
        first case, so without this the CLI prints a table of zeros whose
        ``Initial Cash: 0.00`` sends the reader after ``--cash`` instead of
        after the lookback that actually caused it.
        """
        n_bars = self.market.n_bars
        if self.record_start >= n_bars:
            logger.warning(
                "No bar was traded or recorded: indicators need %d warmup bars "
                "but the market has only %d. Every metric will be empty. "
                "Shorten the strategy's lookback, or widen the date range.",
                self.record_start, n_bars,
            )

        leftover = {sym: amt for sym, amt in self.deferred.items() if amt}
        if leftover:
            logger.warning(
                "Run ended with order(s) still deferred and never filled: %s. "
                "Each product had no tradable session after its signal fired -- "
                "these lots are absent from both the trade log and the equity curve.",
                leftover,
            )

        if self.stranded_rolls:
            by_symbol: Dict[str, int] = {}
            for r in self.stranded_rolls:
                by_symbol[r['symbol']] = by_symbol.get(r['symbol'], 0) + 1
            logger.warning(
                "%d roll(s) had to exit a contract at its carried mark because it had "
                "stopped printing (%s). Those exits are at prices that were never "
                "traded, so the P&L across them is an estimate. Usually this means the "
                "product's `main_months` in datafeed/products.py no longer match where "
                "the liquidity is, and the calendar is holding contracts to the end of "
                "their life -- check them against the cached open interest.",
                len(self.stranded_rolls),
                ', '.join(f'{sym} x{n}' for sym, n in sorted(by_symbol.items())),
            )

        if self.warmup_skips:
            worst = max(self.warmup_skips.values(), key=lambda r: r['n_orders'])
            logger.warning(
                "%d order(s) across %d product(s) were dropped because the product's "
                "own indicators were not valid yet (%s). The strategy signalled them "
                "and never learned they went nowhere -- guard each symbol with "
                "`ctx.can_trade(sym)` to see this coming. Worst: %s, %d order(s) over "
                "bars %d-%d, tradable from bar %d.",
                sum(r['n_orders'] for r in self.warmup_skips.values()),
                len(self.warmup_skips),
                ', '.join(f"{r['symbol']} x{r['n_orders']}"
                          for r in sorted(self.warmup_skips.values(), key=lambda r: r['symbol'])),
                worst['symbol'], worst['n_orders'], worst['first_bar'],
                worst['last_bar'], worst['ready_at'],
            )

        if self.rejections:
            by_symbol: Dict[str, int] = {}
            for r in self.rejections:
                by_symbol[r['symbol']] = by_symbol.get(r['symbol'], 0) + 1
            worst = max(self.rejections, key=lambda r: r['margin_required'] - r['available'])
            logger.warning(
                "%d order(s) rejected for insufficient margin (%s). The account "
                "could not fund them, so the strategy traded a smaller book than "
                "it asked for -- the metrics below describe what was affordable, "
                "not what was signalled. Worst shortfall: %s on %s needed %s "
                "margin against %s available. Raise --cash or trade fewer "
                "products to run the strategy as written.",
                len(self.rejections),
                ', '.join(f'{sym} x{n}' for sym, n in sorted(by_symbol.items())),
                worst['contract'], worst['date'],
                f"{worst['margin_required']:,.0f}", f"{worst['available']:,.0f}",
            )

        if self.limit_blocks:
            by_symbol: Dict[str, int] = {}
            for r in self.limit_blocks:
                by_symbol[r['symbol']] = by_symbol.get(r['symbol'], 0) + 1
            logger.warning(
                "%d order/exit/roll event(s) were blocked by a limit-up/down lock (%s; "
                "limit_lock_pct=%.2f%%).",
                len(self.limit_blocks),
                ', '.join(f'{sym} x{n}' for sym, n in sorted(by_symbol.items())),
                self.limit_lock_pct * 100.0,
            )

        if self.liquidity_skips:
            by_symbol: Dict[str, int] = {}
            for r in self.liquidity_skips:
                by_symbol[r['symbol']] = by_symbol.get(r['symbol'], 0) + 1
            logger.warning(
                "%d non-reducing order(s) were skipped because contract volume fell "
                "below min_volume=%g (%s).",
                len(self.liquidity_skips),
                self.min_volume,
                ', '.join(f'{sym} x{n}' for sym, n in sorted(by_symbol.items())),
            )

        if self.blown_up:
            traded = (self.blown_up_bar or 0) + 1
            final = (self.equity_records[-1]['equity'] if self.equity_records
                     else self.broker.valuation()[0])
            logger.warning(
                "BLOWN UP on %s (bar %d of %d): equity reached %s even after the "
                "forced liquidation, so the run stopped there and the remaining "
                "%d bar(s) were never traded. Every metric below covers only the "
                "run up to the failure.",
                self.blown_up_date, traded, n_bars, f'{final:,.2f}', n_bars - traded,
            )
