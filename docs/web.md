# Web Panel

Local FastAPI + React research workspace over the core backtest engine, data pipeline, indicator catalog, and SQLite run history.

## CLI & Build

```bash
pip install -e ".[web]"
python main.py web [--host 127.0.0.1] [--port 8888] [--reload] [--clear-password]
python main.py alert [--no-update]   # run one-shot data update + signal check + third-party push
```

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind address (binding off-loopback restricts `Host` header to interface IPs/hostname or `FT_WEB_ALLOWED_HOSTS`) |
| `--port` | `8888` | HTTP listen port |
| `--reload` | `False` | Enable uvicorn auto-reload for backend development |
| `--clear-password` | `False` | Clear stored web access password hash and active sessions on startup |

Frontend build & dev server (`webui/`, requires Node.js `^20.19` or `>=22.12`):

```bash
cd webui && npm install && npm run build   # production build -> ../web/static/
cd webui && npm run dev                    # Vite dev server on :5173 (proxies /api -> :8888)
```

## Workspace Modules

| Area | Capabilities |
| --- | --- |
| **Product Sidebar** | View product data coverage (fresh / stale / empty), select charted product, toggle backtest universe checkboxes, trigger per-product or full data sync, add/edit product specs (`datafeed/products.json`). |
| **Main Chart** | Daily candlesticks across contract series (`weighted` OI-weighted continuous, `main` roll-calendar continuous, `main_adj` backward-adjusted roll-free main, or `m01`–`m12` month continuous), latest daily HUD, roll markers, up to 4 stacked sub-pane indicators, and active backtest fills & run-window overlay. |
| **Indicators Picker** | Toggle discovered indicators, hot-reload `indicators/`, and edit tunable `space` parameters in place (persisted in browser `localStorage` under `ft.indicatorParams`). |
| **Signals Tab** | Save capital-aware strategy monitors in SQLite (`results/webpanel.db`, including locked `cash` — always replayed with `compound=False` so sizing and margin stay pinned to your reference capital across full-history warmups — `roll_mode`, and optional replay `start`) and compute last-bar signal snapshots (`core.alert.run_alert_snapshot`): locked cash / margin / available strip, holding side, pending action, suggested lots (`delta_lots → target_lots`), estimated margin, roll reminders (next-open due & 5-day upcoming), entry/last reference price, stop, and take-profit per product. Toggle per-row inclusion in scheduled push. |
| **Alert Notifications Modal** | Opened from the top-right bell button (centered floating dialog alongside Web Access and Keyboard Shortcuts). Configure global weekday reminder time(s), Telegram Bot (with optional reverse-proxy API base & proxy) or Generic JSON Webhook channels, trigger manual update & push (with capital sizing & roll reminder sections), and inspect delivery history. |
| **Backtest Tab** | Run discovered strategies over selected universe (with one-click "Apply recommended" when a strategy declares `recommended_symbols`), date window, and collapsible Execution & Risk settings (`roll_mode`, `compound` compounding vs fixed-cash mode, `limit_lock_pct`, `min_volume`); view metrics (including limit-lock & liquidity flags), equity curve, trade log, and breakdowns by symbol and exit reason. |
| **Factors Tab** | Evaluate single or multi-factor CTA composites in Cross-Sectional (`CS`) or Time-Series (`TS`) mode; inspect RankIC/ICIR, Newey-West `t`-stat, horizon decay, quantile monotonicity, gross vs net equity, by-year/by-symbol tables, correlation heatmap, and library redundancy warnings; overlay factor signals onto a main-chart sub-pane or click **Run in Backtest** to prefill `factor_portfolio`. |
| **Mining Tab** | Discover formulaic CTA factors via Template Grid, Strongly-Typed GP, or Hybrid search with visual `Train / Embargo / Val / Embargo / OOS` splits (or 3-fold Walk-Forward); inspect evolution curves, overfit scatter, pool/library correlation heatmaps, BH-FDR `q`-values, and rule-based explanations; temporarily overlay any candidate (or Expression Sandbox formula) directly onto the main candlestick chart with `Val`/`OOS` split markers, or export as a tunable `factors/<key>.py` plugin with one-click hot-reload. |
| **History Tab** | Browse past strategy backtests, factor evaluations, and mining runs in dedicated per-kind tabs (stored in separate `results/web/<kind>/` directories with independent retention caps); inspect named core metrics per type, click to restore parameters and chart overlays, or single/batch-delete runs. |

## Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `/` or `Ctrl/⌘ + K` | Focus product search (`↑`/`↓` navigate, `Enter` chart product, `Escape` clear) |
| `Ctrl/⌘ + B` | Toggle right product sidebar |
| `Ctrl/⌘ + J` | Toggle bottom drawer |
| `Ctrl/⌘ + Enter` | Run backtest / factor evaluation / factor mining (active drawer tab) |
| `?` | Open keyboard shortcuts modal |

## HTTP API Summary

| Prefix / Route | Methods | Description |
| --- | --- | --- |
| `/api/health` | `GET` | Service readiness probe |
| `/api/auth/{status,login,logout,password}` | `GET, POST, PUT` | Optional access password and `fv_session` cookie management |
| `/api/meta/exchanges` | `GET` | Supported exchange codes and default roll rules |
| `/api/products`, `/api/products/{code}` | `GET, POST, PUT, DELETE` | Product registry CRUD (`datafeed/products.json`) |
| `/api/products/{code}/{bars,roll}` | `GET` | Daily OHLCV bars (`?series=weighted\|main\|main_adj\|m01..m12&roll_mode=calendar\|oi`) and roll calendar map (`?roll_mode=calendar\|oi`) |
| `/api/data/{coverage,update}` | `GET, POST` | On-disk CSV coverage and background data download jobs |
| `/api/strategies`, `/api/strategies/{key}`, `/api/strategies/reload` | `GET, POST` | Strategy catalog, single-strategy metadata, parameter spaces, and module hot-reload |
| `/api/indicators`, `/api/indicators/{key}`, `/api/indicators/reload` | `GET, POST` | Indicator catalog, single-indicator metadata, and module hot-reload |
| `/api/factors`, `/api/factors/{key}`, `/api/factors/reload`, `/api/factors/evaluate` | `GET, POST` | Factor catalog, metadata, hot-reload, and background CS/TS factor evaluation jobs |
| `/api/mining/{meta,run,eval-expr,export/preview,export}` | `GET, POST` | Factor mining metadata, background Template/GP/Hybrid mining jobs, expression sandbox, and safe `factors/<key>.py` plugin export |
| `/api/runs/{run_id}/mine/{candidate_id}/series/{symbol}` | `GET` | Lazy cached candidate series + split markers for temporary main-chart sub-pane preview |
| `/api/products/{code}/indicators/{key}` | `GET` | Standalone indicator calculation (`?series=weighted\|main\|main_adj\|m01..m12&roll_mode=calendar\|oi&p=name=value`) |
| `/api/backtest` | `POST` | Start background backtest job (`roll_mode`, `limit_lock_pct`, `min_volume` persisted on run `config`) |
| `/api/alerts/preview` | `POST` | Compute capital-aware last-bar signal snapshot (`cash`, optional `start`, roll notices; optionally persisting onto a saved monitor) |
| `/api/alerts/monitors`, `/api/alerts/monitors/{id}` | `GET, POST, PUT, DELETE` | Persistent signal monitor configurations (plus `POST /import` for legacy browser entries) |
| `/api/alerts/channels`, `/api/alerts/channels/providers`, `/api/alerts/channels/{id}` | `GET, POST, PUT, DELETE` | Pluggable third-party notification providers & channels (Telegram Bot, Generic Webhook; secrets masked on read) |
| `/api/alerts/channels/{id}/test` | `POST` | Send a sample test message through a configured channel |
| `/api/alerts/schedule` | `GET, PUT` | Global weekday reminder times, timezone, data-sync option, and message language |
| `/api/alerts/dispatch`, `/api/alerts/deliveries` | `POST, GET` | Trigger manual update-and-notify job and browse recent delivery audit logs |
| `/api/runs`, `/api/runs/{run_id}`, `/api/runs/batch-delete` | `GET, POST, DELETE` | Saved runs by kind (`?kind=backtest\|factor\|mine`), single delete, and batch delete |
| `/api/runs/{run_id}/price/{symbol}` | `GET` | Per-symbol weighted/contract close series, fill signals, and roll dates for a saved run |
| `/api/runs/{run_id}/factor/{symbol}` | `GET` | Per-symbol raw & normalized factor time series for a saved factor evaluation run |
| `/api/jobs`, `/api/jobs/{job_id}`, `/api/jobs/{job_id}/{stream,cancel}` | `GET, POST` | Background job list/status, SSE progress stream, and cancellation |

## Security & Concurrency Guards

- **Host, Origin, and Session protection**: `HostHeaderMiddleware` validates `Host` against allowed hosts (`FT_WEB_ALLOWED_HOSTS`); `WriteOriginMiddleware` blocks cross-origin state-changing requests (`POST`/`PUT`/`DELETE`/`PATCH`) outside `FT_WEB_ALLOWED_ORIGINS`; `AuthMiddleware` enforces the optional access-password `fv_session` cookie on `/api` routes when a password is set.
- **Environment variables**: `FT_WEB_ALLOWED_HOSTS` (extra allowed `Host` values), `FT_WEB_ALLOWED_ORIGINS` (extra allowed CORS/write origins), `FT_WEB_PORT` (listening port set by `main.py web`), and `FT_DISABLE_SCHEDULER` (set truthy to disable the in-process alert scheduler).
- **Outbound notification guard**: Telegram `api_base`, Webhook `url`, and optional `proxy` URLs reject cloud metadata/link-local addresses (`169.254.0.0/16`, `100.100.100.200`, `fe80::/10`, `metadata.google.internal`, `metadata.tencentyun.com`, etc.) and the local panel's own listening port(s) (`FT_WEB_PORT` or runtime-bound port), while allowing other localhost/LAN targets and pinning resolved IPs against DNS rebinding. Changing a channel's destination URL/proxy requires re-entering stored secrets so masked credentials cannot be redirected.
- **Parameter validation (`422`)**: Strategy and indicator parameter overrides must be declared in `space`, match the `Int`/`Float`/`Categorical`/`Str` bounds, and satisfy `constraints`. Out-of-tree `module:Class` references are not accepted over HTTP.
- **Job conflict guards (`409 Conflict`)**:
  - `POST /api/strategies/reload`, `POST /api/factors/reload`, `POST /api/mining/export`, and product registry writes (`POST`/`PUT`/`DELETE /api/products/{code}`) are rejected while any job or inline task is active.
  - `POST /api/data/update` is rejected if any requested symbol is already being updated by a running manual job; per-symbol data writes are serialized across manual updates and scheduled alert dispatches via `web/data_sync.py`.
  - `DELETE /api/runs/{run_id}` is rejected while the run is still `running`.
  - `POST /api/indicators/reload` is stateless across requests and permitted while jobs run.
