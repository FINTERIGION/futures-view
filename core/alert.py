"""Last-bar snapshot of a strategy: pending action, contract, sizing, roll & brackets.

A backtest records fills. An alert needs the orders that have *not* filled
yet -- the SIGNAL-phase delta sitting in ``pending`` / ``deferred``, which
the next open will take -- plus whichever stop / take-profit is resting or
still only a rule, the position's lot count and estimated margin under the
configured reference capital, and any calendar/OI roll due on the next session.

The engine still has to walk every bar. There is no signal-only shortcut:
path-dependent strategies (a mean-reversion that keys off the live position,
capital-tiered small-account allocators, or a walk-forward meta-model) would
lie if we only evaluated the last close.
"""

from __future__ import annotations

import datetime as _dt
import math
from typing import Callable, Optional

import pandas as pd

from core.engine import Engine
from core.market import MarketData
from core.series import parse_feed_expiry
from datafeed.products import get_product, product_costs, roll_rule
from datafeed.roll_calendar import roll_date, target_expiry
from strategies.base import BarContext, SetupContext

# Default reference capital (CNY) used when a monitor or preview does not pass
# an explicit cash balance.
DEFAULT_ALERT_CASH = 100_000.0
# Kept as an alias for external callers that imported the previous constant.
ALERT_CASH = DEFAULT_ALERT_CASH
# Calendar days ahead of a contract's roll date to begin emitting an
# ``upcoming`` roll notice (covers multi-day Chinese market holidays).
UPCOMING_ROLL_DAYS = 5

OPERATIONS = (
    'flat', 'hold', 'open_long', 'open_short',
    'close', 'reverse', 'add', 'reduce',
)
HOLDINGS = ('flat', 'long', 'short')

__all__ = [
    'ALERT_CASH', 'DEFAULT_ALERT_CASH', 'HOLDINGS', 'OPERATIONS',
    'UPCOMING_ROLL_DAYS', 'classify_operation', 'run_alert_snapshot',
]


def classify_operation(position: int, pending: int) -> str:
    """Name the action implied by ``position`` plus a leftover SIGNAL delta.

    ``pending`` is the signed lots that will fill at the next open (engine
    ``pending`` plus any ``deferred`` still waiting on a live session). A
    zero delta is not an action: the account is either already in the
    market (``hold``) or out of it (``flat``).
    """
    if pending == 0:
        return 'hold' if position else 'flat'
    after = position + pending
    if position == 0:
        return 'open_long' if after > 0 else 'open_short'
    if after == 0:
        return 'close'
    if (position > 0) != (after > 0):
        return 'reverse'
    if abs(after) > abs(position):
        return 'add'
    return 'reduce'


def _as_date(np_date) -> _dt.date:
    return pd.Timestamp(np_date).date()


def _next_weekday(day: _dt.date) -> _dt.date:
    """Next Monday-Friday calendar day strictly after ``day``."""
    delta = 1
    if day.weekday() == 4:      # Friday -> Monday
        delta = 3
    elif day.weekday() == 5:    # Saturday -> Monday
        delta = 2
    return day + _dt.timedelta(days=delta)


def _find_or_format_contract(panel, sym: str, expiry: tuple[int, int], asof: _dt.date) -> str:
    """Return the existing feed name in ``panel.contracts`` matching ``expiry``,
    else synthesize the exchange-standard code (CZCE 3-digit ``SA601``; others
    4-digit ``RB2601``)."""
    if panel is not None:
        for code in panel.contracts:
            if parse_feed_expiry(code, asof) == expiry:
                return code
    try:
        is_czce = get_product(sym).get('exchange') == 'CZCE'
    except KeyError:
        is_czce = False
    if is_czce:
        return f'{sym}{expiry[0] % 10}{expiry[1]:02d}'
    return f'{sym}{expiry[0] % 100:02d}{expiry[1]:02d}'


def _pick_roll_target(
    panel,
    sym: str,
    ref_exp: tuple[int, int],
    cal_exp: tuple[int, int],
    rule: dict,
    last_i: Optional[int],
    asof: _dt.date,
) -> str:
    """Choose the target roll contract for a calendar-deadline roll.

    Under ``roll_mode='oi'``, mirrors ``build_oi_contract_map``'s hard deadline
    rule by selecting the highest-OI strictly later valid main contract printed
    on ``last_i`` (falling back to the calendar target when OI is unavailable).
    """
    if panel is not None and last_i is not None and getattr(panel, 'roll_mode', 'calendar') == 'oi':
        main_months = set(rule['main_months'])
        best_key = None
        best_code = None
        for code, cs in panel.contracts.items():
            exp = parse_feed_expiry(code, asof)
            if exp is None or exp[1] not in main_months or exp <= ref_exp or exp < cal_exp:
                continue
            row = cs.row_at(last_i)
            if row is None:
                continue
            oi = float(row[5])
            if not (math.isfinite(oi) and oi > 0):
                continue
            cand_key = (oi, -exp[0], -exp[1])
            if best_key is None or cand_key > best_key:
                best_key = cand_key
                best_code = code
        if best_code is not None:
            return best_code
    return _find_or_format_contract(panel, sym, cal_exp, asof)


def _detect_roll(
    engine: Engine,
    sym: str,
    last_i: Optional[int],
    asof: Optional[_dt.date],
    contract: str,
    position: int,
    pending: int,
) -> Optional[dict]:
    """Check whether ``sym``'s live or incoming exposure requires rolling on
    the next open (``status='due'``) or within ``UPCOMING_ROLL_DAYS``
    (``status='upcoming'``).
    """
    if last_i is None or asof is None or not contract:
        return None
    target_pos = position + pending
    if target_pos == 0:
        return None

    panel = engine.market.products.get(sym)
    if panel is None:
        return None

    held = engine._current_contract(sym)
    active_today = panel.active_contract(last_i)

    # 1. OI-driven causal roll already triggered by last_i's close -> rolls next open.
    oi_pending = getattr(panel, 'oi_roll_pending', None)
    if isinstance(oi_pending, dict) and oi_pending.get('to_contract'):
        from_c = held or contract
        to_c = str(oi_pending['to_contract'])
        if to_c != from_c:
            return {
                'status': 'due',
                'from_contract': from_c,
                'to_contract': to_c,
                'roll_date': _next_weekday(asof).isoformat(),
                'days_left': 0,
            }

    # 2. Deferred roll: held contract is already behind today's active contract.
    if held and active_today and held != active_today:
        return {
            'status': 'due',
            'from_contract': held,
            'to_contract': active_today,
            'roll_date': asof.isoformat(),
            'days_left': 0,
        }

    # 3. Calendar roll schedule check.
    try:
        rule = roll_rule(sym)
    except KeyError:
        return None

    ref_contract = held or contract
    ref_exp = parse_feed_expiry(ref_contract, asof)
    if ref_exp is None:
        return None

    due_date = roll_date(ref_exp, rule['lead_months']).date()
    next_bd = _next_weekday(asof)
    days_left = (due_date - asof).days

    if next_bd >= due_date:
        next_exp = target_expiry(next_bd, rule['main_months'], rule['lead_months'])
        if next_exp == ref_exp:
            return None
        to_contract = _pick_roll_target(panel, sym, ref_exp, next_exp, rule, last_i, asof)
        return {
            'status': 'due',
            'from_contract': ref_contract,
            'to_contract': to_contract,
            'roll_date': due_date.isoformat(),
            'days_left': max(0, days_left),
        }

    if held and 0 < days_left <= UPCOMING_ROLL_DAYS:
        next_exp = target_expiry(due_date, rule['main_months'], rule['lead_months'])
        if next_exp == ref_exp:
            return None
        to_contract = _pick_roll_target(panel, sym, ref_exp, next_exp, rule, last_i, asof)
        return {
            'status': 'upcoming',
            'from_contract': held,
            'to_contract': to_contract,
            'roll_date': due_date.isoformat(),
            'days_left': days_left,
        }

    return None


def _bracket_level(
    live: Optional[dict],
    spec: Optional[dict],
    *,
    operation: str,
    owner_entry: Optional[tuple] = None,
    base_price: Optional[float] = None,
    position: int = 0,
    sign: int = -1,
) -> dict:
    """Resolve the stop or take-profit that will apply after the last bar.

    Matches ``Engine._arm_brackets`` semantics so the snapshot reflects the
    final bar's ``on_bar`` updates rather than yesterday's stale resting order:
    - No active ``spec`` -> no bracket (even if ``live`` existed earlier).
    - Reversing into a new trade -> an old trade's bound ``price`` rule is
      spent (dropped at next open), a freshly set ``price`` applies directly,
      and a ``distance`` rule is returned unarmed ("next open ±d").
    - Opening from flat -> absolute ``price`` or unarmed ``distance``.
    - Holding / adding / reducing -> ``spec['price']`` overrides any stale
      ``live['price']``; a ``distance`` rule uses ``live['price']`` when its
      distance is unchanged, else re-resolves off the current position anchor.
    """
    if not spec:
        return {'price': None, 'distance': None}

    if operation == 'reverse':
        if 'price' in spec:
            if owner_entry is not None and owner_entry[0] is spec:
                return {'price': None, 'distance': None}
            return {'price': float(spec['price']), 'distance': None}
        if 'distance' in spec:
            return {'price': None, 'distance': float(spec['distance'])}
        return {'price': None, 'distance': None}

    if operation in ('open_long', 'open_short'):
        if 'price' in spec:
            return {'price': float(spec['price']), 'distance': None}
        if 'distance' in spec:
            return {'price': None, 'distance': float(spec['distance'])}
        return {'price': None, 'distance': None}

    # hold / add / reduce on an existing position
    if 'price' in spec:
        return {'price': float(spec['price']), 'distance': None}
    if 'distance' in spec:
        dist = float(spec['distance'])
        if live and live.get('price') is not None:
            anchor = live.get('anchor')
            if isinstance(anchor, tuple) and len(anchor) == 4 and anchor[3] == dist:
                return {'price': float(live['price']), 'distance': None}
        if base_price is not None and position != 0:
            offset = sign * dist
            price = base_price + offset if position > 0 else base_price - offset
            return {'price': float(price), 'distance': None}
        return {'price': None, 'distance': dist}
    return {'price': None, 'distance': None}


def _trading_contract(engine: Engine, sym: str, last_i: Optional[int]) -> str:
    """The contract a fill would land on: the held leg, else the calendar main."""
    held = engine._current_contract(sym)
    if held:
        return held
    if last_i is None:
        return ''
    panel = engine.market.products.get(sym)
    if panel is None:
        return ''
    return panel.active_contract(last_i) or ''


def _holding_side(position: int) -> str:
    if position > 0:
        return 'long'
    if position < 0:
        return 'short'
    return 'flat'


def _held_position(engine: Engine, sym: str):
    held = engine._current_contract(sym)
    if not held:
        return None
    return engine.broker.positions.get((sym, held))


def _last_contract_price(
    engine: Engine, sym: str, contract: str, last_i: Optional[int], pos,
) -> Optional[float]:
    """Latest close of ``contract`` on ``last_i``, else the held leg's mark."""
    if last_i is not None and contract:
        row = engine._row_for(sym, contract, last_i)
        if row is not None:
            return float(row[3])  # open, high, low, close, settle, oi, volume
    if pos is not None:
        return float(pos.last_mark)
    return None


def _estimate_margin(sym: str, target_lots: int, ref_price: Optional[float]) -> Optional[float]:
    if target_lots == 0:
        return 0.0
    if ref_price is None or not (math.isfinite(ref_price) and ref_price > 0):
        return None
    try:
        costs = product_costs(sym)
    except KeyError:
        return None
    return round(abs(target_lots) * ref_price * costs['multiplier'] * costs['margin_rate'], 2)


def _snapshot_from_engine(engine: Engine, ref_cash: float) -> dict:
    if engine.market.n_bars == 0:
        last_i = None
        asof = None
    elif engine.blown_up and engine.blown_up_bar is not None:
        last_i = engine.blown_up_bar
        asof = _as_date(engine.market.dates[last_i])
    else:
        last_i = engine.market.n_bars - 1
        asof = _as_date(engine.market.dates[last_i])

    _, margin_used, _ = engine.broker.valuation()
    locked = round(float(ref_cash), 2)
    eff_available = round(float(ref_cash) - float(margin_used), 2)

    rows = []
    for sym in engine.symbols:
        position = engine.broker.net_position(sym)
        pending = engine.pending.get(sym, 0) + engine.deferred.get(sym, 0)
        target_lots = int(position + pending)
        operation = classify_operation(position, pending)
        has_exposure = target_lots != 0
        contract = _trading_contract(engine, sym, last_i)
        pos = _held_position(engine, sym)
        last_price = _last_contract_price(engine, sym, contract, last_i, pos)
        base_price = engine._distance_base(sym, contract) if (pos is not None and contract) else None
        roll_info = _detect_roll(engine, sym, last_i, asof, contract, position, pending)
        rows.append({
            'symbol': sym,
            'contract': contract,
            'holding': _holding_side(position),
            'held_lots': abs(int(position)),
            'delta_lots': int(pending),
            'target_lots': target_lots,
            'est_margin': _estimate_margin(sym, target_lots, last_price),
            'operation': operation,
            'entry_price': float(pos.avg_entry) if pos is not None else None,
            'last_price': last_price,
            'stop': (
                _bracket_level(
                    engine.live_stop.get(sym),
                    engine.stop_spec.get(sym),
                    operation=operation,
                    owner_entry=engine.stop_owner.get(sym),
                    base_price=base_price,
                    position=position,
                    sign=-1,
                )
                if has_exposure else {'price': None, 'distance': None}
            ),
            'take_profit': (
                _bracket_level(
                    engine.live_tp.get(sym),
                    engine.tp_spec.get(sym),
                    operation=operation,
                    owner_entry=engine.tp_owner.get(sym),
                    base_price=base_price,
                    position=position,
                    sign=+1,
                )
                if has_exposure else {'price': None, 'distance': None}
            ),
            'roll': roll_info,
        })
    roll_mode = next(
        (getattr(p, 'roll_mode', 'calendar') for p in engine.market.products.values()),
        'calendar',
    )
    projected_margin = round(
        sum(float(r['est_margin']) for r in rows if r.get('est_margin') is not None),
        2,
    )
    projected_available = round(float(ref_cash) - projected_margin, 2)
    return {
        'asof': asof.isoformat() if asof is not None else None,
        'blown_up': bool(engine.blown_up),
        'roll_mode': roll_mode,
        'ref_cash': locked,
        'equity': locked,
        'margin_used': round(float(margin_used), 2),
        'available': eff_available,
        'projected_margin': projected_margin,
        'projected_available': projected_available,
        'symbols': rows,
    }


def run_alert_snapshot(
    market: MarketData,
    strategy_cls: type,
    params: dict,
    *,
    cash: float = DEFAULT_ALERT_CASH,
    slippage: float = 0.0,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict:
    """Replay ``strategy_cls`` over ``market`` with sizing pinned to ``cash``
    (``compound=False``) and return the last-bar alert snapshot (suggested lots,
    locked capital, margin, available cash, brackets, and roll notices).
    """
    ref_cash = float(cash)
    if not math.isfinite(ref_cash) or ref_cash <= 0:
        raise ValueError(f'cash must be a finite number > 0, got {cash!r}')
    strategy = strategy_cls(**params)
    engine = Engine(
        market,
        strategy,
        initial_cash=ref_cash,
        slippage=float(slippage),
        compound=False,
    )
    res = engine.run_backtest(SetupContext, BarContext, cancel_check=cancel_check)
    if res.get('cancelled'):
        return {'cancelled': True}
    return _snapshot_from_engine(engine, ref_cash)
