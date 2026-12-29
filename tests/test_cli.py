"""CLI argument bounds shared with the web panel.

``--cash`` and ``--slippage`` used to accept any float. Zero cash ran and
came back blown up on bar 0; a negative slippage filled every trade better
than the market. The web request model already refuses both.
"""

from __future__ import annotations

import pytest

import main


def test_backtest_defaults_cash_to_100000():
    args = main._parse_args(['backtest'])
    assert args.cash == 100_000
    assert args.slippage == 0


@pytest.mark.parametrize('argv', [
    ['backtest', '--cash', '0'],
    ['backtest', '--cash', '-1'],
    ['backtest', '--cash', 'inf'],
    ['backtest', '--cash', 'nan'],
])
def test_backtest_rejects_cash_that_is_not_a_positive_finite_number(argv):
    with pytest.raises(SystemExit):
        main._parse_args(argv)


@pytest.mark.parametrize('argv', [
    ['backtest', '--slippage', '-1'],
    ['backtest', '--slippage', '-0.5'],
    ['backtest', '--slippage', 'inf'],
    ['backtest', '--slippage', 'nan'],
])
def test_backtest_rejects_slippage_that_is_negative_or_non_finite(argv):
    with pytest.raises(SystemExit):
        main._parse_args(argv)


def test_backtest_accepts_a_zero_slippage_and_a_positive_cash():
    args = main._parse_args(['backtest', '--cash', '100000', '--slippage', '0'])
    assert args.cash == 100_000
    assert args.slippage == 0.0
    assert args.roll_mode == 'calendar'
    assert args.limit_lock == 0.0
    assert args.min_volume == 0.0


def test_backtest_parses_and_validates_execution_realism_flags():
    args = main._parse_args([
        'backtest', '--roll-mode', 'oi', '--limit-lock', '0.035', '--min-volume', '500',
    ])
    assert args.roll_mode == 'oi'
    assert args.limit_lock == pytest.approx(0.035)
    assert args.min_volume == pytest.approx(500.0)

    for bad_argv in (
        ['backtest', '--no-compound'],
        ['backtest', '--roll-mode', 'unknown'],
        ['backtest', '--limit-lock', '-0.01'],
        ['backtest', '--limit-lock', '1.0'],
        ['backtest', '--limit-lock', 'nan'],
        ['backtest', '--min-volume', '-5'],
        ['backtest', '--min-volume', 'inf'],
    ):
        with pytest.raises(SystemExit):
            main._parse_args(bad_argv)


def test_cmd_backtest_validates_dates_and_strategy_param_bounds_before_loading():
    bad_dates = main._parse_args([
        'backtest', '--strategy', 'double_ma', '--start', '2025-06-01', '--end', '2025-01-01',
    ])
    with pytest.raises(ValueError, match='after --end'):
        main.cmd_backtest(bad_dates)

    out_of_range = main._parse_args([
        'backtest', '--strategy', 'double_ma', '--param', 'fast_period=1',
    ])
    with pytest.raises(ValueError, match='outside its declared range'):
        main.cmd_backtest(out_of_range)

    inverted = main._parse_args([
        'backtest', '--strategy', 'double_ma', '--param', 'fast_period=30', '--param', 'slow_period=20',
    ])
    with pytest.raises(ValueError, match='constraints'):
        main.cmd_backtest(inverted)


def test_broken_strategy_does_not_crash_cli_arg_parsing(tmp_path, monkeypatch):
    import strategies as strat_pkg

    broken = tmp_path / 'ftk_cli_broken.py'
    broken.write_text('def broken(:\n', encoding='utf-8')
    monkeypatch.setattr(strat_pkg, '__path__', list(strat_pkg.__path__) + [str(tmp_path)])
    args = main._parse_args(['backtest'])
    assert args.command == 'backtest'


def test_plotter_handles_empty_equity_records_without_crashing(tmp_path):
    from plotting import BacktestPlotter

    plotter = BacktestPlotter(
        equity_records=[],
        trade_logs=[],
        price_dfs={},
        signal_log=[],
        metrics={},
        config={'results_dir': str(tmp_path), 'strategy_name': 'Test', 'timestamp': '20260101_000000'},
    )
    saved = plotter.plot_all()
    assert isinstance(saved, dict)


def test_factor_cli_parses_and_validates_ts_threshold():
    args_default = main._parse_args(['factor', '--factors', 'ewmac', '--mode', 'ts'])
    assert args_default.ts_threshold == 0.0

    args = main._parse_args(['factor', '--factors', 'ewmac', '--mode', 'ts', '--ts-threshold', '0.5'])
    assert args.mode == 'ts'
    assert args.ts_threshold == pytest.approx(0.5)

    for bad_argv in (
        ['factor', '--factors', 'ewmac', '--mode', 'ts', '--ts-threshold', '-0.1'],
        ['factor', '--factors', 'ewmac', '--mode', 'ts', '--ts-threshold', '2.5'],
        ['factor', '--factors', 'ewmac', '--mode', 'ts', '--ts-threshold', 'nan'],
        ['factor', '--factors', 'ewmac', '--mode', 'ts', '--ts-threshold', 'inf'],
        ['factor', '--factors', 'ewmac', '--cost-bps', '-5'],
        ['factor', '--factors', 'ewmac', '--cost-bps', 'nan'],
        ['factor', '--factors', 'ewmac', '--rebalance', '0'],
        ['factor', '--factors', 'ewmac', '--quantiles', '1'],
        ['factor', '--factors', 'ewmac', '--vol-window', '1'],
        ['factor', '--factors', 'ewmac', '--buffer', '0.9'],
    ):
        with pytest.raises(SystemExit):
            main._parse_args(bad_argv)

