import { createContext, useContext } from 'react'
import type {
  BarSeries,
  FactorCombineMethod,
  FactorItemInput,
  FactorMode,
  FactorPreprocess,
  FactorWeighting,
  MineFeatureGroup,
  MineMethod,
  MineObjective,
  MineOpGroup,
  MineSplitMode,
  RollMode,
} from '../api/types'

export type DrawerTab = 'alerts' | 'backtest' | 'factors' | 'mining' | 'runs'

export interface BacktestPrefill {
  strategy: string
  symbols?: string[]
  start?: string
  end?: string
  cash?: number
  slippage?: number
  roll_mode?: RollMode
  limit_lock_pct?: number
  min_volume?: number
  params: Record<string, unknown>
}

export interface AlertPrefill {
  strategy: string
  symbols: string[]
  params: Record<string, unknown>
  cash?: number
  start?: string | null
  roll_mode?: RollMode
}

export interface FactorPrefill {
  factors: FactorItemInput[]
  symbols?: string[]
  start?: string
  end?: string
  roll_mode?: RollMode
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
}

export interface MinePrefill {
  symbols?: string[]
  start?: string
  end?: string
  roll_mode?: RollMode
  mode?: FactorMode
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
  rebalance_days?: number
  preprocess?: FactorPreprocess
  cost_bps?: number
  ts_threshold?: number
  objective?: MineObjective
  max_corr?: number
  exclude_library_redundant?: boolean
  use_pool_orthogonal?: boolean
  max_depth?: number
  population_size?: number
  generations?: number
  seed?: number
  top_k?: number
  custom_seeds?: string[]
}

export type MineChartOverlay =
  | {
      source: 'run'
      runId: string
      candidateId: string
      expr: string
      direction: 1 | -1
      mode: FactorMode
      rollMode?: RollMode
      symbols: string[]
      start: string
      end: string
      splits?: { valStart?: string; oosStart?: string }
    }
  | {
      source: 'sandbox'
      expr: string
      direction: 1 | -1
      mode: FactorMode
      preprocess: FactorPreprocess
      rollMode: RollMode
      horizon: number
      rebalanceDays: number
      costBps: number
      tsThreshold: number
      splitMode: MineSplitMode
      trainRatio: number
      valRatio: number
      valStart?: string | null
      oosStart?: string | null
      symbols: string[]
      start: string
      end: string
      splits?: { valStart?: string; oosStart?: string }
    }

export interface ChartFocusRange {
  symbol: string
  startDate: string
  endDate: string
}

export interface Sequenced<T> {
  seq: number
  value: T
}

export interface WorkspaceState {
  chartSymbol: string
  setChartSymbol: (symbol: string) => void

  chartSeries: BarSeries
  setChartSeries: (series: BarSeries) => void

  chartFocus: Sequenced<ChartFocusRange> | null
  focusChartRange: (range: ChartFocusRange) => void

  universe: string[]
  setUniverse: (symbols: string[] | ((prev: string[]) => string[])) => void
  toggleUniverse: (symbol: string) => void

  runId: string | null
  setRunId: (id: string | null, options?: { openBacktestTab?: boolean }) => void

  factorRunId: string | null
  setFactorRunId: (id: string | null, options?: { openFactorTab?: boolean }) => void

  mineRunId: string | null
  setMineRunId: (id: string | null, options?: { openMiningTab?: boolean }) => void

  showFactorOverlay: boolean
  setShowFactorOverlay: (v: boolean) => void

  mineOverlay: MineChartOverlay | null
  setMineOverlay: (overlay: MineChartOverlay | null) => void

  drawerTab: DrawerTab
  setDrawerTab: (tab: DrawerTab) => void
  drawerCollapsed: boolean
  setDrawerCollapsed: (v: boolean) => void
  drawerMaximized: boolean
  setDrawerMaximized: (v: boolean) => void
  drawerHeight: number
  setDrawerHeight: (h: number) => void

  sidebarOpen: boolean
  setSidebarOpen: (v: boolean) => void

  showVolume: boolean
  setShowVolume: (v: boolean) => void

  indicators: string[]
  toggleIndicator: (key: string) => void
  clearIndicators: () => void

  indicatorParams: Record<string, Record<string, unknown>>
  setIndicatorParams: (key: string, overrides: Record<string, unknown>) => void

  editingProduct: string | 'new' | null
  setEditingProduct: (code: string | 'new' | null) => void

  backtestPrefill: Sequenced<BacktestPrefill> | null
  prefillBacktest: (value: BacktestPrefill, runId?: string) => void

  alertPrefill: Sequenced<AlertPrefill> | null
  prefillAlert: (value: AlertPrefill) => void

  factorPrefill: Sequenced<FactorPrefill> | null
  prefillFactor: (value: FactorPrefill, factorRunId?: string) => void

  minePrefill: Sequenced<MinePrefill> | null
  prefillMine: (value: MinePrefill, mineRunId?: string) => void
}

export const WorkspaceContext = createContext<WorkspaceState | null>(null)

export function useOptionalWorkspace(): WorkspaceState | null {
  return useContext(WorkspaceContext)
}

export function useWorkspace(): WorkspaceState {
  const ctx = useContext(WorkspaceContext)
  if (!ctx) throw new Error('useWorkspace must be used within a WorkspaceProvider')
  return ctx
}
