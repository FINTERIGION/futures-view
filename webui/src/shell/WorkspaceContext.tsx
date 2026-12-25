import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import type { BarSeries } from '../api/types'
import { useStickyState } from '../hooks/useStickyState'
import {
  WorkspaceContext,
  type AlertPrefill,
  type BacktestPrefill,
  type ChartFocusRange,
  type DrawerTab,
  type FactorPrefill,
  type MineChartOverlay,
  type MinePrefill,
  type Sequenced,
  type WorkspaceState,
} from './workspaceStore'

const DRAWER_TABS: DrawerTab[] = ['alerts', 'backtest', 'factors', 'mining', 'runs']
const SERIES_RE = /^(weighted|main|main_adj|m(0[1-9]|1[0-2]))$/

function parseBarSeries(raw: string | null): BarSeries | null {
  if (!raw) return null
  const norm = raw.trim().toLowerCase()
  return SERIES_RE.test(norm) ? (norm as BarSeries) : null
}

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [searchParams, setSearchParams] = useSearchParams()

  const [stickyChartSymbol, setStickyChartSymbol] = useStickyState('chartSymbol', 'SA')
  const chartSymbol = searchParams.get('symbol') ?? stickyChartSymbol

  const [stickyChartSeries, setStickyChartSeries] = useStickyState<BarSeries>('chartSeries', 'weighted')
  const seriesParam = parseBarSeries(searchParams.get('series'))
  const chartSeries: BarSeries = seriesParam ?? (parseBarSeries(stickyChartSeries) ?? 'weighted')

  const [universe, setUniverse] = useStickyState<string[]>('universe', () => {
    try {
      const extraRaw = localStorage.getItem('ft.extraSymbols')
      const chartRaw = localStorage.getItem('ft.chartSymbol')
      if (extraRaw !== null || chartRaw !== null) {
        const extra = extraRaw ? JSON.parse(extraRaw) : []
        const chart = chartRaw ? JSON.parse(chartRaw) : chartSymbol
        const merged = Array.from(new Set([chart, ...(Array.isArray(extra) ? extra : [])].filter(Boolean)))
        if (merged.length > 0) return merged
      }
    } catch {}
    return chartSymbol ? [chartSymbol] : ['SA']
  })

  const [stickyDrawerTab, setStickyDrawerTab] = useStickyState<DrawerTab>('drawerTab', 'backtest')
  const tabParam = searchParams.get('tab')
  const drawerTab = tabParam && DRAWER_TABS.includes(tabParam as DrawerTab) ? (tabParam as DrawerTab) : stickyDrawerTab

  const [drawerCollapsed, setDrawerCollapsedRaw] = useStickyState('drawerCollapsed', false)
  const [drawerMaximized, setDrawerMaximizedRaw] = useState(false)
  const [drawerHeight, setDrawerHeight] = useStickyState('drawerHeight', 360)
  const [sidebarOpen, setSidebarOpen] = useStickyState('sidebarOpen', true)
  const [showVolume, setShowVolume] = useStickyState('showVolume', true)
  const [showFactorOverlay, setShowFactorOverlay] = useStickyState('showFactorOverlay', true)
  const [mineOverlay, setMineOverlay] = useState<MineChartOverlay | null>(null)
  const [indicators, setIndicators] = useStickyState<string[]>('indicators', [])
  const [indicatorParamsRaw, setIndicatorParamsRaw] = useStickyState<Record<string, Record<string, unknown>>>(
    'indicatorParams',
    {},
  )
  const indicatorParams = useMemo(
    () =>
      indicatorParamsRaw && typeof indicatorParamsRaw === 'object' && !Array.isArray(indicatorParamsRaw)
        ? indicatorParamsRaw
        : {},
    [indicatorParamsRaw],
  )
  const [editingProduct, setEditingProduct] = useState<string | 'new' | null>(null)
  const [chartFocus, setChartFocus] = useState<Sequenced<ChartFocusRange> | null>(null)

  const setDrawerCollapsed = useCallback(
    (v: boolean) => {
      setDrawerCollapsedRaw(v)
      if (v) setDrawerMaximizedRaw(false)
    },
    [setDrawerCollapsedRaw],
  )

  const setDrawerMaximized = useCallback(
    (v: boolean) => {
      setDrawerMaximizedRaw(v)
      if (v) setDrawerCollapsedRaw(false)
    },
    [setDrawerCollapsedRaw],
  )

  const toggleIndicator = useCallback(
    (key: string) => {
      setIndicators((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]))
    },
    [setIndicators],
  )

  const clearIndicators = useCallback(() => {
    setIndicators([])
  }, [setIndicators])

  const setIndicatorParams = useCallback(
    (key: string, overrides: Record<string, unknown>) => {
      setIndicatorParamsRaw((prev) => {
        const safe = prev && typeof prev === 'object' && !Array.isArray(prev) ? prev : {}
        const next = { ...safe }
        if (Object.keys(overrides).length > 0) next[key] = overrides
        else delete next[key]
        return next
      })
    },
    [setIndicatorParamsRaw],
  )

  const runId = searchParams.get('run')
  const factorRunId = searchParams.get('frun')
  const mineRunId = searchParams.get('mrun')

  useEffect(() => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (!next.get('symbol') && stickyChartSymbol) next.set('symbol', stickyChartSymbol)
        if (!next.get('tab')) next.set('tab', stickyDrawerTab)
        return next
      },
      { replace: true },
    )
    // One-time seed of the address bar on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const setChartSymbol = useCallback(
    (symbol: string) => {
      setStickyChartSymbol(symbol)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (symbol) next.set('symbol', symbol)
          else next.delete('symbol')
          return next
        },
        { replace: true },
      )
    },
    [setStickyChartSymbol, setSearchParams],
  )

  const setChartSeries = useCallback(
    (series: BarSeries) => {
      const nextSeries = parseBarSeries(series) ?? 'weighted'
      setStickyChartSeries(nextSeries)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (nextSeries === 'weighted') next.delete('series')
          else next.set('series', nextSeries)
          return next
        },
        { replace: true },
      )
    },
    [setStickyChartSeries, setSearchParams],
  )

  const focusChartRange = useCallback(
    (range: ChartFocusRange) => {
      setStickyChartSymbol(range.symbol)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (range.symbol) next.set('symbol', range.symbol)
          return next
        },
        { replace: true },
      )
      setChartFocus((prev) => ({ seq: (prev?.seq ?? 0) + 1, value: range }))
    },
    [setStickyChartSymbol, setSearchParams],
  )

  const toggleUniverse = useCallback(
    (symbol: string) => {
      setUniverse((prev) => (prev.includes(symbol) ? prev.filter((s) => s !== symbol) : [...prev, symbol]))
    },
    [setUniverse],
  )

  const setRunId = useCallback(
    (id: string | null, options?: { openBacktestTab?: boolean }) => {
      if (options?.openBacktestTab) {
        setStickyDrawerTab('backtest')
        setDrawerCollapsed(false)
      }
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (id) next.set('run', id)
          else next.delete('run')
          if (options?.openBacktestTab) next.set('tab', 'backtest')
          return next
        },
        { replace: true },
      )
    },
    [setStickyDrawerTab, setDrawerCollapsed, setSearchParams],
  )

  const setFactorRunId = useCallback(
    (id: string | null, options?: { openFactorTab?: boolean }) => {
      if (options?.openFactorTab) {
        setStickyDrawerTab('factors')
        setDrawerCollapsed(false)
      }
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (id) next.set('frun', id)
          else next.delete('frun')
          if (options?.openFactorTab) next.set('tab', 'factors')
          return next
        },
        { replace: true },
      )
    },
    [setStickyDrawerTab, setDrawerCollapsed, setSearchParams],
  )

  const setMineRunId = useCallback(
    (id: string | null, options?: { openMiningTab?: boolean }) => {
      if (options?.openMiningTab) {
        setStickyDrawerTab('mining')
        setDrawerCollapsed(false)
      }
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (id) next.set('mrun', id)
          else next.delete('mrun')
          if (options?.openMiningTab) next.set('tab', 'mining')
          return next
        },
        { replace: true },
      )
    },
    [setStickyDrawerTab, setDrawerCollapsed, setSearchParams],
  )

  const setDrawerTab = useCallback(
    (tab: DrawerTab) => {
      setStickyDrawerTab(tab)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          next.set('tab', tab)
          return next
        },
        { replace: true },
      )
    },
    [setStickyDrawerTab, setSearchParams],
  )

  const [backtestPrefill, setBacktestPrefill] = useState<Sequenced<BacktestPrefill> | null>(null)

  const prefillBacktest = useCallback(
    (value: BacktestPrefill, targetRunId?: string) => {
      setBacktestPrefill((p) => ({ seq: (p?.seq ?? 0) + 1, value }))
      if (value.symbols?.[0]) setStickyChartSymbol(value.symbols[0])
      if (value.symbols) setUniverse(value.symbols)
      setStickyDrawerTab('backtest')
      setDrawerCollapsed(false)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (value.symbols?.[0]) next.set('symbol', value.symbols[0])
          next.set('tab', 'backtest')
          if (targetRunId) next.set('run', targetRunId)
          return next
        },
        { replace: true },
      )
    },
    [setStickyChartSymbol, setUniverse, setStickyDrawerTab, setDrawerCollapsed, setSearchParams],
  )

  const [alertPrefill, setAlertPrefill] = useState<Sequenced<AlertPrefill> | null>(null)

  const prefillAlert = useCallback(
    (value: AlertPrefill) => {
      setAlertPrefill((p) => ({ seq: (p?.seq ?? 0) + 1, value }))
      setStickyDrawerTab('alerts')
      setDrawerCollapsed(false)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          next.set('tab', 'alerts')
          return next
        },
        { replace: true },
      )
    },
    [setStickyDrawerTab, setDrawerCollapsed, setSearchParams],
  )

  const [factorPrefill, setFactorPrefill] = useState<Sequenced<FactorPrefill> | null>(null)

  const prefillFactor = useCallback(
    (value: FactorPrefill, targetFactorRunId?: string) => {
      setFactorPrefill((p) => ({ seq: (p?.seq ?? 0) + 1, value }))
      if (value.symbols?.[0]) setStickyChartSymbol(value.symbols[0])
      if (value.symbols) setUniverse(value.symbols)
      setStickyDrawerTab('factors')
      setDrawerCollapsed(false)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (value.symbols?.[0]) next.set('symbol', value.symbols[0])
          next.set('tab', 'factors')
          if (targetFactorRunId) next.set('frun', targetFactorRunId)
          return next
        },
        { replace: true },
      )
    },
    [setStickyChartSymbol, setUniverse, setStickyDrawerTab, setDrawerCollapsed, setSearchParams],
  )

  const [minePrefill, setMinePrefill] = useState<Sequenced<MinePrefill> | null>(null)

  const prefillMine = useCallback(
    (value: MinePrefill, targetMineRunId?: string) => {
      setMinePrefill((p) => ({ seq: (p?.seq ?? 0) + 1, value }))
      if (value.symbols?.[0]) setStickyChartSymbol(value.symbols[0])
      if (value.symbols) setUniverse(value.symbols)
      setStickyDrawerTab('mining')
      setDrawerCollapsed(false)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          if (value.symbols?.[0]) next.set('symbol', value.symbols[0])
          next.set('tab', 'mining')
          if (targetMineRunId) next.set('mrun', targetMineRunId)
          return next
        },
        { replace: true },
      )
    },
    [setStickyChartSymbol, setUniverse, setStickyDrawerTab, setDrawerCollapsed, setSearchParams],
  )

  const value = useMemo<WorkspaceState>(
    () => ({
      chartSymbol,
      setChartSymbol,
      chartSeries,
      setChartSeries,
      chartFocus,
      focusChartRange,
      universe,
      setUniverse,
      toggleUniverse,
      runId,
      setRunId,
      factorRunId,
      setFactorRunId,
      mineRunId,
      setMineRunId,
      showFactorOverlay,
      setShowFactorOverlay,
      mineOverlay,
      setMineOverlay,
      drawerTab,
      setDrawerTab,
      drawerCollapsed,
      setDrawerCollapsed,
      drawerMaximized,
      setDrawerMaximized,
      drawerHeight,
      setDrawerHeight,
      sidebarOpen,
      setSidebarOpen,
      showVolume,
      setShowVolume,
      indicators,
      toggleIndicator,
      clearIndicators,
      indicatorParams,
      setIndicatorParams,
      editingProduct,
      setEditingProduct,
      backtestPrefill,
      prefillBacktest,
      alertPrefill,
      prefillAlert,
      factorPrefill,
      prefillFactor,
      minePrefill,
      prefillMine,
    }),
    [
      chartSymbol,
      setChartSymbol,
      chartSeries,
      setChartSeries,
      chartFocus,
      focusChartRange,
      universe,
      setUniverse,
      toggleUniverse,
      runId,
      setRunId,
      factorRunId,
      setFactorRunId,
      mineRunId,
      setMineRunId,
      showFactorOverlay,
      setShowFactorOverlay,
      mineOverlay,
      setMineOverlay,
      drawerTab,
      setDrawerTab,
      drawerCollapsed,
      setDrawerCollapsed,
      drawerMaximized,
      setDrawerMaximized,
      drawerHeight,
      setDrawerHeight,
      sidebarOpen,
      setSidebarOpen,
      showVolume,
      setShowVolume,
      indicators,
      toggleIndicator,
      clearIndicators,
      indicatorParams,
      setIndicatorParams,
      editingProduct,
      backtestPrefill,
      prefillBacktest,
      alertPrefill,
      prefillAlert,
      factorPrefill,
      prefillFactor,
      minePrefill,
      prefillMine,
    ],
  )

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>
}
