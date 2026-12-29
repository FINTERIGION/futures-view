// Shapes mirror what the FastAPI backend actually returns (see web/routers/*.py
// and web/serialize.py on the Python side). Kept loose (optional fields,
// index signatures for metrics) rather than a strict 1:1 mirror, because the
// engine's own metrics dict (core/metrics.py) is the source of truth and this
// layer should not have to change every time a field is added there.

export interface ProductCosts {
  multiplier: number
  margin_rate: number
  commission_mode: 'rate' | 'per_lot'
  commission_rate: number | null
  commission_per_lot: number | null
  close_today_rate?: number | null
  close_today_per_lot?: number | null
}

export interface RollRule {
  main_months: number[]
  lead_months: number
}

export interface Coverage {
  symbol: string
  has_data: boolean
  n_rows: number
  first_date: string | null
  last_date: string | null
  last_refresh: string | null
  stale_keys: string[]
}

export interface Product {
  code: string
  exchange: string
  name: string
  name_zh: string
  start_year: number
  multiplier: number
  tick_size: number
  margin_rate?: number
  commission_rate?: number | null
  commission_per_lot?: number | null
  close_today_rate?: number | null
  close_today_per_lot?: number | null
  main_months?: number[]
  roll_lead_months?: number
  costs: ProductCosts
  roll: RollRule
  coverage: Coverage
}

export interface ProductInput {
  exchange: string
  name: string
  name_zh: string
  start_year: number
  multiplier: number
  tick_size: number
  margin_rate?: number | null
  commission_rate?: number | null
  commission_per_lot?: number | null
  close_today_rate?: number | null
  close_today_per_lot?: number | null
  main_months?: number[] | null
  roll_lead_months?: number | null
}

export interface ExchangeMeta {
  exchanges: string[]
  default_main_months: number[]
  default_roll_lead_months: number
}

export type BarSeries = 'weighted' | 'main' | 'main_adj' | `m${string}`
export type RollMode = 'calendar' | 'oi'

export interface Bar {
  date: string
  open: number | null
  high: number | null
  low: number | null
  close: number | null
  settle: number | null
  oi: number | null
  volume: number | null
  contract?: string
}

export interface RollPoint {
  date: string
  contract: string
  close: number
}

// -------------------------------------------------------------------------

export interface SpaceSpec {
  kind: 'int' | 'float' | 'categorical' | 'str'
  low?: number
  high?: number
  step?: number | null
  log?: boolean
  choices?: unknown[]
  max_length?: number
  allow_empty?: boolean
}

export interface StrategyInfo {
  key: string
  class_name: string
  module: string
  file: string
  docstring: string
  params: Record<string, unknown>
  /** The tunable params and their ranges: exactly what the backtest form
   * edits. A param left out runs at its default. */
  space: Record<string, SpaceSpec>
  space_error: string | null
  /** Optional validated list of recommended product codes declared on the strategy. */
  recommended_symbols?: string[]
  /** Why this entry cannot run: its module failed to import, its class
   * clashed with another's short name, or a declaration could not be read.
   * Non-empty means the form offers it disabled, with these messages. */
  errors: string[]
}

export type FactorMode = 'cs' | 'ts'
export type FactorCombineMethod = 'weighted' | 'icir_weighted' | 'orthogonal'
export type FactorWeighting = 'inv_vol' | 'equal'
export type FactorPreprocess = 'auto' | 'rank' | 'zscore' | 'forecast' | 'ts_zscore' | 'ts_rank' | 'sign' | 'raw'

export interface FactorInfo {
  key: string
  label: string
  category: string
  mode: 'cs' | 'ts' | 'both'
  direction: number
  class_name: string
  module: string
  file: string
  docstring: string
  params: Record<string, unknown>
  space: Record<string, SpaceSpec>
  space_error: string | null
  recommended_symbols?: string[]
  errors: string[]
}

export interface FactorItemInput {
  key: string
  weight: number
  params?: Record<string, unknown>
}

export interface FactorEvaluateParams {
  factors: FactorItemInput[]
  symbols: string[]
  start: string
  end: string
  roll_mode?: RollMode
  mode: FactorMode
  preprocess?: FactorPreprocess
  combine_method?: FactorCombineMethod
  horizons?: number[]
  rebalance_days?: number
  n_quantiles?: number
  weighting?: FactorWeighting
  vol_window?: number
  cost_bps?: number
  buffer?: number
  ts_threshold?: number
  check_library_corr?: boolean
}

export interface FactorDecayRow {
  horizon: number
  rank_ic_mean: number | null
  rank_icir: number | null
  nw_tstat: number | null
  ls_ann_return: number | null
  ls_sharpe: number | null
}

export interface FactorQuantileRow {
  quantile: number
  label: string
  metrics: Metrics
  equity: (number | null)[]
}

export interface FactorYearRow {
  year: number
  n_bars: number
  rank_ic_mean: number | null
  rank_icir: number | null
  ann_return: number | null
  total_return: number | null
  sharpe_ratio: number | null
  max_drawdown: number | null
  avg_coverage: number
}

export interface FactorComponentStat {
  id?: string
  key: string
  label: string
  weight: number
  params: Record<string, unknown>
  rank_ic_mean: number | null
  rank_icir: number | null
  ann_return: number | null
  sharpe_ratio: number | null
  max_drawdown: number | null
  ann_turnover: number | null
}

export interface FactorLibraryCorrRow {
  key: string
  label: string
  category: string
  signal_corr: number | null
  ic_corr: number | null
  redundant: boolean
}

export interface FactorReport {
  mode: FactorMode
  factors: Array<{ key: string; label: string; weight: number; params: Record<string, unknown> }>
  combine_method: FactorCombineMethod
  preprocess: FactorPreprocess
  rebalance_days: number
  weighting: FactorWeighting
  vol_window: number
  cost_bps: number
  buffer: number
  ts_threshold?: number
  summary: Metrics
  ic_series: {
    dates: string[]
    rank_ic: (number | null)[]
    rolling_ic: (number | null)[]
    cum_rank_ic: (number | null)[]
  }
  decay: FactorDecayRow[]
  quantiles: FactorQuantileRow[]
  portfolio: {
    dates: string[]
    gross_equity: (number | null)[]
    net_equity: (number | null)[]
    gross_metrics: Metrics
    net_metrics: Metrics
  }
  autocorr: Record<string, number | null>
  coverage_series: number[]
  by_year: FactorYearRow[]
  by_symbol: Array<Record<string, unknown>>
  component_stats: FactorComponentStat[]
  corr_matrix: {
    keys: string[]
    signal_corr: (number | null)[][]
    ic_corr: (number | null)[][]
  } | null
  library_corr: FactorLibraryCorrRow[] | null
}

export interface FactorSymbolSeries {
  symbol: string
  dates: string[]
  raw: (number | null)[]
  signal: (number | null)[]
}

// -------------------------------------------------------------------------
// Factor Mining
// -------------------------------------------------------------------------

export type MineMethod = 'template' | 'gp' | 'hybrid'
export type MineSplitMode = 'holdout' | 'walk_forward'
export type MineObjective = 'icir' | 'sharpe' | 'ic' | 'composite'
export type MineFeatureGroup = 'ohlc' | 'flow' | 'term_structure'
export type MineOpGroup = 'trend' | 'extremes' | 'volatility_corr' | 'cross_section' | 'math'
export type MineCandidateStatus = 'passed' | 'oos_decay' | 'high_corr' | 'high_turnover'

export interface MiningFeatureMeta {
  name: string
  label_zh: string
  label_en: string
  desc_zh: string
  desc_en: string
}

export interface MiningOpMeta {
  name: string
  label_zh: string
  label_en: string
  signature: string
  arg_types: string[]
  min_window: number
  max_window: number
  cs_only: boolean
  infix: string | null
}

export interface MiningMeta {
  feature_groups: Array<{
    key: MineFeatureGroup
    label_zh: string
    label_en: string
    features: MiningFeatureMeta[]
  }>
  op_groups: Array<{
    key: MineOpGroup
    label_zh: string
    label_en: string
    cs_only: boolean
    ops: MiningOpMeta[]
  }>
  default_windows: number[]
  window_presets: Record<string, number[]>
  protected_keys: string[]
}

export interface MineRunParams {
  symbols: string[]
  start: string
  end: string
  roll_mode?: RollMode
  mode: FactorMode
  method: MineMethod
  split_mode?: MineSplitMode
  train_ratio?: number
  val_ratio?: number
  val_start?: string | null
  oos_start?: string | null
  feature_groups?: MineFeatureGroup[]
  op_groups?: MineOpGroup[]
  windows?: number[]
  horizon?: number
  rebalance_days?: number
  preprocess?: FactorPreprocess
  cost_bps?: number
  vol_window?: number
  ts_threshold?: number
  objective?: MineObjective
  max_corr?: number
  exclude_library_redundant?: boolean
  use_pool_orthogonal?: boolean
  max_depth?: number
  max_nodes?: number
  max_turnover?: number
  parsimony?: number
  population_size?: number
  generations?: number
  seed?: number
  top_k?: number
  custom_seeds?: string[]
}

export interface ExprEvalParams {
  expr: string
  symbols: string[]
  start: string
  end: string
  roll_mode?: RollMode
  mode: FactorMode
  split_mode?: MineSplitMode
  train_ratio?: number
  val_ratio?: number
  val_start?: string | null
  oos_start?: string | null
  horizon?: number
  rebalance_days?: number
  preprocess?: FactorPreprocess
  cost_bps?: number
  vol_window?: number
  ts_threshold?: number
  direction?: 1 | -1
  preview_symbol?: string
}

export interface MiningExportParams {
  key: string
  expr: string
  label?: string
  category?: 'momentum' | 'carry' | 'volatility' | 'flow' | 'mean_reversion' | 'custom'
  mode?: 'cs' | 'ts' | 'both'
  direction?: 1 | -1
  parameterize_windows?: boolean
  overwrite_custom?: boolean
  description?: string
}

export interface MiningExportPreview {
  key: string
  class_name: string
  filename: string
  expr: string
  params: Record<string, number>
  code: string
  exists: boolean
}

export interface MiningExportResult {
  exported: boolean
  key: string
  class_name: string
  filename: string
  params: Record<string, number>
  factors: string[]
  failed: Record<string, string>
}

export interface MineSplitSummary {
  split_mode: MineSplitMode
  embargo: number
  n_bars: number
  train_bars: number
  val_bars: number
  oos_bars: number
  train_start: string
  train_end: string
  val_start: string
  val_end: string
  oos_start: string
  oos_end: string
  folds: Array<{
    fold: number
    train_start: string
    train_end: string
    val_start: string
    val_end: string
  }>
}

export interface MineSegmentMetrics {
  rank_ic_mean: number | null
  rank_icir: number | null
  nw_tstat: number | null
  win_rate: number | null
  net_sharpe: number | null
  ann_return: number | null
  max_drawdown: number | null
  ann_turnover: number | null
  coverage_pct: number
}

export interface MineAstNode {
  kind: 'feature' | 'window' | 'scalar' | 'op'
  name?: string
  op?: string
  value?: number
  label_zh?: string
  label_en?: string
  args?: MineAstNode[]
}

export interface MineCandidate {
  id: string
  rank: number
  expr: string
  direction: 1 | -1
  source: string
  status: MineCandidateStatus
  explanation_zh: string
  explanation_en: string
  ast: MineAstNode
  stats: {
    nodes: number
    depth: number
    max_lookback: number
    features: string[]
    ops: string[]
  }
  train: MineSegmentMetrics
  val: MineSegmentMetrics
  oos: MineSegmentMetrics
  oos_retention: number | null
  fdr_q: number | null
  max_lib_corr: number
  max_lib_key: string | null
  most_similar_lib: Array<{
    key: string
    label: string
    category: string
    signal_corr: number
    redundant: boolean
  }>
  equity: (number | null)[]
  by_year: Array<{
    year: number
    rank_ic_mean: number | null
    rank_icir: number | null
    ann_return: number | null
    sharpe_ratio: number | null
  }>
}

export interface MineEvolutionPoint {
  gen: number
  label: string
  evaluated: number
  cache_hit_rate: number
  train_best: number | null
  val_best: number | null
  val_top5?: number | null
  val_median: number | null
}

export interface MineReport {
  mode: FactorMode
  method: MineMethod
  horizon: number
  rebalance_days: number
  preprocess: FactorPreprocess
  cost_bps: number
  ts_threshold: number
  objective: MineObjective
  max_corr: number
  splits: MineSplitSummary
  summary: Metrics
  evolution: MineEvolutionPoint[]
  candidates: MineCandidate[]
  pool_composite: {
    n_factors: number
    dates: string[]
    equity: (number | null)[]
    train: Partial<MineSegmentMetrics>
    val: Partial<MineSegmentMetrics>
    oos: Partial<MineSegmentMetrics>
  }
  corr_matrices: {
    pool_keys: string[]
    pool_corr: (number | null)[][]
    library_keys: string[]
    library_corr: (number | null)[][]
  }
}

export interface MineCandidateSeries {
  symbol: string
  candidate_id: string
  expr: string
  direction: 1 | -1
  dates: string[]
  raw: (number | null)[]
  signal: (number | null)[]
  splits?: MineSplitSummary | null
}

export interface ExprEvalResponse {
  splits: MineSplitSummary
  dates: string[]
  candidate: MineCandidate
  preview_series?: FactorSymbolSeries
}

// -------------------------------------------------------------------------

/** How one of an indicator's series should be drawn.
 *
 * `color` is the author's *declaration*, not a resolved colour: a number is a
 * slot in the categorical palette, a bare word is a semantic token, a `#hex`
 * is a literal, and a pair is the `>= 0` / `< 0` colours of a sign-coloured
 * bar. `resolveColor` (charts/indicatorColor.ts) turns it into a hex against
 * the live theme -- the panel flips light/dark with no refetch, so a colour
 * resolved server-side would be stale the moment the user toggled it. */
export interface IndicatorOutput {
  key: string
  label: string
  kind: 'line' | 'bar' | 'area'
  color: number | string | [number | string, number | string] | null
  style: 'solid' | 'dashed' | 'dotted'
}

export interface IndicatorInfo {
  key: string
  label: string
  class_name: string
  module: string
  file: string
  docstring: string
  /** `'main'` draws over the candles; `'sub'` gets its own stacked pane. */
  pane: 'main' | 'sub'
  precision: number
  /** Sub-pane y-axis bounds; `null` autoscales. Either end may be `null`. */
  value_range: { min: number | null; max: number | null } | null
  guides: number[]
  outputs: IndicatorOutput[]
  params: Record<string, unknown>
  space: Record<string, SpaceSpec>
  space_error: string | null
  /** Problems with the class's declaration, or the import error for a module
   * that would not load. A non-empty list means the picker shows it disabled
   * rather than dropping it silently. */
  errors: string[]
}

export interface IndicatorSeries {
  values: (number | null)[]
  /** Index of the first non-null value -- the end of the warmup. `null` when
   * the whole series is null, i.e. the window is longer than the loaded
   * range, which the UI reports rather than drawing an empty pane. */
  valid_from: number | null
}

export interface IndicatorValues {
  symbol: string
  series?: string
  indicator: string
  params: Record<string, unknown>
  /** Values carry their own dates so the chart aligns by date, not position. */
  dates: string[]
  outputs: Record<string, IndicatorSeries>
}

// -------------------------------------------------------------------------

export type Metrics = Record<string, unknown>

export interface EquityRecord {
  date: string
  equity: number
  daily_return: number
  margin_used: number
  available: number
  position: Record<string, number>
}

export interface TradeLog {
  trade_id: number
  open_date: string
  close_date: string | null
  direction: string
  symbol: string
  contract: string
  contracts: string
  n_rolls: number
  open_price: number
  close_price: number | null
  size: number
  gross_pnl: number
  commission: number
  net_pnl: number
  margin_used: number
  traded_notional?: number
  open_at_end: number | boolean
  forced: number | boolean
  exit_reason: string | null
  open_bar: number
  close_bar: number | null
}

export interface BacktestConfig {
  roll_mode?: RollMode
  limit_lock_pct?: number
  min_volume?: number
  mode?: FactorMode
  preprocess?: FactorPreprocess
  combine_method?: FactorCombineMethod
  horizons?: number[]
  rebalance_days?: number
  n_quantiles?: number
  weighting?: FactorWeighting
  vol_window?: number
  cost_bps?: number
  buffer?: number
  ts_threshold?: number
  check_library_corr?: boolean
  // Mining run config fields
  method?: MineMethod
  split_mode?: MineSplitMode
  train_ratio?: number
  val_ratio?: number
  val_start?: string | null
  oos_start?: string | null
  feature_groups?: MineFeatureGroup[]
  op_groups?: MineOpGroup[]
  windows?: number[]
  horizon?: number
  objective?: MineObjective
  max_corr?: number
  exclude_library_redundant?: boolean
  use_pool_orthogonal?: boolean
  max_depth?: number
  max_nodes?: number
  max_turnover?: number
  parsimony?: number
  population_size?: number
  generations?: number
  seed?: number
  top_k?: number
  custom_seeds?: string[]
}

export type RunKind = 'backtest' | 'factor' | 'mine'

export interface BatchDeleteRunsResult {
  deleted: string[]
  skipped_running: string[]
  not_found: string[]
}

export interface RunSummary {
  id: string
  kind: string
  created_at: number
  strategy: string | null
  symbols: string[]
  start: string | null
  end: string | null
  cash: number | null
  slippage: number | null
  status: string
  params: Record<string, unknown>
  config?: BacktestConfig
  metrics: Metrics | null
  error: string | null
}

export interface RunDetail extends RunSummary {
  equity_records: EquityRecord[]
  trade_logs: TradeLog[]
  deferred: Record<string, number>
  symbols_with_price: string[]
  factor_report?: FactorReport | null
  symbols_with_factor?: string[]
  mine_report?: MineReport | null
}

export interface RunPrice {
  symbol: string
  dates: string[]
  open: (number | null)[]
  high: (number | null)[]
  low: (number | null)[]
  close: (number | null)[]
  volume: (number | null)[]
  oi: (number | null)[]
  signals: Array<{ date: string; price: number; direction: string; size: number; comm: number; symbol: string }>
}

// -------------------------------------------------------------------------

export type AlertHolding = 'flat' | 'long' | 'short'

export type AlertOperation =
  | 'flat'
  | 'hold'
  | 'open_long'
  | 'open_short'
  | 'close'
  | 'reverse'
  | 'add'
  | 'reduce'

export interface AlertLevel {
  price: number | null
  distance: number | null
}

export interface AlertRollInfo {
  status: 'due' | 'upcoming'
  from_contract: string
  to_contract: string
  roll_date: string
  days_left: number
}

export interface AlertSymbolRow {
  symbol: string
  contract: string
  holding?: AlertHolding
  held_lots?: number
  delta_lots?: number
  target_lots?: number
  est_margin?: number | null
  operation: AlertOperation
  entry_price?: number | null
  last_price?: number | null
  stop: AlertLevel
  take_profit: AlertLevel
  roll?: AlertRollInfo | null
}

export interface AlertSnapshot {
  asof: string | null
  blown_up: boolean
  roll_mode?: RollMode
  ref_cash?: number
  equity?: number
  margin_used?: number
  available?: number
  symbols: AlertSymbolRow[]
}

export interface AlertMonitor {
  id: string
  name: string
  strategy: string
  symbols: string[]
  params: Record<string, unknown>
  cash?: number
  start?: string | null
  roll_mode?: RollMode
  notify_enabled: boolean
  created_at: number
  updated_at: number
  last_snapshot: AlertSnapshot | null
  last_checked_at: number | null
  last_error: string | null
}

export interface AlertMonitorInput {
  name?: string
  strategy: string
  symbols: string[]
  params?: Record<string, unknown>
  cash?: number
  start?: string | null
  roll_mode?: RollMode
  notify_enabled?: boolean
}

export interface AlertMonitorImportItem {
  id?: string
  name?: string
  strategy: string
  symbols: string[]
  params?: Record<string, unknown>
  cash?: number
  start?: string | null
  roll_mode?: RollMode
  notify_enabled?: boolean
  created_at?: number
}

export type NotifyChannelKind = 'telegram' | 'webhook' | (string & {})

export interface NotifyProviderInfo {
  kind: NotifyChannelKind
  label: string
  label_zh: string
}

export interface NotifyChannel {
  id: string
  kind: NotifyChannelKind
  name: string
  enabled: boolean
  config: Record<string, unknown>
  created_at: number
  updated_at: number
}

export interface NotifyChannelInput {
  kind: NotifyChannelKind
  name: string
  enabled: boolean
  config: Record<string, unknown>
}

export interface AlertSchedule {
  enabled: boolean
  times: string[]
  timezone: string
  weekdays_only: boolean
  update_data: boolean
  language: 'zh' | 'en'
  next_run_at: string | null
  server_now: string
  scheduler_running: boolean
}

export interface AlertScheduleInput {
  enabled: boolean
  times: string[]
  timezone: string
  weekdays_only: boolean
  update_data: boolean
  language: 'zh' | 'en'
}

export interface DeliveryResult {
  channel_id: string
  channel_name: string
  kind: string
  ok: boolean
  detail: string
  status_code: number | null
}

export interface AlertDelivery {
  id: string
  trigger: string
  scheduled_slot: string | null
  created_at: number
  finished_at: number | null
  status: 'running' | 'ok' | 'partial' | 'error' | 'skipped' | 'cancelled' | 'interrupted' | string
  monitor_count: number
  symbols_updated: string[]
  data_warnings: string[]
  results: DeliveryResult[]
  summary: string | null
  error: string | null
}

export interface JobState {
  id: string
  kind: string
  status: 'queued' | 'running' | 'done' | 'error' | 'cancelled'
  progress: number
  message: string
  error: string | null
  created_at: number
  started_at: number | null
  finished_at: number | null
  cancel_requested: boolean
  result?: unknown
}

