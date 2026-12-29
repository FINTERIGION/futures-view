import datetime

import pytest

from core.broker import Broker
from core.ledger import Ledger
from core.types import Reason

D = datetime.date(2024, 1, 1)


def _do(broker, ledger, symbol, contract, size, price, i, reason=Reason.SIGNAL):
    f = broker.fill(symbol, contract, size, price, i, D, reason=reason)
    if f:
        ledger.process_fill(f)
    return f


def test_roll_folds_into_one_logical_trade_both_legs_commissioned():
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 2, 100.0, 0)                              # open long 2
    _do(b, lg, 'SA', 'SA509', -2, 105.0, 1, reason=Reason.ROLL)          # roll: close old
    _do(b, lg, 'SA', 'SA601', 2, 105.0, 1, reason=Reason.ROLL)           # roll: open new
    _do(b, lg, 'SA', 'SA601', -2, 108.0, 2)                              # close

    assert len(lg.trades) == 1
    trade = lg.trades[0]
    assert trade['n_rolls'] == 1
    assert trade['contracts'] == 'SA509|SA601'
    # gross_pnl = roll-leg realize (105-100)*2*20=200 + final close (108-105)*2*20=120
    assert trade['gross_pnl'] == pytest.approx(320.0)
    # commission on all four legs: 2*100*20e-4 + 2*105*20e-4 + 2*105*20e-4 + 2*108*20e-4
    expected_comm = 2 * 100 * 20 * 1e-4 + 2 * 105 * 20 * 1e-4 + 2 * 105 * 20 * 1e-4 + 2 * 108 * 20 * 1e-4
    assert trade['commission'] == pytest.approx(expected_comm)
    # traded_notional sums all four executed legs: (100 + 105 + 105 + 108) * 2 * 20
    assert trade['traded_notional'] == pytest.approx((100 + 105 + 105 + 108) * 2 * 20)


def test_exit_reason_records_the_fill_that_flattened_the_trade():
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 2, 100.0, 0)
    _do(b, lg, 'SA', 'SA509', -2, 112.0, 1, reason=Reason.TAKE_PROFIT)

    assert lg.trades[0]['exit_reason'] == 'take_profit'


def test_exit_reason_ignores_a_scale_out_and_a_roll():
    # Only the fill that takes the position to flat names the exit: a partial
    # reduce partway through, and a roll's closing leg, must not.
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 4, 100.0, 0)
    _do(b, lg, 'SA', 'SA509', -2, 105.0, 1)                              # scale out half
    _do(b, lg, 'SA', 'SA509', -2, 106.0, 2, reason=Reason.ROLL)
    _do(b, lg, 'SA', 'SA601', 2, 106.0, 2, reason=Reason.ROLL)
    _do(b, lg, 'SA', 'SA601', -2, 90.0, 3, reason=Reason.STOP)           # flattens

    assert len(lg.trades) == 1
    assert lg.trades[0]['exit_reason'] == 'stop'


def test_exit_reason_for_a_trade_still_open_at_the_end_of_the_run():
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 2, 100.0, 0)
    b.mark_to_market(lambda s, c: 104.0)
    lg.finish(b, datetime.date(2024, 1, 5), last_bar=4)

    assert lg.trades[0]['open_at_end'] == 1
    assert lg.trades[0]['exit_reason'] == 'end_of_run'


def test_reversal_splits_into_close_and_open_legs():
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 2, 100.0, 0)      # open long 2
    _do(b, lg, 'SA', 'SA509', -4, 110.0, 1)     # one order: reverses to short 2

    assert len(lg.trades) == 1
    closed = lg.trades[0]
    assert closed['direction'] == 'long'
    assert closed['close_price'] == pytest.approx(110.0)
    assert closed['gross_pnl'] == pytest.approx((110 - 100) * 2 * 20)

    assert b.net_position('SA') == -2
    assert lg._open['SA']['direction'] == 'short'
    assert lg._open['SA']['entry_qty'] == 2


def test_reconciliation_sum_net_pnl_matches_equity_change():
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 2, 100.0, 0)
    _do(b, lg, 'SA', 'SA509', -2, 105.0, 1, reason=Reason.ROLL)
    _do(b, lg, 'SA', 'SA601', 2, 105.0, 1, reason=Reason.ROLL)
    _do(b, lg, 'SA', 'SA601', -4, 110.0, 2)
    _do(b, lg, 'SA', 'SA601', 2, 108.0, 3)

    equity, _, _ = b.mark_to_market(lambda s, c: 108.0)
    drift = lg.reconciliation_drift(equity, 100_000.0)
    assert abs(drift) < 1e-6


def test_finish_closes_still_open_position_at_last_mark():
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'CF', 'CF509', 3, 100.0, 0)
    b.mark_to_market(lambda s, c: 106.0)   # updates pos.last_mark
    lg.finish(b, datetime.date(2024, 1, 5))

    assert len(lg.trades) == 1
    trade = lg.trades[0]
    assert trade['open_at_end'] == 1
    assert trade['close_date'] == datetime.date(2024, 1, 5)
    assert trade['gross_pnl'] == pytest.approx((106 - 100) * 3 * 5)


def test_finish_books_every_leg_a_symbol_still_holds():
    """``finish`` used to finalize on the first contract it saw and pop the
    row, so a second leg's unrealized P&L never reached the trade log at all.

    ``Engine`` keeps a product on one leg, so this is a defensive case -- but
    it is the exact shape of failure the reconciliation invariant exists to
    catch, and dropping P&L is a worse way to report a broken invariant than
    booking it.
    """
    b = Broker(100_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 2, 100.0, 0)
    _do(b, lg, 'SA', 'SA601', 1, 110.0, 1)      # a second leg the engine should never create
    b.positions[('SA', 'SA509')].last_mark = 105.0
    b.positions[('SA', 'SA601')].last_mark = 115.0

    lg.finish(b, D, last_bar=2)

    assert len(lg.trades) == 1
    trade = lg.trades[0]
    assert trade['open_at_end'] == 1
    assert trade['contracts'] == 'SA509|SA601'
    # both legs marked: (105-100)*2*20 + (115-110)*1*20
    assert trade['gross_pnl'] == pytest.approx(200.0 + 100.0)
    equity, _, _ = b.valuation()
    assert abs(lg.reconciliation_drift(equity, 100_000.0)) < 1e-6


def test_same_direction_scale_in_does_not_book_add_as_partial_close():
    """Adding to an existing position in the same direction must accumulate
    into entry_qty/open_price and margin_used rather than being recorded as a
    closing leg (which inverted close_price and size)."""
    b = Broker(200_000.0)
    lg = Ledger()

    _do(b, lg, 'SA', 'SA509', 2, 100.0, 0)    # open long 2 @100
    _do(b, lg, 'SA', 'SA509', 3, 120.0, 1)    # scale in long +3 @120 -> 5 lots, avg 112
    _do(b, lg, 'SA', 'SA509', -5, 130.0, 2)   # close all 5 @130

    assert len(lg.trades) == 1
    trade = lg.trades[0]
    assert trade['direction'] == 'long'
    assert trade['size'] == 5
    assert trade['open_price'] == pytest.approx(112.0)
    assert trade['close_price'] == pytest.approx(130.0)
    # gross_pnl = (130 - 112) * 5 * 20 = 1800
    assert trade['gross_pnl'] == pytest.approx(1800.0)
    equity, _, _ = b.valuation()
    assert abs(lg.reconciliation_drift(equity, 200_000.0)) < 1e-6


def test_flip_commission_attribution_assigns_close_today_fee_to_closed_trade():
    """On a same-bar flip with asymmetric close-today fees, the closing fee belongs
    exclusively to the closed trade and the regular opening fee to the new trade."""
    from datafeed.products import PRODUCTS

    PRODUCTS['ZZ_FLIP'] = {
        'exchange': 'CZCE', 'name': 'FlipCT', 'name_zh': '反手平今', 'start_year': 2020,
        'multiplier': 10.0, 'tick_size': 1.0, 'margin_rate': 0.1,
        'commission_per_lot': 2.0, 'close_today_per_lot': 10.0,
    }
    try:
        b = Broker(100_000.0)
        lg = Ledger()
        _do(b, lg, 'ZZ_FLIP', 'ZZ2509', 1, 100.0, 0)    # open long 1 @regular 2.0
        _do(b, lg, 'ZZ_FLIP', 'ZZ2509', -2, 105.0, 0)   # same-bar flip: close 1 @10.0 + open short 1 @2.0

        assert len(lg.trades) == 1
        closed = lg.trades[0]
        assert closed['commission'] == pytest.approx(2.0 + 10.0)
        assert lg._open['ZZ_FLIP']['commission'] == pytest.approx(2.0)

        lg.finish(b, D, last_bar=0)
        assert len(lg.trades) == 2
        assert lg.trades[1]['commission'] == pytest.approx(2.0)
        equity, _, _ = b.valuation()
        assert abs(lg.reconciliation_drift(equity, 100_000.0)) < 1e-6
    finally:
        PRODUCTS.pop('ZZ_FLIP', None)

