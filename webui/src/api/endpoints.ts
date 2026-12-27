import { api } from './client'
import type {
  AlertDelivery,
  AlertMonitor,
  AlertMonitorImportItem,
  AlertMonitorInput,
  AlertSchedule,
  AlertScheduleInput,
  Bar,
  BarSeries,
  BatchDeleteRunsResult,
  Coverage,
  DeliveryResult,
  ExchangeMeta,
  ExprEvalParams,
  ExprEvalResponse,
  FactorEvaluateParams,
  FactorInfo,
  FactorSymbolSeries,
  IndicatorInfo,
  IndicatorValues,
  JobState,
  MineCandidateSeries,
  MineRunParams,
  MiningExportParams,
  MiningExportPreview,
  MiningExportResult,
  MiningMeta,
  NotifyChannel,
  NotifyChannelInput,
  NotifyProviderInfo,
  Product,
  ProductInput,
  RollMode,
  RollPoint,
  RunDetail,
  RunPrice,
  RunSummary,
  StrategyInfo,
} from './types'

/** Every path segment goes through this, not just the ones that happen to
 * carry free-form user text today. Only `create` encoded its code, which left
 * the rule looking like a property of that one call rather than of putting a
 * value in a URL at all -- and `create`'s code is the one the *user types*,
 * so the encoded and unencoded spellings of the same product could disagree.
 * The backend validates codes to letters and digits, so nothing is broken
 * today; this is about the next identifier that is not so tidy. */
const seg = encodeURIComponent

export const productsApi = {
  list: () => api.get<Product[]>('/products'),
  get: (code: string) => api.get<Product>(`/products/${seg(code)}`),
  create: (code: string, body: ProductInput) => api.post<Product>(`/products/${seg(code)}`, body),
  update: (code: string, body: ProductInput) => api.put<Product>(`/products/${seg(code)}`, body),
  remove: (code: string, purgeData: boolean) =>
    api.del<{ deleted: string; purged_files: string[] }>(`/products/${seg(code)}?purge_data=${purgeData}`),
  bars: (code: string, start?: string, end?: string, series?: BarSeries, rollMode?: RollMode) => {
    const q = new URLSearchParams()
    if (start) q.set('start', start)
    if (end) q.set('end', end)
    if (series && series !== 'weighted') q.set('series', series)
    if (rollMode && rollMode !== 'calendar') q.set('roll_mode', rollMode)
    const qs = q.toString()
    return api.get<{ symbol: string; series?: BarSeries; bars: Bar[] }>(
      `/products/${seg(code)}/bars${qs ? `?${qs}` : ''}`,
    )
  },
  roll: (code: string, start?: string, end?: string, rollMode?: RollMode) => {
    const q = new URLSearchParams()
    if (start) q.set('start', start)
    if (end) q.set('end', end)
    if (rollMode && rollMode !== 'calendar') q.set('roll_mode', rollMode)
    const qs = q.toString()
    return api.get<{ symbol: string; roll: RollPoint[] }>(`/products/${seg(code)}/roll${qs ? `?${qs}` : ''}`)
  },
  exchanges: () => api.get<ExchangeMeta>('/meta/exchanges'),
}

export const dataApi = {
  coverage: () => api.get<Coverage[]>('/data/coverage'),
  update: (symbols: string[], force: boolean, rebuildOnly: boolean) =>
    api.post<{ job_id: string }>('/data/update', { symbols, force, rebuild_only: rebuildOnly }),
}

export const strategiesApi = {
  list: () => api.get<StrategyInfo[]>('/strategies'),
  get: (key: string) => api.get<StrategyInfo>(`/strategies/${seg(key)}`),
  reload: () =>
    api.post<{ reloaded: boolean; strategies: string[]; failed: Record<string, string> }>('/strategies/reload'),
}

export const factorsApi = {
  list: () => api.get<FactorInfo[]>('/factors'),
  get: (key: string) => api.get<FactorInfo>(`/factors/${seg(key)}`),
  reload: () =>
    api.post<{ reloaded: boolean; factors: string[]; failed: Record<string, string> }>('/factors/reload'),
  evaluate: (body: FactorEvaluateParams) => api.post<{ job_id: string; run_id: string }>('/factors/evaluate', body),
}

export const miningApi = {
  meta: () => api.get<MiningMeta>('/mining/meta'),
  run: (body: MineRunParams) => api.post<{ job_id: string; run_id: string }>('/mining/run', body),
  evalExpr: (body: ExprEvalParams) => api.post<ExprEvalResponse>('/mining/eval-expr', body),
  exportPreview: (body: MiningExportParams) => api.post<MiningExportPreview>('/mining/export/preview', body),
  exportFactor: (body: MiningExportParams) => api.post<MiningExportResult>('/mining/export', body),
}

export const indicatorsApi = {
  list: () => api.get<IndicatorInfo[]>('/indicators'),
  get: (key: string) => api.get<IndicatorInfo>(`/indicators/${seg(key)}`),
  /** `params` goes out as the same `p=name=value` token the CLI's `--param`
   * uses. The picker's params editor sets it; see chart/indicatorParams.ts. */
  values: (
    code: string,
    key: string,
    params?: Record<string, unknown>,
    start?: string,
    end?: string,
    series?: BarSeries,
    rollMode?: RollMode,
  ) => {
    const q = new URLSearchParams()
    if (start) q.set('start', start)
    if (end) q.set('end', end)
    if (series && series !== 'weighted') q.set('series', series)
    if (rollMode && rollMode !== 'calendar') q.set('roll_mode', rollMode)
    for (const [name, value] of Object.entries(params ?? {})) q.append('p', `${name}=${value}`)
    const qs = q.toString()
    return api.get<IndicatorValues>(`/products/${seg(code)}/indicators/${seg(key)}${qs ? `?${qs}` : ''}`)
  },
  reload: () =>
    api.post<{ reloaded: boolean; indicators: string[]; failed: Record<string, string> }>(
      '/indicators/reload',
    ),
}

export interface BacktestParams {
  strategy: string
  symbols: string[]
  start: string
  end: string
  cash: number
  slippage: number
  /** Strategy-parameter values, defaults included. The backtest form sends
   * the set it is showing; history stores it and refills the form from it.
   * Omitted, the engine uses the strategy's declared defaults
   * (web/schemas.py defaults this to `{}`). */
  params?: Record<string, unknown>
  roll_mode?: RollMode
  compound?: boolean
  limit_lock_pct?: number
  min_volume?: number
}

export const backtestApi = {
  start: (body: BacktestParams) => api.post<{ job_id: string; run_id: string }>('/backtest', body),
}

export interface AlertPreviewParams {
  strategy: string
  symbols: string[]
  /** Remembered overrides for this strategy; omitted, the class defaults run. */
  params?: Record<string, unknown>
  cash?: number
  start?: string
  end?: string
  roll_mode?: RollMode
  monitor_id?: string
}

export interface AlertDispatchParams {
  update_data?: boolean
  monitor_ids?: string[]
  channel_ids?: string[]
}

export const alertsApi = {
  preview: (body: AlertPreviewParams) => api.post<{ job_id: string }>('/alerts/preview', body),
  listMonitors: () => api.get<AlertMonitor[]>('/alerts/monitors'),
  createMonitor: (body: AlertMonitorInput) => api.post<AlertMonitor>('/alerts/monitors', body),
  updateMonitor: (id: string, body: AlertMonitorInput) => api.put<AlertMonitor>(`/alerts/monitors/${seg(id)}`, body),
  deleteMonitor: (id: string) => api.del<{ deleted: string }>(`/alerts/monitors/${seg(id)}`),
  importMonitors: (entries: AlertMonitorImportItem[]) =>
    api.post<{ imported: AlertMonitor[]; skipped: number }>('/alerts/monitors/import', { entries }),
  listProviders: () => api.get<NotifyProviderInfo[]>('/alerts/channels/providers'),
  listChannels: () => api.get<NotifyChannel[]>('/alerts/channels'),
  createChannel: (body: NotifyChannelInput) => api.post<NotifyChannel>('/alerts/channels', body),
  updateChannel: (id: string, body: NotifyChannelInput) => api.put<NotifyChannel>(`/alerts/channels/${seg(id)}`, body),
  deleteChannel: (id: string) => api.del<{ deleted: string }>(`/alerts/channels/${seg(id)}`),
  testChannel: (id: string) => api.post<DeliveryResult>(`/alerts/channels/${seg(id)}/test`),
  getSchedule: () => api.get<AlertSchedule>('/alerts/schedule'),
  updateSchedule: (body: AlertScheduleInput) => api.put<AlertSchedule>('/alerts/schedule', body),
  dispatch: (body?: AlertDispatchParams) => api.post<{ job_id: string }>('/alerts/dispatch', body ?? {}),
  listDeliveries: (limit = 30) => api.get<AlertDelivery[]>(`/alerts/deliveries?limit=${limit}`),
}

export const runsApi = {
  list: (kind?: string) => api.get<RunSummary[]>(`/runs${kind ? `?kind=${encodeURIComponent(kind)}` : ''}`),
  get: (id: string) => api.get<RunDetail>(`/runs/${seg(id)}`),
  price: (id: string, symbol: string) => api.get<RunPrice>(`/runs/${seg(id)}/price/${seg(symbol)}`),
  factor: (id: string, symbol: string) => api.get<FactorSymbolSeries>(`/runs/${seg(id)}/factor/${seg(symbol)}`),
  mineSeries: (id: string, candidateId: string, symbol: string) =>
    api.get<MineCandidateSeries>(`/runs/${seg(id)}/mine/${seg(candidateId)}/series/${seg(symbol)}`),
  remove: (id: string) => api.del<{ deleted: string }>(`/runs/${seg(id)}`),
  removeBatch: (ids: string[]) => api.post<BatchDeleteRunsResult>('/runs/batch-delete', { ids }),
}

export const jobsApi = {
  list: () => api.get<JobState[]>('/jobs'),
  get: (id: string) => api.get<JobState>(`/jobs/${seg(id)}`),
  cancel: (id: string) => api.post<{ cancelled: string }>(`/jobs/${seg(id)}/cancel`),
  streamUrl: (id: string) => `/api/jobs/${seg(id)}/stream`,
}
