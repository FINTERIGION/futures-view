# Project Layout

Overview of the repository structure, module responsibilities, and verification commands.

## Directory Tree

```text
futures-view/
├── main.py                    # CLI entry point: data / backtest / factor / mine / alert / web
├── plotting.py                # Matplotlib chart generator for CLI backtests
├── core/                      # Backtest engine & shared primitives
│   ├── types.py               #   Bar, Fill, Reason
│   ├── market.py              #   MarketData, ProductPanel, ContractSeries
│   ├── series.py              #   Roll-adjusted OHLC, term-structure carry, basis daily returns
│   ├── broker.py              #   Cash, positions, margin, commission, forced liquidation
│   ├── ledger.py              #   Fill-driven logical trade ledger (TRADE_LOG_FIELDS)
│   ├── engine.py              #   Four-phase daily loop (OPEN -> INTRABAR -> SIGNAL -> SETTLE)
│   ├── backtest.py            #   run_single_backtest: engine execution + metrics
│   ├── alert.py               #   run_alert_snapshot: last-bar pending action / SL / TP
│   ├── metrics.py             #   Performance metrics & symbol/exit-reason breakdowns
│   ├── indicators.py          #   TA-Lib embedded-NaN guard
│   ├── factor_ops.py          #   Strictly causal panel operators (ts_* / cs_* / preprocess)
│   ├── factor_eval.py         #   Vectorized CS + TS factor evaluator, synthesis, redundancy check
│   ├── factor_expr.py         #   Typed formula AST parser, CSE evaluator, explanation & plugin codegen
│   ├── factor_mine.py         #   Template Grid / Strongly-Typed GP / Hybrid factor mining engine
│   ├── registry.py            #   Dynamic module discovery for strategies/, indicators/, factors/
│   └── params.py              #   Int, Float, Categorical, Str specs and override validation
├── factors/                   # CTA factor plugins (tracked examples + gitignored private modules)
│   ├── base.py                #   Factor, FactorContext, evaluate_factor_matrix
│   ├── vol_adj_momentum.py  term_structure_carry.py  basis_momentum.py  oi_inflow.py
│   ├── vol_compression.py  return_skewness.py  ewmac.py
│   └── my_factor.py           #   Starter template
├── strategies/                # Strategy plugins (tracked examples + gitignored private modules)
│   ├── base.py                #   Strategy, SetupContext (with .factor()), BarContext
│   ├── double_ma.py
│   ├── rsi_mean_reversion.py
│   ├── cross_sectional_momentum.py
│   ├── factor_portfolio.py    #   Factor-to-portfolio bridge strategy (CS/TS + vol targeting)
│   └── my_strategy.py         #   Starter template
├── indicators/                # Chart indicator plugins (tracked + gitignored private modules)
│   ├── base.py                #   Indicator, IndicatorContext, Output
│   ├── ma.py  ema.py  bollinger.py  donchian.py  keltner.py
│   ├── macd.py  rsi.py  kdj.py  cci.py  dmi.py  atr.py  obv.py  oi.py
│   └── my_indicator.py        #   Starter template
├── datafeed/                  # Exchange data pipeline & product registry
│   ├── products.json          #   Product specifications (multiplier, margin, fees, roll months)
│   ├── products.py            #   Registry loader, validator, and cost/roll helpers
│   ├── roll_calendar.py       #   Trading date -> active main contract mapper
│   ├── sources.py             #   Exchange download & cache adapters (CZCE / SHFE / DCE / GFEX)
│   ├── data_update.py         #   OI-weighted continuous series builder & CSV writer
│   └── data_manager.py        #   DataFrame loader and universe alignment for Engine
├── web/                       # FastAPI backend for the web panel
│   ├── app.py                 #   ASGI app, Host/Origin/Auth middlewares, static SPA mount
│   ├── config.py              #   Paths, host/port defaults, allowlists
│   ├── auth.py                #   Optional access password hashing, session cookies, rate limit
│   ├── schemas.py             #   Pydantic request models
│   ├── jobs.py                #   Thread-pool background job runner + SSE broadcaster
│   ├── store.py               #   SQLite persistence (results/webpanel.db)
│   ├── data_status.py         #   Per-product CSV coverage inspector
│   ├── data_sync.py           #   Serialized per-symbol data update & cache invalidation
│   ├── alert_service.py       #   Alert monitor evaluation & scheduled/manual dispatch
│   ├── notifiers.py           #   Pluggable notification providers (Telegram, Generic Webhook)
│   ├── scheduler.py           #   Background weekday reminder scheduler
│   ├── serialize.py           #   JSON serializer (NaN/inf/date/numpy handling)
│   ├── marketcache.py         #   LRU cache over MarketData bundles
│   ├── barscache.py           #   LRU cache over DataManager DataFrames
│   ├── static/                #   Built frontend assets (gitignored; written by `npm run build`)
│   └── routers/               #   auth, products, data, strategies, indicators, factors, mining, backtest, alerts, runs, jobs
├── webui/                     # Frontend SPA (Vite + React + TypeScript + ECharts)
│   └── src/
│       ├── api/               #   Typed fetch client & endpoint wrappers
│       ├── auth/              #   Optional access-password gate, login screen, settings
│       ├── chart/             #   Main super chart, toolbar, indicator picker & param editor
│       ├── charts/            #   ECharts option builders
│       ├── components/        #   Shared UI primitives (Card, Table, Drawer, Modal, ConfirmDialog, Tabs, Toast, ...)
│       ├── hooks/             #   Shared hooks (useJob, useStickyState)
│       ├── i18n/              #   en / zh locale resources
│       ├── panels/            #   Bottom drawer tabs (backtest form/results, signals, history) & alert notify modal
│       ├── products/          #   Product specification create/edit drawer & form
│       ├── shell/             #   Workspace shell (top bar, sidebar, bottom drawer, shortcuts)
│       └── theme/             #   Light/dark mode & categorical chart palette
├── tests/                     # Pytest suite (runs on synthetic MarketData fixtures)
├── data/                      # Generated `{SYMBOL}.csv` and `{SYMBOL}_weighted.csv` (gitignored)
├── cache/                     # Raw exchange payloads `cache/{CZCE,SHFE,DCE,GFEX}/` (gitignored)
└── results/                   # CLI outputs and `webpanel.db` (gitignored)
```

## Verification & Linting

```bash
# Run unit & API tests (uses synthetic fixtures; no downloaded data required)
pytest

# Python lint (correctness rules configured in pyproject.toml)
pip install -e ".[lint]"
ruff check .

# Frontend lint, unit tests, and typecheck
cd webui && npm run lint
cd webui && npm test
cd webui && npm run build
```
