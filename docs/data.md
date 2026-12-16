# Data Pipeline

Downloads historical daily bars from `CZCE`, `SHFE`, `DCE`, and `GFEX`, caches raw exchange payloads, and generates contract-level CSVs plus open-interest–weighted continuous series.

## CLI

```bash
python main.py data [symbols ...] [--force] [--rebuild-only]
```

| Argument | Type | Default | Description |
| --- | --- | --- | --- |
| `symbols` | `str...` | All registered | Product codes to sync (e.g., `SA CF`) |
| `--force` | `flag` | `False` | Ignore local cache and re-download all history |
| `--rebuild-only` | `flag` | `False` | Rebuild CSVs from local `cache/` without network requests |

- **Credentials**: `DCE` requires `DCE_API_KEY` and `DCE_SECRET` environment variables.
- **Cache granularity**: `CZCE` caches 1 file/product-year; `GFEX` caches 1 shared ZIP archive/year; `SHFE` and `DCE` cache 1 payload/trading day.

## Outputs

| Path | Format | Usage |
| --- | --- | --- |
| `cache/{CZCE,SHFE,DCE,GFEX}/` | Raw venue payloads | Local download cache |
| `data/{SYMBOL}.csv` | Daily contract bars (`open,high,low,close,settle,volume,oi`) | Order fills, roll execution, mark-to-market |
| `data/{SYMBOL}_weighted.csv` | OI-weighted continuous daily series | Strategy signals (`SetupContext` / `BarContext`) and chart candles |

## Product Registry (`datafeed/products.json`)

Loaded at import into `datafeed.products.PRODUCTS`. Managed via `list_products()`, `get_product()`, `require_products()`, `product_costs()`, `tick_size()`, `roll_rule()`, `validate_product()`, `parse_product()`, `save_registry()`, and `reload_registry()`.

| Field | Type | Description |
| --- | --- | --- |
| `exchange` | `'CZCE' \| 'SHFE' \| 'DCE' \| 'GFEX'` | Exchange adapter selector |
| `name` / `name_zh` | `str` | English and Chinese display names |
| `start_year` | `int` | Earliest year to fetch |
| `multiplier` | `int \| float` | Contract multiplier (units per lot) |
| `tick_size` | `float` | Minimum price fluctuation |
| `margin_rate` | `float` | Initial margin ratio (fraction of notional) |
| `commission_rate` | `float` (optional) | Commission as fraction of notional |
| `commission_per_lot` | `float` (optional) | Fixed commission in CNY per lot |
| `close_today_rate` | `float >= 0` (optional) | Same-bar close-today (平今) commission rate (only with `commission_rate`; `0` = free close-today; omitted = same as `commission_rate`) |
| `close_today_per_lot` | `float >= 0` (optional) | Same-bar close-today (平今) fixed fee in CNY per lot (only with `commission_per_lot`; `0` = free close-today; omitted = same as `commission_per_lot`) |
| `main_months` | `list[int]` (optional) | Active delivery months (default `[1, 5, 9]`) |
| `roll_lead_months` | `int` (optional) | Months before delivery month to roll out (default `1`; rolls on the 1st calendar day of `delivery_month - roll_lead_months`) |

## Continuous Series (`DataManager.load_series_dataframe`)

- `weighted`: OI-weighted continuous index (`data/{SYMBOL}_weighted.csv`).
- `main`: Unadjusted dominant continuous contract stitched by `roll_mode` (`calendar` or causal `oi`).
- `main_adj`: Multiplicatively backward-adjusted roll-free main series (computed strictly from within-contract log returns, anchored to the window's final valid close).
- `m01`–`m12`: Single delivery-month continuous series.
