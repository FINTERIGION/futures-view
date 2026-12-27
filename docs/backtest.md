# Backtesting

Runs a strategy over historical data using a four-phase daily execution loop and outputs a trade log, performance metrics, and charts.

## CLI

```bash
python main.py backtest --symbols CF FG --start 2020-01-01 --end 2026-12-31 --strategy double_ma --cash 100000
```

| Flag | Type | Default | Description |
| --- | --- | --- | --- |
| `--symbols` | `str...` | `SA FG CF C` | Products to load |
| `--start` / `--end` | `YYYY-MM-DD` | `2020-01-01` / `2026-12-31` | Backtest date window |
| `--cash` | `float > 0` | `100000` | Initial account equity (CNY) |
| `--strategy` | `str` | `double_ma` | Discovered short name or `module.path:ClassName` |
| `--slippage` | `float >= 0` | `0` | Slippage in ticks (`slippage * tick_size` per fill) |
| `--roll-mode` | `calendar \| oi` | `calendar` | Contract roll schedule: fixed calendar or causal OI overtake (`confirm_days=2` + calendar deadline) |
| `--limit-lock` | `float in [0, 1)` | `0` | One-tick limit-up/down lock threshold (e.g. `0.035`); `0` disables the guard |
| `--min-volume` | `float >= 0` | `0` | Minimum contract session volume for non-reducing entries (`0` disables; exits are never trapped) |
| `--no-compound` | `flag` | `False` | Disable compounding and pin position sizing, affordability, and margin checks to initial `--cash` |
| `--lots` | `int` | `1` | Override `params['lots']` |
| `--param` | `NAME=VALUE` | — | Override strategy parameter (repeatable; casts `int` → `float` → `bool` → `str`) |
| `--update-data` | `flag` | `False` | Run data sync before backtest |
| `--results-dir` | `path` | `results/` | Output directory |
| `--keep-last` | `int` | `None` | Retain only the `N` most recent run outputs |
| `--quiet` / `--verbose` | global flag | `INFO` | Set log level to `WARNING` / `DEBUG` (pass before the subcommand, e.g., `python main.py --quiet backtest ...`) |

## Execution Model

Strategies typically compute price signals on causal roll-adjusted OHLC (`ctx.adjusted_ohlc`, built from `{SYMBOL}.csv`) alongside market-wide volume/OI from `{SYMBOL}_weighted.csv` (which also remains available for index-based strategies and charts); orders always fill on `{SYMBOL}.csv` against the active physical contract. Each trading day executes four phases in order:

| Phase | Operations |
| --- | --- |
| `OPEN` | 1. Defer dark bars and complete contract rolls across all live symbols.<br>2. Fill yesterday's queued orders at today's open (± slippage) in risk-first priority order (**closes/reductions → exposure-shrinking flips → opens/adds**) so closing one product frees margin before opening another regardless of `symbols` order.<br>3. Arm or update resting stop / take-profit levels. |
| `INTRABAR` | Check armed stop and take-profit against contract `high` / `low`:<br>- Gap past level at open fills at open.<br>- If both hit on the same bar, **stop** wins.<br>- Stop pays slippage; take-profit fills as a limit order (no slippage). |
| `SIGNAL` | Run `strategy.on_bar(ctx)`. Orders queued here never fill on the current bar. |
| `SETTLE` | Mark positions to settlement price. If `available < 0`, force-liquidate all positions at settle (± slippage). If `equity <= 0` after liquidation, set `blown_up = True` and terminate run. |

## Engine Rules

### Contract Rolls
- **Roll modes (`--roll-mode`)**:
  - `calendar` (default): Fixed roll date on the 1st calendar day `roll_lead_months` before delivery.
  - `oi`: Strictly causal forward-only open-interest overtake — rolls at day `t+1` open after a strictly later main contract holds higher OI (with positive volume) for 2 consecutive sessions, bounded by the calendar roll date as a hard deadline.
- **Single-leg invariant**: Each product holds at most one contract at a time. Rolling closes the old contract and opens the new contract at their respective open prices.
- **Dark old contract (still active)**: Roll defers until the old contract prints a session; queued orders remain targeted at the old leg and defer with it.
- **Dark old contract (expired/delisted)**: Position closes at its last carried settlement mark, opens on the new contract at open, and increments `stranded_rolls`.
- **Bracket re-anchoring**: Both `distance` and `price` specs shift by the realized roll basis (`new_open - old_ref`), preserving original entry-relative stop/TP distances across contract rolls.

### Margin, Realism & Capital Guards
- **Two-pass OPEN execution**: Closes and partial reductions run before opens and adds across all live products, eliminating symbol-order bias when rotating capital on rebalance bars.
- **Pre-fill margin check**: At `OPEN`, orders that increase margin requirements beyond current equity are rejected (`n_rejected_orders` increments; orders are not replayed). Risk-reducing orders (closes, partial reductions, flips to lower-margin exposure), rolls, and forced liquidations bypass this check.
- **Close-today commission (平今手续费)**: Products declaring optional `close_today_rate` or `close_today_per_lot` in `datafeed/products.json` automatically apply that fee (including `0.0` for free close-today) to lots opened and closed on the same bar.
- **Limit-lock guard (`--limit-lock`, default OFF `0`)**: When enabled (`> 0`), bars with zero OHLC range and directional move vs. previous settle `>= limit_lock_pct` block same-direction fills (defers signal orders, delays rolls, holds intrabar stops/TPs, skips locked liquidation legs) and record `limit_blocks` (`n_limit_blocks`). Opposite-direction fills remain allowed.
- **Liquidity floor (`--min-volume`, default OFF `0`)**: When enabled (`> 0`), non-reducing entries on contracts with session `volume < min_volume` are skipped and recorded in `liquidity_skips` (`n_liquidity_skips`). Risk-reducing closes are never blocked.
- **Non-compounding / fixed-cash mode (`--no-compound`, default compounding ON)**: When passed (`compound=False`), `BarContext.equity` and `OPEN` margin checks pin to `initial_cash` while `Broker` preserves the unpinned cumulative P&L ledger (`BarContext.sim_equity`, `reconciliation_drift == 0`). At `SETTLE`, only open positions whose unrealized loss breaches `initial_cash` liquidate, and historical cumulative dips never halt replay with `blown_up = True`. Metrics (`total_return`, simple `annualized_return`, `max_drawdown`, `capital_exposure`, `turnover`) are normalized to `initial_cash`.
- **Account blow-up**: If `equity <= 0` after `SETTLE` forced liquidation, remaining bars are skipped and `blown_up = True`.
- **Slippage**: Applied as `slippage * tick_size` against market-style fills (open orders, both legs of a roll, triggered stops, forced liquidations). Take-profit fills are unslipped.

## Outputs

Saved to `--results-dir` with timestamp `<ts>` (`YYYYMMDD_HHMMSS`):

| File | Description |
| --- | --- |
| `<Strategy>_trades_<ts>.csv` | Closed logical trades (rolls folded into the parent trade) |
| `<Strategy>_equity_<ts>.png` | Equity and drawdown curve |
| `<Strategy>_returns_<ts>.png` | Cumulative return curve |
| `<Strategy>_position_<ts>.png` | Net position exposure over time |
| `<Strategy>_signals_<ts>.png` | Price series with entry/exit markers |
| `<Strategy>_summary_<ts>.png` | Metrics summary panel |

### Trade Log Columns (`TRADE_LOG_FIELDS`)
`trade_id`, `open_date`, `close_date`, `direction`, `symbol`, `contract`, `contracts`, `n_rolls`, `open_price`, `close_price`, `size`, `gross_pnl`, `commission`, `net_pnl`, `margin_used`, `open_at_end`, `forced`, `exit_reason`, `open_bar`, `close_bar`.

## Metrics (`core.metrics.compute_metrics`)

| Category | Keys |
| --- | --- |
| **Account & Returns** | `initial_cash`, `final_equity`, `total_return` (%), `annualized_return` (%), `annualized_volatility` (%) |
| **Risk-Adjusted** | `sharpe_ratio`, `sortino_ratio`, `calmar_ratio` (excess over `DEFAULT_RISK_FREE_RATE = 0.03`, annualized by actual bars/year) |
| **Drawdown** | `max_drawdown` (%), `max_drawdown_recovery_days` (`int \| None`) |
| **Trades** | `n_trades`, `n_winning`, `n_losing`, `win_rate` (%), `profit_loss_ratio`, `profit_factor`, `expectancy`, `avg_win`, `avg_loss`, `avg_holding_days` |
| **Capital & Health** | `capital_exposure` (%), `turnover` (x), `n_forced_liquidations`, `n_rejected_orders`, `n_limit_blocks`, `n_liquidity_skips`, `blown_up`, `reconciliation_drift` |
| **Breakdowns** | `by_symbol` (`{sym: {n_trades, win_rate, net_pnl, expectancy}}`), `by_exit_reason` (`{reason: {n_trades, share, win_rate, net_pnl, expectancy}}`) |
