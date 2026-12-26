# Factor Research & Evaluation

Factors subclass `factors.base.Factor`, compute strictly causal `(n_symbols, n_bars)` matrices over a `MarketData` universe, and can be evaluated in both **Cross-Sectional (`cs`)** and **Time-Series (`ts`)** modes or bridged directly into the 4-phase strategy backtest engine via `FactorPortfolioStrategy` and `SetupContext.factor()`.

## Discovery & Naming

- **Location**: Drop `.py` modules into `factors/` (see `factors/my_factor.py` template; custom modules are gitignored automatically).
- **Short key**: Class name converted to `snake_case` with trailing `_factor` stripped when an underscore remains (`TermStructureCarryFactor` → `term_structure_carry`; single-word classes like `Ewmac` key as `ewmac`).
- **Built-in CTA factors**:
  - `vol_adj_momentum`: volatility-adjusted roll-free momentum (`both`)
  - `term_structure_carry`: annualized near-vs-far log carry (`both`)
  - `basis_momentum`: roll-free trailing near-vs-far excess return (`both`)
  - `oi_inflow`: signed/unsigned log OI expansion (`both`)
  - `vol_compression`: short-vs-medium ATR compression (`cs`)
  - `return_skewness`: negative rolling return skewness (`both`)
  - `ewmac`: PySystemTrade-style volatility-scaled EMA crossover (`both`)

## Minimal Template

```python
from core.factor_ops import ts_returns
from .base import Factor, Int


class MyFactor(Factor):
    label = 'My Factor'
    category = 'custom'   # momentum | carry | volatility | flow | mean_reversion | custom
    mode = 'both'         # 'cs' | 'ts' | 'both'
    direction = 1         # +1 higher is bullish, -1 higher is bearish
    params = {'lookback': 20}
    space = {'lookback': Int(5, 180)}

    def compute(self, ctx):
        return ts_returns(ctx.panel_adjusted('close'), int(self.p['lookback']), log=True)
```

## `FactorContext` & `core.factor_ops`

- `ctx.symbols`, `ctx.dates`, `ctx.n_symbols`, `ctx.n_bars`, `ctx.market`
- `ctx.adjusted_ohlc(sym, anchor='first')`: strictly causal roll-adjusted OHLC+settle
- `ctx.carry(sym, min_months=1, max_months=14)`: strictly causal annualized near-vs-far log carry
- `ctx.panel_adjusted(field)`: cached read-only `(n_symbols, n_bars)` matrix (`open`, `high`, `low`, `close`, `settle`, `real_close`, `valid`)
- `ctx.panel_weighted(field)`: cached read-only `(n_symbols, n_bars)` weighted series (`open`..`volume`, `oi`, `session`)
- `ctx.tradable_mask()`: boolean `(n_symbols, n_bars)` mask matching `ProductPanel.can_trade`
- `ctx.factor(key, **overrides)`: cached evaluation of another registered factor with cycle detection
- `core.factor_ops`: `ts_returns`, `ts_sma`, `ts_ema`, `ts_std`, `ts_ewma_vol`, `ts_zscore`, `ts_rank_pct`, `ts_skew`, `ts_ir`, `ts_resid`, `ts_forecast_scale`, `op_tanh`, `cs_winsorize`, `cs_rank`, `cs_zscore`, `cs_demean`, `preprocess_factor`

## Evaluation Methodology (`core.factor_eval`)

- **Engine-aligned forward returns**: signals at bar `t` close enter at bar `t+1` OPEN on the active physical contract; daily returns `r_oo[s, k]` measure exact within-contract open-to-open returns (`open[k+1] / open[k] - 1` on the same physical contract, eliminating roll jumps and close-to-close look-ahead).
- **Cross-sectional (`cs`)**: daily RankIC / Pearson IC, ICIR, Newey-West autocorrelation-consistent `t`-stat (lag = `max(1, H - 1)`), non-overlapping IC, multi-horizon decay, `Q1..Qn` + Long-Short (gross & net of `cost_bps`) with inverse-volatility or equal weighting, monotonicity, annualized turnover, daily coverage, by-year and by-symbol breakdowns.
- **Time-series (`ts`)**: per-symbol TS-RankIC & NW `t`-stat, vol-targeted portfolio equity (gross & net), causal rolling percentile bucket returns (`Q1..Qn`) & monotonicity, decay, by-year and per-symbol breakdowns. Supports neutral/flat zones via intrinsic `0.0` factor outputs (use `preprocess='raw' | 'sign' | 'forecast'`; `ts_forecast_scale` preserves exact `0.0` without diluting active scaling) and/or an explicit `ts_threshold` (`|signal| <= ts_threshold` stays flat in cash). Flat days record `0.0` gross return, closing trades still deduct turnover costs, directional edge / NW `t`-stat evaluate active calls, and `active_pct` / `long_pct` / `short_pct` / `flat_pct` are reported at both portfolio and symbol level.
- **Multi-factor synthesis & redundancy check**:
  - Combine methods: `weighted` (static), `icir_weighted` (strictly causal trailing ICIR lagged by `horizon + 1`), `orthogonal` (Gram-Schmidt orthogonalization).
  - Pairwise Signal Correlation & IC-series Correlation matrices plus optional full-library redundancy scan (flags `|corr| >= 0.70`).

## CLI

```bash
# Single or multi-factor evaluation with library redundancy check
python main.py factor \
  --factors vol_adj_momentum:1 term_structure_carry:1 \
  --mode cs --combine weighted \
  --symbols SA FG CF C RB HC I JM MA TA \
  --start 2020-01-01 --end 2026-12-31 \
  --horizons 1 5 10 20 --rebalance 5 --quantiles 5 \
  --weighting inv_vol --cost-bps 2 --check-corr

# Time-series evaluation with neutral/flat deadzone (|signal| <= 0.5 stays flat)
python main.py factor \
  --factors ewmac:1 \
  --mode ts --preprocess forecast --ts-threshold 0.5 \
  --symbols SA FG CF C RB HC I JM MA TA \
  --start 2020-01-01 --end 2026-12-31 --rebalance 5 --cost-bps 2

# Bridge directly into realistic 4-phase strategy backtest
python main.py backtest --strategy factor_portfolio \
  --param factor_spec="vol_adj_momentum:1,term_structure_carry:1" \
  --param mode=cs --param rebalance_days=5 \
  --symbols SA FG CF C RB HC I JM MA TA --cash 200000 --slippage 1

# Automated formulaic CTA factor mining (Template Grid / Strongly-Typed GP / Hybrid)
python main.py mine \
  --mode cs --method hybrid --split-mode holdout \
  --symbols SA FG CF C RB HC I JM MA TA \
  --start 2020-01-01 --end 2026-12-31 \
  --horizon 5 --generations 15 --population 160 --top-k 20
```

## Factor Mining (`core.factor_expr` & `core.factor_mine`)

- **Strongly-Typed Expression Engine (`core.factor_expr`)**: Safe recursive-descent parser (no `eval`) over strictly causal `(n_symbols, n_bars)` panels with static `panel` / `window` / `scalar` typing, futures-native primitives (`open..close`, `ret1`, `intraday_ret`, `overnight_ret`, `vwap_wedge`, `hl_range`, `close_pos`, `volume`, `oi`, `vol_chg`, `oi_chg`, `vol_oi_ratio`, `amihud`, `carry`, `basis_ret`, `far_ret`), causal operators (`ts_ir`, `ts_resid`, `tanh`, etc.), DAG common-subexpression memoization (CSE), rule-based bilingual explanations, and clean `factors/<key>.py` plugin code generation (optionally extracting window constants into tunable `params`/`space`).
- **Search Engines & Anti-Overfitting (`core.factor_mine`)**:
  - Methods: `template` (curated 1st/2nd-order CTA templates), `gp` (pure-NumPy strongly-typed GP with 2D price/quantity dimensional stationarity guards, minimum IC-coverage guards, warm-start seeds, bloat control, and structural/behavioral dedup), and `hybrid` (template warm-start GP).
  - Temporal splits: mandatory `Train / Embargo / Val / Embargo / OOS` (`embargo = horizon + 1`) or 3-fold expanding `walk_forward` + untouched OOS. Direction sign is frozen strictly on Train; pool selection runs strictly on Val; OOS is audited once with Benjamini-Hochberg FDR `q`-values and redundancy checks against `factors/`.

## HTTP API

| Endpoint | Method | Description |
| --- | --- | --- |
| `/api/factors` | `GET` | Catalog of discovered factors, categories, modes, parameter spaces, and load errors |
| `/api/factors/{key}` | `GET` | Single factor metadata |
| `/api/factors/reload` | `POST` | Hot-reload `factors/` modules (`409 Conflict` if any background job is active) |
| `/api/factors/evaluate` | `POST` | Start background factor evaluation job (persisted as `kind='factor'` in `runs`) |
| `/api/runs/{run_id}/factor/{symbol}` | `GET` | Lazy per-symbol factor time series (`dates`, `raw`, `signal`) for main-chart sub-pane overlay |
| `/api/mining/meta` | `GET` | Typed feature groups, operator signatures, window presets, and protected built-in keys |
| `/api/mining/run` | `POST` | Start background CTA factor mining job (`kind='mine'`; cancelling gracefully preserves discovered pool) |
| `/api/mining/eval-expr` | `POST` | Synchronous expression sandbox evaluation on Train/Val/OOS + optional preview symbol series |
| `/api/runs/{run_id}/mine/{candidate_id}/series/{symbol}` | `GET` | Lazy cached candidate time series for temporary main-chart sub-pane preview (with `Val`/`OOS` splits) |
| `/api/mining/export/preview` | `POST` | Dry-run `factors/<key>.py` code generation and collision check |
| `/api/mining/export` | `POST` | Atomically export mined formula to `factors/<key>.py` and hot-reload (`409` if job active; built-ins protected) |
