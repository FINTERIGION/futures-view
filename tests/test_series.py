"""Tests for core.series, ProductPanel derived helpers, BarContext execution
accessors, and DataManager ``main_adj`` back-adjusted series."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from core.engine import Engine
from core.series import adjusted_ohlc, parse_feed_expiry, term_structure_carry
from datafeed.data_manager import DataManager, normalize_series_name
from strategies.base import BarContext, SetupContext, Strategy
from tests.conftest import build_market, build_panel


def _two_contract_panel(n_bars=6, roll_at=3):
    """SA505 prints bars 0..roll_at (100 -> 102 -> 104 -> 106),
    SA509 prints bars roll_at-1..n-1 with a +50 basis jump (154 -> 157.08 -> ...)."""
    old = {}
    for i in range(roll_at + 1):
        c = 100.0 * (1.02 ** i)
        old[i] = (c * 0.99, c * 1.01, c * 0.98, c, c, 5000.0, 1000.0)
    new = {}
    for i in range(roll_at - 1, n_bars):
        # 2% daily rise on SA509 as well, offset by +50% level
        c = 150.0 * (1.02 ** i)
        new[i] = (c * 0.99, c * 1.01, c * 0.98, c, c, 8000.0, 2000.0)
    cbb = ['SA505'] * roll_at + ['SA509'] * (n_bars - roll_at)
    return build_panel(
        'SA', n_bars,
        weighted={'session': [1.0] * n_bars, 'close': [100.0] * n_bars},
        contracts={'SA505': old, 'SA509': new},
        contract_by_bar=cbb,
    )


def test_adjusted_ohlc_removes_roll_gap_and_is_strictly_causal():
    panel_full = _two_contract_panel(n_bars=6, roll_at=3)
    panel_short = _two_contract_panel(n_bars=4, roll_at=3)

    adj_full = adjusted_ohlc(panel_full, anchor='first')
    adj_short = adjusted_ohlc(panel_short, anchor='first')

    # Forward-anchored: appending bars 4..5 must leave bars 0..3 bit-for-bit identical.
    for key in ('open', 'high', 'low', 'close', 'settle', 'scale', 'real_close'):
        np.testing.assert_allclose(adj_full[key][:4], adj_short[key][:4], rtol=1e-12, atol=1e-12)

    # Every daily close-to-close return (including the roll day bar 2 -> bar 3) is exactly +2%.
    rets = adj_full['close'][1:] / adj_full['close'][:-1] - 1.0
    np.testing.assert_allclose(rets, 0.02, rtol=1e-12)
    assert adj_full['close'][0] == pytest.approx(100.0)

    # Backward-anchored: rightmost close equals live contract close, same returns.
    adj_last = adjusted_ohlc(panel_full, anchor='last')
    assert adj_last['close'][-1] == pytest.approx(adj_full['real_close'][-1])
    np.testing.assert_allclose(
        adj_last['close'][1:] / adj_last['close'][:-1],
        adj_full['close'][1:] / adj_full['close'][:-1],
        rtol=1e-12,
    )


def test_term_structure_carry_picks_highest_oi_deferred_contract_and_handles_decade_codes():
    assert parse_feed_expiry('SR601_202601', np.datetime64('2025-09-01')) == (2026, 1)
    assert parse_feed_expiry('RB2605', np.datetime64('2025-11-01')) == (2026, 5)

    dates = np.array([np.datetime64('2025-02-10'), np.datetime64('2025-02-11')], dtype='datetime64[D]')
    contracts = {
        'SA505': {0: (100, 101, 99, 100.0, 100.0, 5000.0, 100.0),
                  1: (100, 101, 99, 100.0, 100.0, 5000.0, 100.0)},
        'SA507': {0: (95, 96, 94, 95.0, 95.0, 200.0, 10.0),
                  1: (95, 96, 94, 95.0, 95.0, 200.0, 10.0)},
        'SA509': {0: (90, 91, 89, 90.0, 90.0, 3000.0, 80.0),
                  1: (110, 111, 109, 110.0, 110.0, 3000.0, 80.0)},
    }
    panel = build_panel('SA', 2, contracts=contracts, contract_by_bar=['SA505', 'SA505'])
    carry = term_structure_carry(panel, dates)

    # SA509 has higher OI than SA507 and is 4 months after SA505 -> log(near/far) * (12 / 4).
    assert carry[0] == pytest.approx(math.log(100.0 / 90.0) * 3.0)
    assert carry[1] == pytest.approx(math.log(100.0 / 110.0) * 3.0)


def test_panel_cache_returns_isolated_copies():
    panel = _two_contract_panel(n_bars=5, roll_at=2)
    a1 = panel.adjusted_ohlc(anchor='first')
    a1['close'][0] = -999.0
    a2 = panel.adjusted_ohlc(anchor='first')
    assert a2['close'][0] == pytest.approx(100.0)


def test_setup_and_bar_context_expose_execution_and_series_apis():
    n = 4
    contracts = {
        'SA505': {
            0: (100.0, 102.0, 98.0, 101.0, 100.5, 5000.0, 900.0),
            1: (102.0, 105.0, 101.0, 104.0, 103.5, 5100.0, 950.0),
            2: (104.0, 106.0, 103.0, 105.0, 104.5, 5200.0, 980.0),
            3: (105.0, 107.0, 104.0, 106.0, 105.5, 5300.0, 990.0),
        },
        'SA509': {
            i: (95.0, 96.0, 94.0, 95.0, 95.0, 3000.0, 500.0)
            for i in range(n)
        },
    }
    panel = build_panel(
        'SA', n,
        weighted={'session': [1.0] * n, 'close': [200.0] * n},
        contracts=contracts,
        contract_by_bar=['SA505'] * n,
    )
    observed = {}

    class _Probe(Strategy):
        def setup(self, ctx):
            adj = ctx.adjusted_ohlc('SA')
            carry = ctx.carry('SA')
            observed['adj_len'] = len(adj['close'])
            observed['carry_0'] = float(carry[0])

        def on_bar(self, ctx):
            if ctx.i == 0:
                observed['bar0_flat'] = (
                    ctx.held_contract('SA'),
                    ctx.avg_entry('SA'),
                    ctx.take_profit_price('SA'),
                    ctx.real_bar('SA').close,
                )
                ctx.set_target('SA', 2)
                ctx.set_take_profit('SA', distance=10.0)
            elif ctx.i == 1:
                observed['bar1_long'] = (
                    ctx.held_contract('SA'),
                    ctx.avg_entry('SA'),
                    ctx.take_profit_price('SA'),
                    ctx.real_bar('SA').open,
                    ctx.real_bar('SA').volume,
                )

    eng = Engine(build_market({'SA': panel}, n), _Probe(), initial_cash=100_000.0)
    eng.run_backtest(SetupContext, BarContext)

    assert observed['adj_len'] == n
    assert observed['carry_0'] == pytest.approx(math.log(101.0 / 95.0) * 3.0)
    assert observed['bar0_flat'] == (None, None, None, pytest.approx(101.0))
    assert observed['bar1_long'] == ('SA505', pytest.approx(102.0), pytest.approx(112.0), pytest.approx(102.0), pytest.approx(950.0))


def test_bar_context_adjusted_bar_returns_adjusted_prices_total_flow_and_none_when_dark():
    # Bar 0..1 on SA505 (100 -> 102), bar 2 dark (no print), bar 3..4 roll to SA509 (+50% level jump, +2%/bar).
    old = {
        0: (99.0, 101.0, 98.0, 100.0, 100.0, 5000.0, 1000.0),
        1: (101.0, 103.0, 100.0, 102.0, 102.0, 5100.0, 1100.0),
    }
    new = {
        1: (151.0, 154.0, 150.0, 153.0, 153.0, 2000.0, 300.0),
        3: (154.0, 157.0, 153.0, 156.06, 156.06, 8000.0, 2000.0),
        4: (157.0, 160.0, 156.0, 159.1812, 159.1812, 8200.0, 2100.0),
    }
    panel = build_panel(
        'SA', 5,
        weighted={
            'open': [100.0] * 5, 'high': [101.0] * 5, 'low': [99.0] * 5,
            'close': [100.0] * 5, 'settle': [100.0] * 5,
            'oi': [10000.0, 11000.0, 11000.0, 12000.0, 13000.0],
            'volume': [3000.0, 3100.0, 0.0, 3300.0, 3400.0],
            'session': [1.0, 1.0, 0.0, 1.0, 1.0],
        },
        contracts={'SA505': old, 'SA509': new},
        contract_by_bar=['SA505', 'SA505', '', 'SA509', 'SA509'],
    )
    observed = {}

    class _AdjProbe(Strategy):
        def setup(self, ctx):
            observed['adj'] = ctx.adjusted_ohlc('SA')

        def on_bar(self, ctx):
            observed[ctx.i] = ctx.adjusted_bar('SA')

    eng = Engine(build_market({'SA': panel}, 5), _AdjProbe(), initial_cash=100_000.0)
    eng.run_backtest(SetupContext, BarContext)

    assert observed[2] is None
    assert observed[0].close == pytest.approx(100.0)
    assert observed[0].volume == pytest.approx(3000.0)
    assert observed[0].oi == pytest.approx(10000.0)
    # Bar 3 rolls from SA505 to SA509 across a +50% level jump with a +2% within-contract move.
    assert observed[3].close == pytest.approx(observed['adj']['close'][3])
    assert observed[3].close == pytest.approx(102.0 * 1.02, rel=1e-12)
    assert observed[4].close == pytest.approx(102.0 * 1.02 * 1.02, rel=1e-12)
    assert observed[4].volume == pytest.approx(3400.0)
    assert observed[4].oi == pytest.approx(13000.0)


def test_data_manager_main_adj_eliminates_roll_jump_and_anchors_to_latest(tmp_path, monkeypatch):
    assert normalize_series_name('main_adj') == 'main_adj'

    # 4 sessions crossing the April 1 roll date: SA2505 (Mar 28, Mar 31) -> SA2509 (Apr 1, Apr 2).
    # Both contracts rise +5% per day, with SA2509 trading +50% above SA2505.
    rows = [
        # date, contract, open, high, low, close, oi, volume, settle
        ('2025-03-28', 'SA2505', 100.0, 101.0, 99.0, 100.0, 5000, 1000, 100.0),
        ('2025-03-31', 'SA2505', 105.0, 106.0, 104.0, 105.0, 5000, 1000, 105.0),
        ('2025-03-31', 'SA2509', 150.0, 151.0, 149.0, 150.0, 4000, 800, 150.0),
        ('2025-04-01', 'SA2505', 110.25, 111.0, 109.0, 110.25, 3000, 600, 110.25),
        ('2025-04-01', 'SA2509', 157.5, 159.0, 156.0, 157.5, 6000, 1200, 157.5),
        ('2025-04-02', 'SA2509', 165.375, 167.0, 164.0, 165.375, 6500, 1300, 165.375),
    ]
    df = pd.DataFrame(rows, columns=['date', 'contract', 'open', 'high', 'low', 'close', 'oi', 'volume', 'settle'])
    df.to_csv(tmp_path / 'SA.csv', index=False)

    monkeypatch.setattr(DataManager, 'DATA_DIR', str(tmp_path))
    dm = DataManager(symbols=['SA'], update=False)

    main = dm.load_series_dataframe('main')
    adj = dm.load_series_dataframe('main_adj')

    assert list(main['contract']) == ['SA2505', 'SA2505', 'SA2509', 'SA2509']
    assert list(adj['contract']) == ['SA2505', 'SA2505', 'SA2509', 'SA2509']
    # Unadjusted `main` has a +50% roll jump on 2025-04-01; `main_adj` stays smooth at +5%/day.
    assert adj['close'].iloc[-1] == pytest.approx(165.375)
    rets = adj['close'].to_numpy()[1:] / adj['close'].to_numpy()[:-1] - 1.0
    np.testing.assert_allclose(rets, 0.05, rtol=1e-12)


def test_adjusted_ohlc_and_main_adj_do_not_double_count_sparse_contract_gaps(tmp_path, monkeypatch):
    """If the incoming contract printed weeks earlier, went dark while the old
    contract drove returns, and only resumed on roll day, roll day must NOT add
    the incoming contract's stale multi-week jump on top of the old contract's gains."""
    # Bars 0..3 active SA505 (+10%/bar: 100, 110, 121, 133.1); bar 4 rolls to SA509.
    # SA509 printed once at bar 0 (100) and then only on bar 4 (150), with NO bar 3 print.
    old = {i: (100 * 1.1**i,) * 5 + (5000.0, 1000.0) for i in range(4)}
    new = {
        0: (100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 10.0),
        4: (150.0, 150.0, 150.0, 150.0, 150.0, 6000.0, 1000.0),
    }
    panel = build_panel(
        'SA', 5,
        weighted={'session': [1.0] * 5, 'close': [100.0] * 5},
        contracts={'SA505': old, 'SA509': new},
        contract_by_bar=['SA505', 'SA505', 'SA505', 'SA505', 'SA509'],
    )
    adj = adjusted_ohlc(panel, anchor='first')
    # Bar 4 has no bar-3 print on SA509 -> logret[4] == 0 (no double-counted 50% jump!).
    assert adj['close'][4] == pytest.approx(adj['close'][3], rel=1e-12)

    # Same invariant for DataManager main_adj
    rows = [
        ('2025-03-26', 'SA2505', 100.0, 100.0, 100.0, 100.0, 5000, 1000, 100.0),
        ('2025-03-26', 'SA2509', 100.0, 100.0, 100.0, 100.0, 100, 10, 100.0),
        ('2025-03-31', 'SA2505', 110.0, 110.0, 110.0, 110.0, 5000, 1000, 110.0),
        # SA2509 did NOT print on 2025-03-31; resumes on roll day 2025-04-01 at 150
        ('2025-04-01', 'SA2509', 150.0, 150.0, 150.0, 150.0, 6000, 1200, 150.0),
    ]
    pd.DataFrame(
        rows, columns=['date', 'contract', 'open', 'high', 'low', 'close', 'oi', 'volume', 'settle']
    ).to_csv(tmp_path / 'SA.csv', index=False)
    monkeypatch.setattr(DataManager, 'DATA_DIR', str(tmp_path))
    dm = DataManager(symbols=['SA'], update=False)
    main_adj = dm.load_series_dataframe('main_adj')
    # 2025-03-31 -> 2025-04-01 return must be 0%, not +50% on top of +10%
    assert main_adj['close'].iloc[-1] == pytest.approx(main_adj['close'].iloc[-2], rel=1e-12)


def test_basis_daily_returns_does_not_emit_multi_week_gap_as_single_day_jump():
    from core.series import basis_daily_returns

    n = 15
    dates = np.array([np.datetime64('2025-01-01') + np.timedelta64(i, 'D') for i in range(n)])
    # Near trades every day (bar 0..14); far trades on bar 0..1, disappears for bars 2..13,
    # and reappears on bar 14 after a huge 40% move.
    near = {i: (100.0, 101.0, 99.0, 100.0, 100.0, 5000.0, 500.0) for i in range(n)}
    far = {
        0: (100.0, 101.0, 99.0, 100.0, 100.0, 3000.0, 300.0),
        1: (100.0, 101.0, 99.0, 100.0, 100.0, 3000.0, 300.0),
        14: (140.0, 141.0, 139.0, 140.0, 140.0, 3000.0, 300.0),
    }
    panel = build_panel('SA', n, contracts={'SA505': near, 'SA509': far}, contract_by_bar=['SA505'] * n)
    br = basis_daily_returns(panel, dates)
    assert br[1] == pytest.approx(0.0)
    # Bar 14 must NOT report the 13-day cumulative -log(1.4) jump as a single daily return.
    assert np.isnan(br[14])


def test_adjusted_ohlc_and_main_adj_capture_roll_day_intraday_and_overnight_when_new_leg_missing_prev(
    tmp_path, monkeypatch,
):
    """When the incoming contract has no print on prev_valid_bar, roll day should
    decompose into overnight on the outgoing contract + intraday on the incoming
    contract rather than freezing logret[i] == 0.0."""
    # Bar 0..1 active SA505 (bar 1 close=100), bar 2 rolls to SA509.
    # SA505 prints bar 2 open=102 (+2% overnight); SA509 has NO bar-1 print and prints
    # bar 2 open=150 -> close=156 (+4% intraday). Expected combined return: 1.02 * 1.04 - 1.
    old = {
        0: (100.0, 101.0, 99.0, 100.0, 100.0, 5000.0, 1000.0),
        1: (100.0, 101.0, 99.0, 100.0, 100.0, 5000.0, 1000.0),
        2: (102.0, 103.0, 101.0, 102.0, 102.0, 2000.0, 500.0),
    }
    new = {
        2: (150.0, 157.0, 149.0, 156.0, 155.0, 6000.0, 1200.0),
    }
    panel = build_panel(
        'SA', 3,
        weighted={'session': [1.0] * 3, 'close': [100.0] * 3},
        contracts={'SA505': old, 'SA509': new},
        contract_by_bar=['SA505', 'SA505', 'SA509'],
    )
    adj = adjusted_ohlc(panel, anchor='first')
    expected_ratio = (102.0 / 100.0) * (156.0 / 150.0)
    assert adj['close'][2] / adj['close'][1] == pytest.approx(expected_ratio, rel=1e-12)

    # Same fallback in DataManager._back_adjust_main_series (main_adj)
    rows = [
        ('2025-03-31', 'SA2505', 100.0, 101.0, 99.0, 100.0, 5000, 1000, 100.0),
        ('2025-04-01', 'SA2505', 102.0, 103.0, 101.0, 102.0, 2000, 500, 102.0),
        ('2025-04-01', 'SA2509', 150.0, 157.0, 149.0, 156.0, 6000, 1200, 155.0),
    ]
    pd.DataFrame(
        rows, columns=['date', 'contract', 'open', 'high', 'low', 'close', 'oi', 'volume', 'settle']
    ).to_csv(tmp_path / 'SA.csv', index=False)
    monkeypatch.setattr(DataManager, 'DATA_DIR', str(tmp_path))
    dm = DataManager(symbols=['SA'], update=False)
    main_adj = dm.load_series_dataframe('main_adj')
    assert main_adj['close'].iloc[-1] / main_adj['close'].iloc[-2] == pytest.approx(expected_ratio, rel=1e-12)
