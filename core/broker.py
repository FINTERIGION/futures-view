"""Cash, positions, margin, commission, and forced liquidation.

Equity/margin model (Capital limits in docs/backtest.md): margin is never deducted from
cash -- it is only checked as a capital-usage limit. Positions are tracked at
weighted-average cost; every fill that reduces or flips a position realizes
``(fill_price - avg_entry) × sign(position) × closed_qty × multiplier``
straight into cash, and commission is deducted from cash at fill time. That
makes

    equity = cash + Σ_positions (mark - avg_entry) × size × multiplier

self-consistent for both longs and shorts -- there is no separate margin term
riding on the equity curve the way there was with backtrader's
``getvalue()``/``getoperationcost()`` split (an 11-13% error in opposite
directions for longs vs. shorts).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as Date
from typing import Callable, Dict, List, Optional, Tuple

from datafeed.products import product_costs

from .types import Fill, Reason

SettleLookup = Callable[[str, str], Optional[float]]


@dataclass
class Position:
    symbol: str
    contract: str
    size: int          # signed lots
    avg_entry: float
    # Most recent price seen for this contract: today's settle once SETTLE has
    # run, and the fill price when one lands before that. Every fill updates
    # it, adds included -- ``valuation()`` is what the OPEN-phase margin check
    # reads, and it runs mid-bar, after some symbols have filled and before
    # today's settle exists. Leaving an add on yesterday's mark, as this used
    # to, sized the margin of every symbol behind it in the loop off a stale
    # price. Carried forward unchanged on a dark bar.
    last_mark: float
    # Intraday open tracking for Chinese futures close-today (平今) fee schedules:
    # lots opened on ``today_bar`` that are closed on the same bar pay the
    # product's ``close_today_rate`` / ``close_today_per_lot`` when declared.
    today_bar: int = -1
    today_opened: int = 0


class Broker:
    def __init__(self, initial_cash: float):
        self.cash = float(initial_cash)
        self.positions: Dict[Tuple[str, str], Position] = {}
        self.liquidation_count = 0

    # ------------------------------------------------------------------
    # Fills
    # ------------------------------------------------------------------

    def commission(
        self,
        symbol: str,
        lots: int,
        price: float,
        *,
        close_today_lots: int = 0,
    ) -> float:
        costs = product_costs(symbol)
        ct = max(0, min(int(lots), int(close_today_lots)))
        regular = int(lots) - ct
        if costs['commission_mode'] == 'per_lot':
            base = costs['commission_per_lot']
            ct_fee = costs.get('close_today_per_lot')
            ct_unit = base if ct_fee is None else ct_fee
            return regular * base + ct * ct_unit
        base_rate = costs['commission_rate']
        ct_rate = costs.get('close_today_rate')
        ct_r = base_rate if ct_rate is None else ct_rate
        notional_per_lot = price * costs['multiplier']
        return (regular * base_rate + ct * ct_r) * notional_per_lot

    @staticmethod
    def _close_today_lots(pos: Optional[Position], size: int, bar_index: Optional[int]) -> int:
        if bar_index is None or pos is None or pos.size == 0 or (size > 0) == (pos.size > 0):
            return 0
        if pos.today_bar != bar_index or pos.today_opened <= 0:
            return 0
        closing = min(abs(pos.size), abs(size))
        # Exchange default is FIFO: close overnight lots first, then same-bar (close-today) lots.
        overnight = max(0, abs(pos.size) - pos.today_opened)
        return max(0, closing - overnight)

    def fill(
        self,
        symbol: str,
        contract: str,
        size: int,
        price: float,
        bar_index: int,
        date: Date,
        reason: Reason = Reason.SIGNAL,
    ) -> Optional[Fill]:
        """Execute a fill of ``size`` signed lots at ``price``; returns the Fill."""
        if not size:
            return None
        lots = abs(size)
        key = (symbol, contract)
        pos = self.positions.get(key)
        ct_lots = self._close_today_lots(pos, size, bar_index)
        if pos is None or pos.size == 0 or (size > 0) == (pos.size > 0):
            close_comm = 0.0
            comm = self.commission(symbol, lots, price, close_today_lots=0)
        else:
            closing_lots = min(abs(pos.size), lots)
            opening_lots = lots - closing_lots
            close_comm = self.commission(symbol, closing_lots, price, close_today_lots=ct_lots)
            open_comm = (
                self.commission(symbol, opening_lots, price, close_today_lots=0)
                if opening_lots > 0 else 0.0
            )
            comm = close_comm + open_comm
        self.cash -= comm

        realized = 0.0
        if pos is None or pos.size == 0:
            self.positions[key] = Position(
                symbol, contract, size, price, price,
                today_bar=bar_index, today_opened=lots,
            )
        elif (size > 0) == (pos.size > 0):
            # Same-direction add: blend the cost basis (linear P&L makes a
            # weighted-average entry exact).
            qty_pos, qty_fill = abs(pos.size), abs(size)
            pos.avg_entry = (
                pos.avg_entry * qty_pos + price * qty_fill
            ) / (qty_pos + qty_fill)
            pos.size += size
            pos.last_mark = price
            if pos.today_bar == bar_index:
                pos.today_opened += lots
            else:
                pos.today_bar = bar_index
                pos.today_opened = lots
        else:
            # Reduce or flip: realize the closed portion into cash now.
            closing = min(abs(pos.size), abs(size))
            sign_pos = 1 if pos.size > 0 else -1
            realized = (price - pos.avg_entry) * sign_pos * closing * product_costs(symbol)['multiplier']
            self.cash += realized
            new_size = pos.size + size
            if new_size == 0:
                del self.positions[key]
            elif (new_size > 0) == (pos.size > 0):
                pos.size = new_size   # partial reduce; cost basis unchanged
                pos.last_mark = price
                if pos.today_bar == bar_index:
                    pos.today_opened = max(0, pos.today_opened - ct_lots)
                else:
                    pos.today_opened = 0
            else:
                pos.size = new_size   # flipped; leftover opens fresh
                pos.avg_entry = price
                pos.last_mark = price
                pos.today_bar = bar_index
                pos.today_opened = abs(new_size)

        return Fill(
            bar_index=bar_index, date=date, symbol=symbol, contract=contract,
            size=size, price=price, commission=comm, reason=reason,
            realized_pnl=realized, close_commission=close_comm,
        )

    # ------------------------------------------------------------------
    # Valuation
    # ------------------------------------------------------------------

    def net_position(self, symbol: str) -> int:
        return sum(p.size for (sym, _), p in self.positions.items() if sym == symbol)

    def mark_to_market(self, settle_lookup: SettleLookup) -> Tuple[float, float, float]:
        """Value the account at today's settle prices. Does not touch cash.

        ``settle_lookup(symbol, contract)`` returns today's settle price, or
        None if that contract had no print today (dark bar) -- in that case
        the position's last known mark carries forward, matching the ffill
        used for mark-to-market elsewhere in the data pipeline.
        """
        equity = self.cash
        margin_used = 0.0
        for (symbol, contract), pos in self.positions.items():
            price = settle_lookup(symbol, contract)
            if price is not None:
                pos.last_mark = price
            mark = pos.last_mark
            mult = product_costs(symbol)['multiplier']
            margin_rate = product_costs(symbol)['margin_rate']
            equity += (mark - pos.avg_entry) * pos.size * mult
            margin_used += abs(pos.size) * mark * mult * margin_rate
        return equity, margin_used, equity - margin_used

    def valuation(self) -> Tuple[float, float, float]:
        """``(equity, margin_used, available)`` at each position's carried mark.

        The same arithmetic as ``mark_to_market`` with no new prices to apply,
        so there is one valuation formula here rather than two that can drift
        apart. Safe to call mid-bar: it neither needs today's settle -- which
        does not exist yet at OPEN, where the margin check runs -- nor moves
        any position's mark.
        """
        return self.mark_to_market(lambda symbol, contract: None)

    def margin_for(self, symbol: str, size: int, price: float) -> float:
        """Initial margin on ``size`` lots of ``symbol`` marked at ``price``."""
        costs = product_costs(symbol)
        return abs(size) * price * costs['multiplier'] * costs['margin_rate']

    def can_afford(
        self,
        symbol: str,
        contract: str,
        size: int,
        price: float,
        *,
        bar_index: Optional[int] = None,
        reference_equity: Optional[float] = None,
    ) -> bool:
        """Whether filling ``size`` lots at ``price`` leaves the account solvent.

        Closing or reducing an existing position always passes so a hard
        rejection can never trap a position inside a margin call. Any order
        that opens, adds, or reverses must leave post-fill equity (adjusted
        for the fill's commission and any open-gap move since ``last_mark``)
        at or above the resulting margin requirement.

        Only strategy orders are put through this. A roll is the same exposure
        on a different contract and a forced liquidation is the remedy for
        insolvency, so neither is something the account can decline.
        """
        equity, margin_used, _ = self.valuation()
        pos = self.positions.get((symbol, contract))
        held = pos.size if pos is not None else 0
        after_size = held + size
        is_reducing = (
            held != 0
            and (held > 0) != (size > 0)
            and abs(after_size) < abs(held)
            and (after_size == 0 or (after_size > 0) == (held > 0))
        )
        if is_reducing:
            return True
        before = self.margin_for(symbol, held, pos.last_mark) if pos is not None else 0.0
        after = margin_used - before + self.margin_for(symbol, after_size, price)
        mult = product_costs(symbol)['multiplier']
        gap_pnl = (price - pos.last_mark) * held * mult if pos is not None else 0.0
        ct_lots = self._close_today_lots(pos, size, bar_index)
        comm = self.commission(symbol, abs(size), price, close_today_lots=ct_lots)
        if reference_equity is None:
            est_equity = equity + gap_pnl - comm
        else:
            # Align strictly with SETTLE pinned-equity solvency:
            # ``reference_equity + min(0.0, open_unrealized_pnl) - margin_used >= 0``.
            old_leg_unreal = (pos.last_mark - pos.avg_entry) * held * mult if pos is not None else 0.0
            other_unreal = (equity - self.cash) - old_leg_unreal
            if held != 0 and (held > 0) == (after_size > 0):
                new_leg_unreal = (price - pos.avg_entry) * held * mult
            else:
                new_leg_unreal = 0.0
            post_unreal = other_unreal + new_leg_unreal
            est_equity = float(reference_equity) + min(0.0, post_unreal) - comm
        return est_equity - after >= 0

    def _effective_available(self, reference_equity: Optional[float] = None) -> float:
        eq, mgn, avail = self.valuation()
        if reference_equity is None:
            return avail
        unreal = eq - self.cash
        return float(reference_equity) + min(0.0, unreal) - mgn

    def force_liquidate(
        self,
        bar_index: int,
        date: Date,
        price_for: Optional[Callable[[str, int, float], float]] = None,
        can_liquidate: Optional[Callable[[str, str, int], bool]] = None,
        *,
        stop_when_solvent: bool = False,
        reference_equity: Optional[float] = None,
    ) -> List[Fill]:
        """Flatten liquidatable positions at their last mark (call right
        after ``mark_to_market`` so ``last_mark`` reflects today's settle).
        One liquidation event.

        ``price_for(symbol, size, mark)`` turns each mark into the fill price.
        A forced liquidation is a market order like any other, so the engine
        passes its slippage here; the broker knows nothing about ticks. Left
        out, the fill lands exactly on the mark.

        ``can_liquidate(symbol, contract, size)``, when given, lets the engine
        skip legs that are limit-locked in the exit direction.

        When ``stop_when_solvent`` is True, legs are liquidated worst-unrealized-
        PnL first (tie-broken by largest margin released) and liquidation stops
        as soon as account available margin is restored to ``>= 0``.
        """
        items = list(self.positions.items())
        if stop_when_solvent and len(items) > 1:
            def _priority(item):
                (sym, _), pos = item
                mult = product_costs(sym)['multiplier']
                unreal = (pos.last_mark - pos.avg_entry) * pos.size * mult
                mgn = self.margin_for(sym, pos.size, pos.last_mark)
                return (unreal, -mgn)

            items.sort(key=_priority)

        fills = []
        for (symbol, contract), pos in items:
            if stop_when_solvent and self._effective_available(reference_equity) >= 0:
                break
            size = -pos.size
            if can_liquidate is not None and not can_liquidate(symbol, contract, size):
                continue
            price = pos.last_mark if price_for is None else price_for(symbol, size, pos.last_mark)
            f = self.fill(
                symbol, contract, size, price, bar_index, date,
                reason=Reason.LIQUIDATION,
            )
            if f is not None:
                fills.append(f)
        if fills:
            self.liquidation_count += 1
        return fills
