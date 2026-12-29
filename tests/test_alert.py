"""Last-bar alert snapshot: pending action, contract, capital sizing, roll & brackets."""

from __future__ import annotations

import numpy as np
import pytest

from core.alert import DEFAULT_ALERT_CASH, classify_operation, run_alert_snapshot
from strategies.base import Strategy
from strategies.double_ma import DoubleMaStrategy
from tests.conftest import build_market, build_panel


def _flat_market(n_bars, price=100.0, symbol='SA', contract='SA509', start='2024-01-01'):
    close = np.full(n_bars, price, dtype='float64')
    return _price_market(close, symbol=symbol, contract=contract, start=start)


def _price_market(closes, symbol='SA', contract='SA509', start='2024-01-01'):
    close = np.asarray(closes, dtype='float64')
    n = len(close)
    contracts = {
        contract: {
            i: (close[i], close[i] + 1, close[i] - 1, close[i], close[i], 1.0, 1.0)
            for i in range(n)
        },
    }
    panel = build_panel(
        symbol, n,
        weighted={
            'open': close, 'high': close + 1.0, 'low': close - 1.0,
            'close': close, 'settle': close,
            'oi': np.ones(n), 'volume': np.ones(n),
            'session': np.ones(n),
        },
        contracts=contracts,
        contract_by_bar=[contract] * n,
    )
    return build_market({symbol: panel}, n, start=start)


def _row(snap, symbol='SA'):
    return next(r for r in snap['symbols'] if r['symbol'] == symbol)


def _assert_capital_fields(snap, expected_cash=DEFAULT_ALERT_CASH):
    assert snap['ref_cash'] == pytest.approx(expected_cash)
    assert isinstance(snap['equity'], (int, float))
    assert isinstance(snap['margin_used'], (int, float))
    assert isinstance(snap['available'], (int, float))
    for row in snap['symbols']:
        assert isinstance(row['held_lots'], int) and row['held_lots'] >= 0
        assert isinstance(row['delta_lots'], int)
        assert isinstance(row['target_lots'], int)
        assert 'est_margin' in row
        assert 'roll' in row


class _TargetStrategy(Strategy):
    """``{bar_index: lots}`` via ``set_target``. Missing bars hold whatever is live."""

    def __init__(self, script, **kwargs):
        super().__init__(**kwargs)
        self.script = script

    def setup(self, ctx):
        pass

    def on_bar(self, ctx):
        target = self.script.get(ctx.i)
        if target is not None:
            ctx.set_target('SA', target)


class _StopDistanceStrategy(Strategy):
    def setup(self, ctx):
        pass

    def on_bar(self, ctx):
        for sym in ctx.symbols:
            if not ctx.can_trade(sym):
                continue
            ctx.set_target(sym, 1)
            ctx.set_stop(sym, distance=5.0)
            ctx.set_take_profit(sym, distance=10.0)


@pytest.mark.parametrize('position, pending, want', [
    (0, 0, 'flat'),
    (1, 0, 'hold'),
    (-2, 0, 'hold'),
    (0, 1, 'open_long'),
    (0, -3, 'open_short'),
    (2, -2, 'close'),
    (-1, 1, 'close'),
    (1, -2, 'reverse'),
    (-2, 3, 'reverse'),
    (1, 1, 'add'),
    (-1, -2, 'add'),
    (3, -1, 'reduce'),
    (-4, 2, 'reduce'),
])
def test_classify_operation(position, pending, want):
    assert classify_operation(position, pending) == want


def test_double_ma_first_signal_on_an_uptrend_is_open_long():
    # slow=5 is valid from bar 4. Five rising closes make the fast SMA sit
    # above the slow one on that first tradable bar, with no prior fill.
    closes = [10.0, 11.0, 12.0, 13.0, 14.0]
    snap = run_alert_snapshot(
        _price_market(closes), DoubleMaStrategy,
        {'fast_period': 3, 'slow_period': 5},
    )
    row = _row(snap)
    assert row['operation'] == 'open_long'
    assert row['holding'] == 'flat'
    assert row['entry_price'] is None
    assert row['last_price'] == pytest.approx(14.0)
    assert row['contract'] == 'SA509'
    assert snap['asof'] == '2024-01-05'
    assert snap['blown_up'] is False
    assert row['held_lots'] == 0
    assert row['delta_lots'] > 0
    assert row['target_lots'] == row['delta_lots']
    assert row['est_margin'] > 0
    _assert_capital_fields(snap)


def test_double_ma_stays_hold_after_the_uptrend_is_already_on():
    closes = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0]
    snap = run_alert_snapshot(
        _price_market(closes), DoubleMaStrategy,
        {'fast_period': 3, 'slow_period': 5},
    )
    row = _row(snap)
    assert row['operation'] == 'hold'
    assert row['holding'] == 'long'
    assert row['entry_price'] == pytest.approx(15.0)
    assert row['last_price'] == pytest.approx(17.0)
    assert row['held_lots'] > 0
    assert row['delta_lots'] == 0
    assert row['target_lots'] == row['held_lots']
    _assert_capital_fields(snap)


def test_double_ma_first_signal_on_a_downtrend_is_open_short():
    closes = [20.0, 19.0, 18.0, 17.0, 16.0]
    snap = run_alert_snapshot(
        _price_market(closes), DoubleMaStrategy,
        {'fast_period': 3, 'slow_period': 5},
    )
    row = _row(snap)
    assert row['operation'] == 'open_short'
    assert row['holding'] == 'flat'
    assert row['entry_price'] is None
    assert row['last_price'] == pytest.approx(16.0)
    assert row['delta_lots'] < 0
    assert row['target_lots'] == row['delta_lots']
    _assert_capital_fields(snap)


def test_double_ma_cross_to_the_other_side_is_a_reverse():
    # Flat, then a last-bar spike: the always-in-market strategy is short
    # through the warmup (fast is not strictly above slow) and flips long
    # on the spike, which is one reverse order, not a flat-then-open.
    closes = [100.0] * 8 + [200.0]
    snap = run_alert_snapshot(
        _price_market(closes), DoubleMaStrategy,
        {'fast_period': 3, 'slow_period': 5},
    )
    row = _row(snap)
    assert row['operation'] == 'reverse'
    assert row['holding'] == 'short'
    assert row['entry_price'] == pytest.approx(100.0)
    assert row['last_price'] == pytest.approx(200.0)
    assert row['held_lots'] > 0
    assert row['delta_lots'] > row['held_lots']
    assert row['target_lots'] > 0
    _assert_capital_fields(snap)


def test_scripted_close_and_add_and_reduce():
    # Two bars: bar 0 opens the position, bar 1's SIGNAL is the leftover pending.
    market = _flat_market(2)

    closed = run_alert_snapshot(market, _TargetStrategy, {'script': {0: 1, 1: 0}})
    assert _row(closed)['operation'] == 'close'

    added = run_alert_snapshot(market, _TargetStrategy, {'script': {0: 1, 1: 2}})
    assert _row(added)['operation'] == 'add'

    reduced = run_alert_snapshot(market, _TargetStrategy, {'script': {0: 2, 1: 1}})
    assert _row(reduced)['operation'] == 'reduce'


def test_new_entry_reports_stop_distance_not_a_price():
    # One bar: SIGNAL queues the open, the stop has not armed against a fill.
    snap = run_alert_snapshot(_flat_market(1), _StopDistanceStrategy, {})
    row = _row(snap)
    assert row['operation'] == 'open_long'
    assert row['stop'] == {'price': None, 'distance': 5.0}
    assert row['take_profit'] == {'price': None, 'distance': 10.0}
    _assert_capital_fields(snap)


def test_resting_bracket_is_an_absolute_price_once_the_entry_has_filled():
    # Bar 0 signals; bar 1 OPEN fills at 100 and arms distance-5 / distance-10.
    snap = run_alert_snapshot(_flat_market(2), _StopDistanceStrategy, {})
    row = _row(snap)
    assert row['operation'] == 'hold'
    assert row['stop']['price'] == pytest.approx(95.0)
    assert row['stop']['distance'] is None
    assert row['take_profit']['price'] == pytest.approx(110.0)
    assert row['take_profit']['distance'] is None
    _assert_capital_fields(snap)


def test_empty_strategy_is_flat_with_the_calendar_contract():
    class _Idle(Strategy):
        def setup(self, ctx):
            pass

        def on_bar(self, ctx):
            pass

    snap = run_alert_snapshot(_flat_market(4, contract='SAC1'), _Idle, {})
    row = _row(snap)
    assert row['operation'] == 'flat'
    assert row['holding'] == 'flat'
    assert row['entry_price'] is None
    assert row['last_price'] == pytest.approx(100.0)
    assert row['contract'] == 'SAC1'
    assert row['stop'] == {'price': None, 'distance': None}
    assert row['take_profit'] == {'price': None, 'distance': None}
    assert row['held_lots'] == 0
    assert row['delta_lots'] == 0
    assert row['target_lots'] == 0
    assert row['est_margin'] == 0.0
    _assert_capital_fields(snap)


def test_flat_or_closing_after_a_prior_trade_does_not_leak_sticky_distance_specs():
    """A distance spec stays in ``engine.stop_spec`` across trades so the
    strategy does not have to re-declare it on every entry. Once the position
    is flat (or queued to close at the next open), the alert snapshot must not
    report that dormant rule as an active ``next open ±d`` bracket."""
    class _EnterThenExit(Strategy):
        def __init__(self, exit_bar, **kwargs):
            super().__init__(**kwargs)
            self.exit_bar = exit_bar

        def setup(self, ctx):
            pass

        def on_bar(self, ctx):
            if ctx.i == 0:
                ctx.set_target('SA', 1)
                ctx.set_stop('SA', distance=5.0)
                ctx.set_take_profit('SA', distance=10.0)
            elif ctx.i == self.exit_bar:
                ctx.set_target('SA', 0)

    # Bar 1 queues the close (operation == 'close'); Bar 2 has already filled it (operation == 'flat').
    closing = _row(run_alert_snapshot(_flat_market(2), _EnterThenExit, {'exit_bar': 1}))
    assert closing['operation'] == 'close'
    assert closing['stop'] == {'price': None, 'distance': None}
    assert closing['take_profit'] == {'price': None, 'distance': None}

    flat_after = _row(run_alert_snapshot(_flat_market(3), _EnterThenExit, {'exit_bar': 1}))
    assert flat_after['operation'] == 'flat'
    assert flat_after['stop'] == {'price': None, 'distance': None}
    assert flat_after['take_profit'] == {'price': None, 'distance': None}


def test_last_bar_trailing_stop_update_and_cancel_are_reflected_in_snapshot():
    class _Trailing(Strategy):
        def __init__(self, mode, **kwargs):
            super().__init__(**kwargs)
            self.mode = mode

        def setup(self, ctx):
            pass

        def on_bar(self, ctx):
            if ctx.i == 0:
                ctx.set_target('SA', 1)
                ctx.set_stop('SA', price=92.0)
            elif ctx.i == 1:
                if self.mode == 'trail':
                    ctx.set_stop('SA', price=97.5)
                elif self.mode == 'cancel':
                    ctx.cancel_stop('SA')
                elif self.mode == 'reverse':
                    ctx.set_target('SA', -1)

    trailed = _row(run_alert_snapshot(_flat_market(2), _Trailing, {'mode': 'trail'}))
    assert trailed['operation'] == 'hold'
    assert trailed['stop'] == {'price': pytest.approx(97.5), 'distance': None}

    cancelled = _row(run_alert_snapshot(_flat_market(2), _Trailing, {'mode': 'cancel'}))
    assert cancelled['operation'] == 'hold'
    assert cancelled['stop'] == {'price': None, 'distance': None}

    reversed_row = _row(run_alert_snapshot(_flat_market(2), _Trailing, {'mode': 'reverse'}))
    assert reversed_row['operation'] == 'reverse'
    assert reversed_row['stop'] == {'price': None, 'distance': None}


def test_custom_cash_scales_risk_sized_lots_and_validates_positive():
    class _EquitySizer(Strategy):
        def setup(self, ctx):
            pass

        def on_bar(self, ctx):
            # Target 1 lot per 100k equity.
            lots = max(1, int(ctx.equity // 100_000))
            ctx.set_target('SA', lots)

    small = run_alert_snapshot(_flat_market(1, price=1500.0), _EquitySizer, {}, cash=100_000.0)
    big = run_alert_snapshot(_flat_market(1, price=1500.0), _EquitySizer, {}, cash=500_000.0)

    assert small['ref_cash'] == pytest.approx(100_000.0)
    assert big['ref_cash'] == pytest.approx(500_000.0)
    assert _row(small)['delta_lots'] == 1
    assert _row(small)['target_lots'] == 1
    assert _row(big)['delta_lots'] == 5
    assert _row(big)['target_lots'] == 5
    assert _row(big)['est_margin'] == pytest.approx(_row(small)['est_margin'] * 5, rel=1e-4)

    with pytest.raises(ValueError, match='cash'):
        run_alert_snapshot(_flat_market(1), _EquitySizer, {}, cash=0)
    with pytest.raises(ValueError, match='cash'):
        run_alert_snapshot(_flat_market(1), _EquitySizer, {}, cash=float('nan'))


def test_roll_notices_for_due_upcoming_deferred_oi_and_closing():
    # SA has main_months=[1, 5, 9], lead_months=1 -> SA509 rolls on 2025-08-01 to SA601.
    # 1) Last bar is 2025-07-31 (Thursday) -> next weekday 2025-08-01 >= roll_date -> status='due'.
    due_mkt = _flat_market(2, price=1500.0, symbol='SA', contract='SA509', start='2025-07-30')
    due_snap = run_alert_snapshot(due_mkt, _TargetStrategy, {'script': {0: 1}})
    due_row = _row(due_snap)
    assert due_row['operation'] == 'hold'
    assert due_row['roll'] == {
        'status': 'due',
        'from_contract': 'SA509',
        'to_contract': 'SA601',
        'roll_date': '2025-08-01',
        'days_left': 1,
    }

    # 2) Last bar is 2025-07-28 (Monday) -> 4 calendar days left (<= 5) -> status='upcoming'.
    up_mkt = _flat_market(2, price=1500.0, symbol='SA', contract='SA509', start='2025-07-27')
    up_snap = run_alert_snapshot(up_mkt, _TargetStrategy, {'script': {0: 1}})
    up_row = _row(up_snap)
    assert up_row['roll'] == {
        'status': 'upcoming',
        'from_contract': 'SA509',
        'to_contract': 'SA601',
        'roll_date': '2025-08-01',
        'days_left': 4,
    }

    # 3) Closing on the last bar suppresses roll reminders because target exposure is 0.
    close_snap = run_alert_snapshot(due_mkt, _TargetStrategy, {'script': {0: 1, 1: 0}})
    assert _row(close_snap)['operation'] == 'close'
    assert _row(close_snap)['roll'] is None

    # 4) Deferred roll: bar 0 signals, bar 1 fills SA509, bar 2 switches contract_by_bar to SA601 without a bar-2 print.
    contracts = {
        'SA509': {
            0: (1500.0, 1505.0, 1495.0, 1500.0, 1500.0, 100.0, 100.0),
            1: (1500.0, 1505.0, 1495.0, 1500.0, 1500.0, 100.0, 100.0),
            2: (1500.0, 1505.0, 1495.0, 1500.0, 1500.0, 100.0, 100.0),
        },
        # SA601 missing on bar 2 forces the engine to defer the roll.
        'SA601': {
            0: (1520.0, 1525.0, 1515.0, 1520.0, 1520.0, 100.0, 100.0),
        },
    }
    panel = build_panel(
        'SA', 3,
        weighted={
            'open': [1500.0] * 3, 'high': [1505.0] * 3, 'low': [1495.0] * 3,
            'close': [1500.0] * 3, 'settle': [1500.0] * 3,
            'oi': [100.0] * 3, 'volume': [100.0] * 3, 'session': [1.0] * 3,
        },
        contracts=contracts,
        contract_by_bar=['SA509', 'SA509', 'SA601'],
    )
    def_mkt = build_market({'SA': panel}, 3, start='2025-06-10')
    def_snap = run_alert_snapshot(def_mkt, _TargetStrategy, {'script': {0: 1}})
    assert _row(def_snap)['roll'] == {
        'status': 'due',
        'from_contract': 'SA509',
        'to_contract': 'SA601',
        'roll_date': '2025-06-12',
        'days_left': 0,
    }

    # 5) OI-driven causal roll triggered at final bar's close -> status='due' for next open.
    oi_mkt = _flat_market(2, price=1500.0, symbol='SA', contract='SA509', start='2025-06-10')
    oi_mkt.products['SA'].roll_mode = 'oi'
    oi_mkt.products['SA'].oi_roll_pending = {'from_contract': 'SA509', 'to_contract': 'SA601'}
    oi_snap = run_alert_snapshot(oi_mkt, _TargetStrategy, {'script': {0: 1}})
    assert oi_snap['roll_mode'] == 'oi'
    assert _row(oi_snap)['roll'] == {
        'status': 'due',
        'from_contract': 'SA509',
        'to_contract': 'SA601',
        'roll_date': '2025-06-12',
        'days_left': 0,
    }

    # 6) Hard calendar deadline under roll_mode='oi' picks the highest-OI later valid main contract.
    oi_deadline_contracts = {
        'SA509': {
            0: (1500.0, 1505.0, 1495.0, 1500.0, 1500.0, 500.0, 100.0),
            1: (1500.0, 1505.0, 1495.0, 1500.0, 1500.0, 500.0, 100.0),
        },
        'SA601': {
            0: (1510.0, 1515.0, 1505.0, 1510.0, 1510.0, 120.0, 50.0),
            1: (1510.0, 1515.0, 1505.0, 1510.0, 1510.0, 120.0, 50.0),
        },
        'SA605': {
            0: (1520.0, 1525.0, 1515.0, 1520.0, 1520.0, 900.0, 200.0),
            1: (1520.0, 1525.0, 1515.0, 1520.0, 1520.0, 900.0, 200.0),
        },
    }
    oi_deadline_panel = build_panel(
        'SA', 2,
        weighted={
            'open': [1500.0] * 2, 'high': [1505.0] * 2, 'low': [1495.0] * 2,
            'close': [1500.0] * 2, 'settle': [1500.0] * 2,
            'oi': [1000.0] * 2, 'volume': [200.0] * 2, 'session': [1.0] * 2,
        },
        contracts=oi_deadline_contracts,
        contract_by_bar=['SA509', 'SA509'],
    )
    oi_deadline_panel.roll_mode = 'oi'
    oi_deadline_mkt = build_market({'SA': oi_deadline_panel}, 2, start='2025-07-30')
    oi_deadline_snap = run_alert_snapshot(oi_deadline_mkt, _TargetStrategy, {'script': {0: 1}})
    assert oi_deadline_snap['roll_mode'] == 'oi'
    assert _row(oi_deadline_snap)['roll'] == {
        'status': 'due',
        'from_contract': 'SA509',
        'to_contract': 'SA605',
        'roll_date': '2025-08-01',
        'days_left': 1,
    }


def test_alert_snapshot_locks_reference_cash_regardless_of_historical_pnl():
    """Signal monitor snapshots always lock sizing, reported equity, and available
    margin to ref_cash (compound=False) even after a huge historical gain."""
    # SA mult=20 -> +1 lot from 1000 to 6000 earns +100,000 realized profit.
    mkt = _price_market([1000.0, 1000.0, 6000.0, 6000.0], symbol='SA', contract='SA509')

    class _WinThenSize(Strategy):
        def setup(self, ctx):
            pass

        def on_bar(self, ctx):
            if ctx.i == 0:
                ctx.set_target('SA', 1)
            elif ctx.i == 1:
                ctx.set_target('SA', 0)
            elif ctx.i == 3:
                # 1 lot per 50k of ctx.equity.
                ctx.set_target('SA', max(1, int(ctx.equity // 50_000)))

    snap = run_alert_snapshot(mkt, _WinThenSize, {}, cash=50_000.0)
    assert 'pin_live_equity' not in snap
    assert 'live_equity' not in snap
    assert snap['ref_cash'] == pytest.approx(50_000.0)
    assert snap['equity'] == pytest.approx(50_000.0)
    assert snap['available'] == pytest.approx(50_000.0 - snap['margin_used'])
    assert snap['projected_margin'] == pytest.approx(_row(snap)['est_margin'])
    assert snap['projected_available'] == pytest.approx(50_000.0 - snap['projected_margin'])
    assert _row(snap)['delta_lots'] == 1
    assert _row(snap)['target_lots'] == 1



