"""
FuturesView CLI -- the single entry point for the whole toolkit.

Usage (from the repo root):
  python main.py data SA CF RB                     # download / rebuild exchange history
  python main.py backtest --strategy double_ma     # run a backtest, write charts + trade log
  python main.py factor --factors term_structure_carry  # evaluate single or composite factors
  python main.py mine --mode cs --method hybrid         # mine formulaic CTA factors
  python main.py web                               # serve the browser panel
  python main.py alert                             # update data, check monitors, send alerts

Run ``python main.py <subcommand> --help`` for each command's full flag list.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import glob
import logging
import math
import os
import re
import socket
import sys

from datafeed.products import list_products, require_products
from strategies import discover_strategies, load_strategy

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RESULTS_DIR = os.path.join(ROOT_DIR, 'results')

DEFAULT_SYMBOLS = [
    'SA', 'FG', 'CF',   # CZCE
    'C',                # DCE
]
DEFAULT_START = '2020-01-01'
DEFAULT_END = datetime.date.today().isoformat()
DEFAULT_CASH = 100_000.0
DEFAULT_SLIPPAGE = 0.0
DEFAULT_STRATEGY = 'double_ma'

logger = logging.getLogger('futuresview.cli')


def _strategy_names() -> list:
    return sorted(discover_strategies(errors={}))


def _load_strategy(spec: str) -> type:
    """``load_strategy``, with its out-of-tree failure modes folded into the
    one error type ``main`` already reports cleanly.

    ``--strategy`` is deliberately not an argparse ``choices=`` list. That
    rejected every ``'module.path:ClassName'`` spec before ``load_strategy``
    ever saw it -- the form its own docstring documents, and the only way to
    run a strategy that lives outside this repo. Validating here instead
    keeps both forms working and still names the discovered ones on a typo,
    because that is exactly what ``load_strategy``'s ``KeyError`` says.
    """
    try:
        return load_strategy(spec)
    except KeyError as e:
        # `str(KeyError)` is the *repr* of its argument, so letting this reach
        # `main`'s `logger.error('%s', e)` prints the whole sentence wrapped in
        # stray quotes. Re-raise as the type that formats plainly.
        raise ValueError(e.args[0]) from e
    except (ImportError, AttributeError, TypeError) as e:
        raise ValueError(
            f"Could not load strategy {spec!r}: {e}. Expected a name from "
            f"{_strategy_names()} or a 'module.path:ClassName' reference."
        ) from e


# ---------------------------------------------------------------------
# data
# ---------------------------------------------------------------------

def cmd_data(args) -> None:
    from datafeed.data_update import run_updates

    run_updates(
        args.symbols,
        force=args.force,
        rebuild_only=args.rebuild_only,
        verify=args.verify,
    )


# ---------------------------------------------------------------------
# backtest
# ---------------------------------------------------------------------

def _save_trade_log(
    trade_logs: list, results_dir: str, strategy_name: str, ts: str = None,
) -> str:
    from core.ledger import TRADE_LOG_FIELDS

    stamp = ts or datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    path = os.path.join(results_dir, f'{strategy_name}_trades_{stamp}.csv')
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=TRADE_LOG_FIELDS)
        writer.writeheader()
        writer.writerows(trade_logs)
    logger.info('Trade log saved: %s', path)
    return path


def _print_summary(metrics: dict, log_path: str) -> None:
    sep = '=' * 50
    if not metrics:
        # Every field below would read 0.00 -- including `Initial Cash`, which
        # the user demonstrably did set. Say what happened instead; the engine
        # has already logged the specific reason just above this.
        logger.warning('\n'.join([
            sep, '  Backtest Result Summary', sep,
            '  No bars were recorded, so every metric is undefined.',
            '  See the engine warning above for the reason (most often the',
            "  strategy's indicator warmup exceeds the loaded date range).",
            f'  Trade Log           : {log_path}', sep,
        ]))
        return
    lines = [sep, '  Backtest Result Summary', sep]
    if metrics.get('blown_up'):
        # Loud, and above the numbers: every figure below is a truncated window.
        lines += [
            '  *** ACCOUNT BLOWN UP -- run stopped early ***',
            '  Equity hit zero; the bars after that were never traded.',
            sep,
        ]
    lines += [
        f"  Initial Cash        : {metrics.get('initial_cash', 0):>14,.2f} CNY",
        f"  Final Equity        : {metrics.get('final_equity', 0):>14,.2f} CNY",
        f"  Total Return        : {metrics.get('total_return', 0):>14.4f} %",
        f"  Annualized Return   : {metrics.get('annualized_return', 0):>14.4f} %",
        f"  Annualized Vol      : {metrics.get('annualized_volatility', 0):>14.4f} %",
        f"  Sharpe Ratio        : {metrics.get('sharpe_ratio', 0):>14.4f}",
        f"  Sortino Ratio       : {metrics.get('sortino_ratio', 0):>14.4f}",
        f"  Max Drawdown        : {metrics.get('max_drawdown', 0):>14.4f} %",
    ]
    recovery_days = metrics.get('max_drawdown_recovery_days')
    if recovery_days is not None:
        recovery_text = f'{recovery_days:>14} trading days'
    else:
        recovery_text = f"{'Not recovered':>14}"
    calmar = metrics.get('calmar_ratio', 0)
    calmar_text = f'{calmar:.4f}' if calmar != float('inf') else 'inf'
    lines += [
        f"  MaxDD Recovery      : {recovery_text}",
        f"  Calmar Ratio        : {calmar_text:>14}",
        f"  Win Rate            : {metrics.get('win_rate', 0):>14.4f} %",
        f"  Profit/Loss Ratio   : {metrics.get('profit_loss_ratio', 0):>14.4f}",
        f"  Expectancy          : {metrics.get('expectancy', 0):>14.2f} CNY/trade",
    ]
    pf = metrics.get('profit_factor', 0)
    pf_text = f'{pf:.4f}' if pf != float('inf') else 'inf'
    lines += [
        f"  Profit Factor       : {pf_text:>14}",
        f"  Avg Holding Days    : {metrics.get('avg_holding_days', 0):>14.2f}",
        f"  Capital Exposure    : {metrics.get('capital_exposure', 0):>14.4f} %",
        f"  Turnover            : {metrics.get('turnover', 0):>14.4f} x",
        f"  Total Trades        : {metrics.get('n_trades', 0):>14}",
        f"  Winning Trades      : {metrics.get('n_winning', 0):>14}",
        f"  Losing Trades       : {metrics.get('n_losing', 0):>14}",
        f"  Forced Liquidations : {metrics.get('n_forced_liquidations', 0):>14}",
        f"  Rejected Orders     : {metrics.get('n_rejected_orders', 0):>14}",
    ]
    if metrics.get('n_limit_blocks'):
        lines.append(f"  Limit-Lock Blocks   : {metrics.get('n_limit_blocks', 0):>14}")
    if metrics.get('n_liquidity_skips'):
        lines.append(f"  Liquidity Skips     : {metrics.get('n_liquidity_skips', 0):>14}")
    lines.append(sep)
    for symbol, stats in metrics.get('by_symbol', {}).items():
        lines.append(
            f"  {symbol:5} n={stats['n_trades']:3d}  win_rate={stats['win_rate']:6.2f}%  "
            f"net_pnl={stats['net_pnl']:>12,.2f}  expectancy={stats['expectancy']:>10.2f}"
        )
    if metrics.get('by_symbol'):
        lines.append(sep)
    for reason, stats in sorted(metrics.get('by_exit_reason', {}).items()):
        lines.append(
            f"  exit={reason:<12} n={stats['n_trades']:3d} ({stats['share']:5.1f}%)  "
            f"win_rate={stats['win_rate']:6.2f}%  "
            f"net_pnl={stats['net_pnl']:>12,.2f}  expectancy={stats['expectancy']:>10.2f}"
        )
    if metrics.get('by_exit_reason'):
        lines.append(sep)
    lines += [f'  Trade Log           : {log_path}', sep]
    logger.info('\n'.join(lines))


_TS_RE = re.compile(r'_(\d{8}_\d{6})\.')


def _cleanup_old_results(results_dir: str, keep_last: int) -> None:
    if keep_last is None or keep_last < 0:
        return
    timestamps = set()
    for path in glob.glob(os.path.join(results_dir, '*')):
        m = _TS_RE.search(os.path.basename(path))
        if m:
            timestamps.add(m.group(1))
    stale = sorted(timestamps, reverse=True)[keep_last:]
    if not stale:
        return
    removed = 0
    for path in glob.glob(os.path.join(results_dir, '*')):
        m = _TS_RE.search(os.path.basename(path))
        if m and m.group(1) in stale:
            os.remove(path)
            removed += 1
    logger.info('Removed %d file(s) from %d older run(s) in %s', removed, len(stale), results_dir)


def cmd_backtest(args) -> dict:
    from core.backtest import run_single_backtest
    from core.market import build_market_data
    from datafeed.data_manager import DataManager
    from plotting import BacktestPlotter
    from core.params import check_constraints, coerce_param, resolve_params, resolve_space

    try:
        start_d = datetime.date.fromisoformat(str(args.start).strip())
        end_d = datetime.date.fromisoformat(str(args.end).strip())
    except ValueError as e:
        raise ValueError(f'Invalid --start/--end date (expected YYYY-MM-DD): {e}') from e
    if start_d > end_d:
        raise ValueError(f'--start {start_d.isoformat()} is after --end {end_d.isoformat()}')
    args.start = start_d.isoformat()
    args.end = end_d.isoformat()

    symbols = require_products(args.symbols)
    strategy_cls = _load_strategy(args.strategy)
    params = resolve_params(strategy_cls, args)
    declared = dict(getattr(strategy_cls, 'params', {}) or {})
    space = resolve_space(strategy_cls)
    for name in list(params):
        if name in space:
            params[name] = coerce_param(name, declared[name], space[name], params[name])
    merged_params = {**declared, **params}
    if not check_constraints(strategy_cls, merged_params):
        raise ValueError(
            f'{strategy_cls.__name__}: params violate declared constraints ({params})'
        )
    strategy_name = strategy_cls.__name__

    logger.info('=' * 60)
    logger.info('  FuturesView Backtest')
    logger.info('  Products : %s', ', '.join(symbols))
    logger.info('  Strategy : %s  [%s -> %s]', strategy_name, args.start, args.end)
    logger.info('  Slippage : %s', 'off' if not args.slippage else f'{args.slippage:g} ticks')
    logger.info(
        '  Execution: roll=%s  limit_lock=%s  min_volume=%s',
        args.roll_mode,
        'off' if not args.limit_lock else f'{args.limit_lock * 100:.2f}%',
        'off' if not args.min_volume else f'{args.min_volume:g}',
    )
    logger.info('=' * 60)

    logger.info('[1/3] Loading data ...')
    dm = DataManager(symbols=symbols, update=args.update_data)
    universe = dm.get_universe_bundle(
        start_date=args.start, end_date=args.end, roll_mode=args.roll_mode,
    )
    market = build_market_data(universe)

    logger.info('[2/3] Running backtest ...')
    outcome = run_single_backtest(
        market,
        strategy_cls,
        params,
        args.cash,
        args.slippage,
        limit_lock_pct=args.limit_lock,
        min_volume=args.min_volume,
    )
    result, metrics = outcome['result'], outcome['metrics']

    os.makedirs(args.results_dir, exist_ok=True)
    run_ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    log_path = _save_trade_log(result['trade_logs'], args.results_dir, strategy_name, ts=run_ts)
    _print_summary(metrics, log_path)

    logger.info('[3/3] Plotting charts ...')
    price_dfs = {sym: universe['products'][sym]['weighted_df'] for sym in symbols}
    exec_price_dfs = {sym: universe['products'][sym]['exec_price_df'] for sym in symbols}
    plotter = BacktestPlotter(
        equity_records=result['equity_records'],
        trade_logs=result['trade_logs'],
        price_dfs=price_dfs,
        signal_log=result['signal_log'],
        metrics=metrics,
        config={
            'results_dir': args.results_dir,
            'strategy_name': strategy_name,
            'timestamp': run_ts,
            'initial_cash': args.cash,
        },
        exec_price_dfs=exec_price_dfs,
        symbols=symbols,
    )
    chart_paths = plotter.plot_all()

    if args.keep_last is not None:
        _cleanup_old_results(args.results_dir, args.keep_last)

    logger.info('=' * 60)
    logger.info('  Chart file paths')
    logger.info('=' * 60)
    for key, path in chart_paths.items():
        logger.info('  %-9s: %s', key, path)
    logger.info('  trade_log: %s', log_path)
    logger.info('=' * 60)

    return {'result': result, 'metrics': metrics, 'chart_paths': chart_paths, 'log_path': log_path}


# ---------------------------------------------------------------------
# web
# ---------------------------------------------------------------------

_LOOPBACK_BINDS = ('127.0.0.1', 'localhost', '::1')
_WILDCARD_BINDS = ('0.0.0.0', '::', '*', '')


def _bracketed(address: str) -> str:
    """An IPv6 literal in the form a Host header carries it."""
    return f'[{address}]' if ':' in address and not address.startswith('[') else address


def _local_addresses() -> list:
    """This machine's own addresses, as another device on the LAN sees them.

    A UDP socket is *connected* to a documentation-range address to make the
    kernel pick an outbound route; no packet is sent and nothing has to be
    reachable. That is the one way to learn the address that actually carries
    traffic off this box -- ``gethostbyname`` answers 127.0.1.1 on a good many
    Linux installs, which is exactly the address a remote browser will not be
    using.
    """
    found = []
    for family, probe in ((socket.AF_INET, ('192.0.2.1', 9)), (socket.AF_INET6, ('2001:db8::1', 9))):
        try:
            sock = socket.socket(family, socket.SOCK_DGRAM)
            try:
                sock.connect(probe)
                found.append(_bracketed(sock.getsockname()[0]))
            finally:
                sock.close()
        except OSError:
            continue    # no route on this family; nothing to add
    return found


def _panel_allowed_hosts(bind_host: str) -> list:
    """Host names to accept when the panel is bound to ``bind_host``.

    This used to be ``'*'`` -- the check turned *off* for exactly the bind
    that exposes the panel to other machines, which is the one where it is
    load-bearing. Fail-open on a security control, and it left the panel
    answering to any hostname an attacker cared to point at it.

    Deriving the list instead costs nothing in the common cases. A concrete
    bind address is the Host a browser will send, verbatim. A wildcard bind
    cannot be read off the flag, so the machine's own addresses and hostname
    stand in for it. Neither admits a name an attacker controls, which is
    what a rebinding page needs.
    """
    host = (bind_host or '').strip()
    if host.lower() not in _WILDCARD_BINDS:
        return [_bracketed(host)]

    from web.config import DEFAULT_ALLOWED_HOSTS

    hosts = list(DEFAULT_ALLOWED_HOSTS) + _local_addresses()
    try:
        machine = socket.gethostname()
    except OSError:
        machine = ''
    if machine and machine not in hosts:
        hosts.append(machine)
    return hosts


def _off_loopback_warning(host: str, password_set: bool, host_note: str) -> str:
    """The warning ``cmd_web`` prints when the panel is bound past loopback.

    The Host-header note is appended either way. The password clause is the
    part that changes: without one this is still an open rewrite-and-delete
    surface, and the lock icon in the panel is how to close it.
    """
    if password_set:
        return (
            f'Binding to {host}: a web access password is set, but this still '
            f'exposes the panel to whatever can reach this address.{host_note}'
        )
    return (
        f'Binding to {host}: this panel has no access password and can rewrite '
        f'the product registry and delete data files. Set one from the lock '
        f'icon in the panel before exposing it past localhost. Only do this '
        f'on a network you trust.{host_note}'
    )


def cmd_web(args) -> None:
    import uvicorn

    from web.auth import clear_password, password_is_set
    from web.config import ALLOWED_HOSTS_ENV, PANEL_PORT_ENV

    os.environ[PANEL_PORT_ENV] = str(args.port)

    if args.clear_password:
        clear_password()

    if args.host not in _LOOPBACK_BINDS:
        # The panel refuses a Host header it does not recognise, which is what
        # stops a web page the user has open from driving this API through
        # their browser. On loopback the defaults cover it; bound anywhere else
        # the Host is whatever name the operator reaches the box by, so it is
        # derived from the bind address rather than stood down.
        if not os.environ.get(ALLOWED_HOSTS_ENV):
            derived = _panel_allowed_hosts(args.host)
            os.environ[ALLOWED_HOSTS_ENV] = ','.join(derived)
            host_note = (
                f' Answering to {", ".join(derived)} only; if you reach it by some '
                f'other name, set {ALLOWED_HOSTS_ENV} to a comma-separated list of '
                'the hostnames you serve it under.'
            )
        else:
            host_note = f' Host header restricted to {ALLOWED_HOSTS_ENV}.'
        logger.warning('%s', _off_loopback_warning(args.host, password_is_set(), host_note))
    uvicorn.run('web.app:app', host=args.host, port=args.port, reload=args.reload)


# ---------------------------------------------------------------------
# alert
# ---------------------------------------------------------------------

def cmd_alert(args) -> dict:
    from web import store
    from web.alert_service import run_alert_dispatch

    # Do not mark live web-server runs/deliveries as interrupted when invoking
    # the CLI alongside a running ``main.py web`` process.
    store.set_adopt_orphans_on_connect(False)
    outcome = run_alert_dispatch(
        trigger='cli',
        update_data=not args.no_update,
    )
    logger.info('%s', outcome.get('summary') or outcome.get('status'))
    for item in outcome.get('results') or []:
        level = logger.info if item.get('ok') else logger.error
        level('  [%s] %s (%s): %s', 'OK' if item.get('ok') else 'FAIL', item.get('channel_name'), item.get('kind'), item.get('detail'))
    if outcome.get('status') == 'error':
        raise RuntimeError(outcome.get('summary') or 'Alert delivery failed')
    return outcome


def _print_factor_summary(report: dict, json_path: str | None = None) -> None:
    sep = '=' * 66
    s = report['summary']
    mode_label = 'Cross-Sectional (CS)' if report['mode'] == 'cs' else 'Time-Series (TS)'
    fac_label = ', '.join(
        f"{f['key']}({f['weight']:g})" for f in report['factors']
    )

    def _fmt(v, fmt='.4f', suffix=''):
        if v is None:
            return 'N/A'
        return f'{v:{fmt}}{suffix}'

    extra_cfg = f', ts_threshold={report["ts_threshold"]:g}' if report.get('mode') == 'ts' and (report.get('ts_threshold') or 0.0) > 0 else ''
    lines = [
        sep,
        f'  Factor Evaluation Summary  [{mode_label}]',
        f'  Factors  : {fac_label}  (combine={report["combine_method"]}, weighting={report["weighting"]}{extra_cfg})',
        sep,
        f"  Primary Horizon     : {s.get('primary_horizon')} d",
        f"  RankIC Mean         : {_fmt(s.get('rank_ic_mean')):>12}",
        f"  RankIC IR           : {_fmt(s.get('rank_icir')):>12}",
        f"  Newey-West t-stat   : {_fmt(s.get('nw_tstat'), '.2f'):>12}",
        f"  IC Win Rate         : {_fmt(s.get('rank_ic_win_rate'), '.2f', '%'):>12}",
        f"  Net Ann. Return     : {_fmt(s.get('ls_ann_return'), '.2f', '%'):>12}",
        f"  Net Sharpe          : {_fmt(s.get('ls_sharpe'), '.3f'):>12}",
        f"  Max Drawdown        : {_fmt(s.get('ls_max_drawdown'), '.2f', '%'):>12}",
        f"  Monotonicity        : {_fmt(s.get('monotonicity'), '.3f'):>12}",
        f"  Annual Turnover     : {_fmt(s.get('ann_turnover'), '.2f', 'x'):>12}",
        *(
            [
                f"  Active Position %   : {_fmt(s.get('active_pct'), '.1f', '%'):>12}"
                f"  (Long {_fmt(s.get('long_pct'), '.1f', '%')} / Short {_fmt(s.get('short_pct'), '.1f', '%')} / Flat {_fmt(s.get('flat_pct'), '.1f', '%')})"
            ]
            if report.get('mode') == 'ts' and s.get('active_pct') is not None
            else []
        ),
        f"  Avg Coverage        : {_fmt(s.get('avg_coverage'), '.1f'):>12} symbols",
        sep,
        '  Decay by Horizon:',
    ]
    for row in report.get('decay') or []:
        lines.append(
            f"    H={row['horizon']:>3d}d  RankIC={_fmt(row['rank_ic_mean']):>8}  "
            f"ICIR={_fmt(row['rank_icir'], '.3f'):>7}  NW-t={_fmt(row['nw_tstat'], '.2f'):>6}  "
            f"NetRet={_fmt(row['ls_ann_return'], '.2f', '%'):>9}  Sharpe={_fmt(row['ls_sharpe'], '.3f'):>7}"
        )
    if report.get('quantiles'):
        lines.append(sep)
        lines.append('  Quantile Annualized Returns:')
        for q in report['quantiles']:
            qm = q['metrics']
            lines.append(
                f"    {q['label']:<4}  AnnRet={_fmt(qm.get('annualized_return'), '.2f', '%'):>9}  "
                f"Sharpe={_fmt(qm.get('sharpe_ratio'), '.3f'):>7}  MaxDD={_fmt(qm.get('max_drawdown'), '.2f', '%'):>8}"
            )
    if report.get('by_year'):
        lines.append(sep)
        lines.append('  By Year:')
        for yr in report['by_year']:
            lines.append(
                f"    {yr['year']}  RankIC={_fmt(yr['rank_ic_mean']):>8}  "
                f"NetRet={_fmt(yr['ann_return'], '.2f', '%'):>9}  "
                f"Sharpe={_fmt(yr['sharpe_ratio'], '.3f'):>7}  Cov={yr['avg_coverage']:>4.1f}"
            )
    if report.get('library_corr'):
        lines.append(sep)
        lines.append('  Library Correlation / Redundancy Check:')
        for row in report['library_corr'][:10]:
            flag = ' [REDUNDANT]' if row.get('redundant') else ''
            lines.append(
                f"    {row['key']:<24} sig_corr={_fmt(row['signal_corr'], '.3f'):>7}  "
                f"ic_corr={_fmt(row['ic_corr'], '.3f'):>7}{flag}"
            )
    if json_path:
        lines.append(sep)
        lines.append(f'  Report JSON         : {json_path}')
    lines.append(sep)
    logger.info('\n'.join(lines))


def cmd_factor(args) -> dict:
    import json

    from core.factor_eval import run_factor_evaluation
    from core.market import build_market_data
    from core.params import parse_param_value
    from datafeed.data_manager import DataManager
    from factors import parse_factor_spec, validate_factor_spec
    from web.serialize import jsonable

    symbols = require_products(args.symbols)
    try:
        start_d = datetime.date.fromisoformat(str(args.start).strip())
        end_d = datetime.date.fromisoformat(str(args.end).strip())
    except ValueError as e:
        raise ValueError(f'Invalid --start/--end date (expected YYYY-MM-DD): {e}') from e
    if start_d > end_d:
        raise ValueError(f'--start {start_d.isoformat()} is after --end {end_d.isoformat()}')
    if any(h < 1 or h > 120 for h in args.horizons):
        raise ValueError(f'--horizons must contain integers in [1, 120], got {args.horizons!r}')

    raw_spec = ','.join(args.factors)
    items = parse_factor_spec(raw_spec)

    # Apply --param overrides: `factor_key.param=val`, `factor_key#N.param=val` (1-based
    # occurrence for repeated keys), or (single factor) `param=val`.
    for raw_p in args.param or []:
        name, val = parse_param_value(raw_p)
        if '.' in name:
            fkey, pname = name.split('.', 1)
            occ_idx = None
            if '#' in fkey:
                base_key, idx_str = fkey.rsplit('#', 1)
                if idx_str.isdigit() and int(idx_str) >= 1:
                    fkey = base_key
                    occ_idx = int(idx_str) - 1
            matched = [it for it in items if it['key'] == fkey]
            if not matched:
                raise ValueError(f'Unknown factor prefix {fkey!r} in --param {raw_p!r}')
            if occ_idx is not None:
                if occ_idx >= len(matched):
                    raise ValueError(
                        f'Occurrence #{occ_idx + 1} out of range for factor {fkey!r} '
                        f'(only {len(matched)} instance(s)) in --param {raw_p!r}'
                    )
                matched[occ_idx]['params'][pname] = val
            else:
                for it in matched:
                    it['params'][pname] = val
        elif len(items) == 1:
            items[0]['params'][name] = val
        else:
            raise ValueError(
                f'Ambiguous --param {raw_p!r} with multiple factors; prefix as factor_key.param=value'
            )

    validated = validate_factor_spec(items)

    logger.info('[1/2] Loading market data (%d products, roll=%s) ...', len(symbols), args.roll_mode)
    dm = DataManager(symbols=symbols, update=args.update_data)
    universe = dm.get_universe_bundle(
        start_date=args.start, end_date=args.end, roll_mode=args.roll_mode,
    )
    market = build_market_data(universe)

    logger.info('[2/2] Running %s factor evaluation ...', args.mode.upper())
    outcome = run_factor_evaluation(
        market,
        validated,
        mode=args.mode,
        preprocess=args.preprocess,
        combine_method=args.combine,
        horizons=args.horizons,
        rebalance_days=args.rebalance,
        n_quantiles=args.quantiles,
        weighting=args.weighting,
        vol_window=args.vol_window,
        cost_bps=args.cost_bps,
        buffer=args.buffer,
        ts_threshold=args.ts_threshold,
        check_library_corr=args.check_corr,
    )

    json_path = None
    if args.save_json:
        os.makedirs(args.results_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        tag = validated[0]['key'] if len(validated) == 1 else f'composite_{len(validated)}'
        json_path = os.path.join(args.results_dir, f'factor_{tag}_{args.mode}_{ts}.json')
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump(jsonable(outcome['report']), f, indent=2)

    _print_factor_summary(outcome['report'], json_path=json_path)
    return outcome


def _print_mine_summary(report: dict, json_path: str | None = None) -> None:
    s = report['summary']
    sp = report['splits']
    print('\n' + '=' * 84)
    print(
        f'  CTA Factor Mining ({report["method"].upper()} · {report["mode"].upper()})  '
        f'horizon={report["horizon"]}d  embargo={sp["embargo"]}d  cost={report["cost_bps"]}bps'
    )
    print(
        f'  Train {sp["train_start"]}..{sp["train_end"]} ({sp["train_bars"]}b) | '
        f'Val {sp["val_start"]}..{sp["val_end"]} ({sp["val_bars"]}b) | '
        f'OOS {sp["oos_start"]}..{sp["oos_end"]} ({sp["oos_bars"]}b)'
    )
    print('=' * 84)
    def _sf(v, d=3):
        return f'{v:.{d}f}' if isinstance(v, (int, float)) else '--'

    print(
        f'  Passed OOS: {s["passed_count"]}/{s["candidates_count"]}  '
        f'(FDR<0.05: {s["fdr_passed_count"]})  '
        f'Best OOS ICIR: {_sf(s["best_oos_icir"], 3)}  '
        f'Pool OOS Sharpe: {_sf(s["pool_oos_sharpe"], 2)}  '
        f'Unique: {s["evaluated_unique"]}  Cache: {s["cache_hit_rate"]}%  ({s["elapsed_sec"]}s)'
    )
    print('-' * 84)
    print(f'  {"#":>2} {"St":<9} {"TrICIR":>7} {"VaICIR":>7} {"OOSICIR":>8} {"OOSSR":>7} {"TO":>6} {"LibR":>5}  Expression')
    for c in report['candidates']:
        def _f(v, d=2):
            return f'{v:.{d}f}' if isinstance(v, (int, float)) else '  --'
        print(
            f'  {c["rank"]:>2} {c["status"]:<9} '
            f'{_f(c["train"].get("rank_icir"), 3):>7} '
            f'{_f(c["val"].get("rank_icir"), 3):>7} '
            f'{_f(c["oos"].get("rank_icir"), 3):>8} '
            f'{_f(c["oos"].get("net_sharpe"), 2):>7} '
            f'{_f(c["oos"].get("ann_turnover"), 1):>6} '
            f'{_f(c.get("max_lib_corr"), 2):>5}  '
            f'{c["expr"]}'
        )
    if json_path:
        print(f'\n  Saved JSON report -> {json_path}')
    print('=' * 84 + '\n')


def cmd_mine(args) -> dict:
    import json

    from core.factor_mine import MineConfig, run_factor_mining
    from core.market import build_market_data
    from datafeed.data_manager import DataManager
    from web.serialize import jsonable

    symbols = require_products(args.symbols)
    try:
        start_d = datetime.date.fromisoformat(str(args.start).strip())
        end_d = datetime.date.fromisoformat(str(args.end).strip())
    except ValueError as e:
        raise ValueError(f'Invalid --start/--end date (expected YYYY-MM-DD): {e}') from e
    if start_d > end_d:
        raise ValueError(f'--start {start_d.isoformat()} is after --end {end_d.isoformat()}')

    logger.info('[1/2] Loading market data (%d products, roll=%s) ...', len(symbols), args.roll_mode)
    dm = DataManager(symbols=symbols, update=args.update_data)
    universe = dm.get_universe_bundle(
        start_date=args.start, end_date=args.end, roll_mode=args.roll_mode,
    )
    market = build_market_data(universe)

    cfg = MineConfig(
        mode=args.mode,
        method=args.method,
        split_mode=args.split_mode,
        train_ratio=args.train_ratio,
        val_ratio=args.val_ratio,
        feature_groups=tuple(args.feature_groups),
        op_groups=tuple(args.op_groups),
        windows=tuple(args.windows),
        horizon=args.horizon,
        rebalance_days=args.rebalance,
        preprocess=args.preprocess,
        cost_bps=args.cost_bps,
        ts_threshold=args.ts_threshold if args.mode == 'ts' else 0.0,
        objective=args.objective,
        max_corr=args.max_corr,
        exclude_library_redundant=not args.allow_redundant,
        use_pool_orthogonal=not args.no_orthogonal,
        max_depth=args.max_depth,
        population_size=args.population,
        generations=args.generations,
        seed=args.seed,
        top_k=args.top_k,
    )
    logger.info('[2/2] Running %s %s factor mining ...', args.method.upper(), args.mode.upper())
    outcome = run_factor_mining(market, cfg)

    json_path = None
    if args.save_json:
        os.makedirs(args.results_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        json_path = os.path.join(args.results_dir, f'mine_{args.method}_{args.mode}_{ts}.json')
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump(jsonable(outcome['report']), f, indent=2)

    _print_mine_summary(outcome['report'], json_path=json_path)
    return outcome


# ---------------------------------------------------------------------
# argparse wiring
# ---------------------------------------------------------------------

def _positive_cash(value: str) -> float:
    """argparse type: a finite initial equity strictly above zero.

    The same bound ``BacktestRequest.cash`` enforces. Zero cash used to run
    and come back "blown up" on bar 0; a negative one is not an account.
    """
    try:
        cash = float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f'cash must be a number, got {value!r}') from e
    if not math.isfinite(cash) or cash <= 0:
        raise argparse.ArgumentTypeError(f'cash must be greater than 0, got {value!r}')
    return cash


def _non_negative_slippage(value: str) -> float:
    """argparse type: a finite slippage of zero or more ticks.

    The same bound ``BacktestRequest.slippage`` enforces. A negative value
    fills every trade better than the market and inflates the whole run.
    """
    try:
        slip = float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f'slippage must be a number, got {value!r}') from e
    if not math.isfinite(slip) or slip < 0:
        raise argparse.ArgumentTypeError(
            f'slippage must be greater than or equal to 0, got {value!r}'
        )
    return slip


def _limit_lock_fraction(value: str) -> float:
    try:
        pct = float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f'limit-lock must be a number, got {value!r}') from e
    if not math.isfinite(pct) or not (0.0 <= pct < 1.0):
        raise argparse.ArgumentTypeError(
            f'limit-lock must be in [0, 1) (e.g. 0.035), got {value!r}'
        )
    return pct


def _non_negative_volume(value: str) -> float:
    try:
        vol = float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f'min-volume must be a number, got {value!r}') from e
    if not math.isfinite(vol) or vol < 0.0:
        raise argparse.ArgumentTypeError(
            f'min-volume must be greater than or equal to 0, got {value!r}'
        )
    return vol


def _ts_threshold_value(value: str) -> float:
    try:
        thresh = float(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f'ts-threshold must be a number, got {value!r}') from e
    if not math.isfinite(thresh) or not (0.0 <= thresh <= 2.0):
        raise argparse.ArgumentTypeError(
            f'ts-threshold must be in [0, 2], got {value!r}'
        )
    return thresh


def _bounded_int(name: str, low: int, high: int):
    def _parse(value: str) -> int:
        try:
            v = int(value)
        except ValueError as e:
            raise argparse.ArgumentTypeError(f'{name} must be an integer, got {value!r}') from e
        if not (low <= v <= high):
            raise argparse.ArgumentTypeError(f'{name} must be in [{low}, {high}], got {value!r}')
        return v
    return _parse


def _bounded_float(name: str, low: float, high: float):
    def _parse(value: str) -> float:
        try:
            v = float(value)
        except ValueError as e:
            raise argparse.ArgumentTypeError(f'{name} must be a number, got {value!r}') from e
        if not math.isfinite(v) or not (low <= v <= high):
            raise argparse.ArgumentTypeError(f'{name} must be in [{low}, {high}], got {value!r}')
        return v
    return _parse


def _add_data_args(p) -> None:
    p.add_argument('--symbols', nargs='+', default=list(DEFAULT_SYMBOLS),
                    help=f'Products to load (default: {" ".join(DEFAULT_SYMBOLS)}; '
                         f'registered: {", ".join(list_products())})')
    p.add_argument('--start', default=DEFAULT_START, help="Start date 'YYYY-MM-DD'")
    p.add_argument('--end', default=DEFAULT_END, help="End date 'YYYY-MM-DD'")
    p.add_argument('--cash', type=_positive_cash, default=DEFAULT_CASH,
                    help='Initial cash (CNY); must be greater than 0')
    p.add_argument('--slippage', type=_non_negative_slippage, default=DEFAULT_SLIPPAGE,
                    help="Fill slippage in ticks, zero or more, scaled per product by products.py's tick_size")
    p.add_argument('--roll-mode', choices=('calendar', 'oi'), default='calendar',
                    help="Contract roll mode: 'calendar' (default) or causal 'oi' overtake")
    p.add_argument('--limit-lock', type=_limit_lock_fraction, default=0.0,
                    help='One-tick limit-up/down lock threshold in [0, 1) (default: 0, disabled; e.g. 0.035)')
    p.add_argument('--min-volume', type=_non_negative_volume, default=0.0,
                    help='Minimum contract session volume for non-reducing entries (default: 0, disabled)')
    p.add_argument('--update-data', action='store_true',
                    help='Refresh exchange data before running')


def _parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog='main.py', description='FuturesView: data, backtesting, and a web panel.',
    )
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument('--quiet', action='store_true')
    verbosity.add_argument('--verbose', action='store_true')
    sub = parser.add_subparsers(dest='command', required=True)

    from datafeed.data_update import add_cli_args as add_data_update_args

    p = sub.add_parser('data', help='Download exchange history and build OI-weighted daily bars.')
    add_data_update_args(p)
    p.set_defaults(func=cmd_data)

    p = sub.add_parser('backtest', help='Run one backtest; write charts and a trade log.')
    p.add_argument('--strategy', default=DEFAULT_STRATEGY, metavar='NAME',
                    help=f'Strategy to run: a discovered name ({", ".join(_strategy_names())}) '
                         f"or a 'module.path:ClassName' reference (default: %(default)s)")
    _add_data_args(p)
    p.add_argument('--lots', type=int, default=None,
                    help='Lots per trade (strategies that use it); default 1')
    p.add_argument('--param', action='append', metavar='NAME=VALUE',
                    help='Override one strategy param; repeatable.')
    p.add_argument('--results-dir', default=DEFAULT_RESULTS_DIR)
    p.add_argument('--keep-last', type=int, default=None,
                    help='Delete result files from all but the N most recent runs')
    p.set_defaults(func=cmd_backtest)

    from web.config import DEFAULT_HOST, DEFAULT_PORT

    p = sub.add_parser('web', help='Serve the browser panel (products, data, backtest, history).')
    p.add_argument('--host', default=DEFAULT_HOST)
    p.add_argument('--port', type=int, default=DEFAULT_PORT)
    p.add_argument('--reload', action='store_true')
    p.add_argument(
        '--clear-password', action='store_true',
        help='Forget the web access password and every login session, then start.',
    )
    p.set_defaults(func=cmd_web)

    p = sub.add_parser('alert', help='Update data, evaluate enabled signal monitors, and send notifications.')
    p.add_argument(
        '--no-update', action='store_true',
        help='Skip exchange data refresh and evaluate from local CSVs.',
    )
    p.set_defaults(func=cmd_alert)

    from factors import discover_factors

    factor_names = sorted(discover_factors(errors={}))
    p = sub.add_parser('factor', help='Evaluate single or composite CTA factors (CS or TS mode).')
    p.add_argument(
        '--factors', nargs='+', required=True, metavar='KEY[:WEIGHT]',
        help=f'Factor key(s) with optional weight (e.g. vol_adj_momentum:1 term_structure_carry:1). '
             f'Discovered: {", ".join(factor_names)}',
    )
    p.add_argument('--symbols', nargs='+', default=list(DEFAULT_SYMBOLS),
                    help=f'Products to load (default: {" ".join(DEFAULT_SYMBOLS)})')
    p.add_argument('--start', default=DEFAULT_START, help="Start date 'YYYY-MM-DD'")
    p.add_argument('--end', default=DEFAULT_END, help="End date 'YYYY-MM-DD'")
    p.add_argument('--roll-mode', choices=('calendar', 'oi'), default='calendar')
    p.add_argument('--mode', choices=('cs', 'ts'), default='cs',
                    help="Evaluation mode: 'cs' (cross-sectional) or 'ts' (time-series)")
    p.add_argument('--preprocess', choices=('auto', 'rank', 'zscore', 'forecast', 'ts_zscore', 'ts_rank', 'sign', 'raw'),
                    default='auto')
    p.add_argument('--combine', choices=('weighted', 'icir_weighted', 'orthogonal'), default='weighted',
                    help='Multi-factor combination method')
    p.add_argument('--horizons', nargs='+', type=int, default=[1, 5, 10, 20],
                    help='Forward return horizons in trading days (default: 1 5 10 20)')
    p.add_argument('--rebalance', type=_bounded_int('rebalance', 1, 60), default=5,
                    help='Rebalance period in trading days [1, 60] (default: 5)')
    p.add_argument('--quantiles', type=_bounded_int('quantiles', 2, 10), default=5,
                    help='Number of quantile buckets [2, 10] (default: 5)')
    p.add_argument('--weighting', choices=('inv_vol', 'equal'), default='inv_vol')
    p.add_argument('--vol-window', type=_bounded_int('vol-window', 2, 252), default=20,
                    help='EWMA volatility span [2, 252] (default: 20)')
    p.add_argument('--cost-bps', type=_bounded_float('cost-bps', 0.0, 100.0), default=2.0,
                    help='One-way transaction cost estimate in bps [0, 100] (default: 2.0)')
    p.add_argument('--buffer', type=_bounded_float('buffer', 0.0, 0.5), default=0.0,
                    help='Turnover hysteresis buffer in [0, 0.5] (default: 0)')
    p.add_argument('--ts-threshold', type=_ts_threshold_value, default=0.0,
                    help='TS neutral/flat deadzone in [0, 2]: |signal| <= threshold stays flat (default: 0)')
    p.add_argument('--param', action='append', metavar='[FACTOR.]NAME=VALUE',
                    help='Override one factor param; repeatable.')
    p.add_argument('--check-corr', action='store_true',
                    help='Check correlation and redundancy against all registered factors')
    p.add_argument('--update-data', action='store_true')
    p.add_argument('--save-json', action='store_true', help='Save full JSON report to --results-dir')
    p.add_argument('--results-dir', default=DEFAULT_RESULTS_DIR)
    p.set_defaults(func=cmd_factor)

    p = sub.add_parser('mine', help='Mine formulaic CTA factors (Template Grid, Strongly-Typed GP, or Hybrid).')
    p.add_argument('--symbols', nargs='+', default=list(DEFAULT_SYMBOLS),
                    help=f'Products to mine over (default: {" ".join(DEFAULT_SYMBOLS)})')
    p.add_argument('--start', default=DEFAULT_START, help="Start date 'YYYY-MM-DD'")
    p.add_argument('--end', default=DEFAULT_END, help="End date 'YYYY-MM-DD'")
    p.add_argument('--roll-mode', choices=('calendar', 'oi'), default='calendar')
    p.add_argument('--mode', choices=('cs', 'ts'), default='cs')
    p.add_argument('--method', choices=('template', 'gp', 'hybrid'), default='hybrid')
    p.add_argument('--split-mode', choices=('holdout', 'walk_forward'), default='holdout')
    p.add_argument('--train-ratio', type=_bounded_float('train-ratio', 0.2, 0.8), default=0.60)
    p.add_argument('--val-ratio', type=_bounded_float('val-ratio', 0.1, 0.5), default=0.20)
    p.add_argument('--feature-groups', nargs='+', choices=('ohlc', 'flow', 'term_structure'),
                    default=['ohlc', 'flow', 'term_structure'])
    p.add_argument('--op-groups', nargs='+',
                    choices=('trend', 'extremes', 'volatility_corr', 'cross_section', 'math'),
                    default=['trend', 'extremes', 'volatility_corr', 'cross_section', 'math'])
    p.add_argument('--windows', nargs='+', type=int, default=[5, 10, 20, 40, 60, 120])
    p.add_argument('--horizon', type=_bounded_int('horizon', 1, 60), default=5)
    p.add_argument('--rebalance', type=_bounded_int('rebalance', 1, 60), default=5)
    p.add_argument('--preprocess', choices=('auto', 'rank', 'zscore', 'forecast', 'ts_zscore', 'ts_rank', 'sign', 'raw'),
                    default='auto')
    p.add_argument('--cost-bps', type=_bounded_float('cost-bps', 0.0, 100.0), default=2.0)
    p.add_argument('--ts-threshold', type=_ts_threshold_value, default=0.0)
    p.add_argument('--objective', choices=('icir', 'sharpe', 'ic', 'composite'), default='icir')
    p.add_argument('--max-corr', type=_bounded_float('max-corr', 0.2, 0.98), default=0.70)
    p.add_argument('--allow-redundant', action='store_true',
                    help='Allow candidates correlated with existing factors/ library')
    p.add_argument('--no-orthogonal', action='store_true',
                    help='Disable pool-level orthogonal correlation penalty during GP')
    p.add_argument('--max-depth', type=_bounded_int('max-depth', 2, 6), default=4)
    p.add_argument('--population', type=_bounded_int('population', 20, 600), default=160)
    p.add_argument('--generations', type=_bounded_int('generations', 1, 50), default=15)
    p.add_argument('--seed', type=int, default=42)
    p.add_argument('--top-k', type=_bounded_int('top-k', 1, 50), default=20)
    p.add_argument('--update-data', action='store_true')
    p.add_argument('--save-json', action='store_true')
    p.add_argument('--results-dir', default=DEFAULT_RESULTS_DIR)
    p.set_defaults(func=cmd_mine)

    return parser.parse_args(argv)


def main(argv=None):
    args = _parse_args(argv)
    level = logging.WARNING if args.quiet else (logging.DEBUG if args.verbose else logging.INFO)
    logging.basicConfig(level=level, format='%(message)s')
    try:
        return args.func(args)
    except (ValueError, RuntimeError, KeyError) as e:
        logger.error('%s', e)
        sys.exit(1)


if __name__ == '__main__':
    main()
