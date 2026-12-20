import { useQueries, useQuery } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiError, errorMessage } from '../api/client'
import { dataApi, indicatorsApi, productsApi, runsApi } from '../api/endpoints'
import type { IndicatorInfo, IndicatorValues, RunDetail } from '../api/types'
import { nearestCategory } from '../charts/align'
import {
  MAX_SUB_PANES,
  superChartOption,
  type ChartTooltipLabels,
  type IndicatorLayer,
  type PaneKey,
} from '../charts/superChartOption'
import { EChart, type ZoomCommand } from '../components/EChart'
import { Icon } from '../components/Icon'
import { useToast } from '../components/toastStore'
import { useJobSlot } from '../shell/jobsStore'
import { useWorkspace } from '../shell/workspaceStore'
import { useIsDarkMode } from '../theme/useIsDarkMode'
import { ChartToolbar, type ChartRangeKey } from './ChartToolbar'
import { activeOverrides } from './indicatorParams'

const RANGE_MONTHS: Record<Exclude<ChartRangeKey, 'all'>, number> = {
  '3m': 3,
  '6m': 6,
  '1y': 12,
  '3y': 36,
}

function subtractMonths(isoDate: string, months: number): string {
  const [y, m, d] = isoDate.split('-').map(Number)
  if (!Number.isFinite(y) || !Number.isFinite(m) || !Number.isFinite(d)) return isoDate
  const totalMonths = y * 12 + (m - 1) - months
  const targetYear = Math.floor(totalMonths / 12)
  const targetMonth = ((totalMonths % 12) + 12) % 12
  const maxDay = new Date(Date.UTC(targetYear, targetMonth + 1, 0)).getUTCDate()
  const targetDay = Math.min(d, maxDay)
  return `${targetYear}-${String(targetMonth + 1).padStart(2, '0')}-${String(targetDay).padStart(2, '0')}`
}

function combineIndicatorQueries(results: Array<{ data: IndicatorValues | undefined; error: Error | null }>) {
  return results.map((r) => ({ data: r.data, error: r.error }))
}

function dateWindowToPercent(dates: string[], startDate: string, endDate: string, padBars: number): { start: number; end: number } | null {
  if (dates.length === 0) return null
  const sCat = nearestCategory(dates, startDate, 'ceil') ?? dates[0]
  const eCat = nearestCategory(dates, endDate, 'floor') ?? dates[dates.length - 1]
  const sIdx = Math.max(0, dates.indexOf(sCat) - padBars)
  const eIdx = Math.min(dates.length - 1, Math.max(sIdx, dates.indexOf(eCat)) + padBars)
  const last = Math.max(1, dates.length - 1)
  return {
    start: (sIdx / last) * 100,
    end: (eIdx / last) * 100,
  }
}

export function SuperChart() {
  const { t, i18n } = useTranslation()
  const dark = useIsDarkMode()
  const toast = useToast()
  const dataJob = useJobSlot('data')
  const {
    chartSymbol,
    setChartSymbol,
    chartSeries,
    setChartSeries,
    chartFocus,
    showVolume,
    indicators,
    indicatorParams,
    setIndicatorParams,
    runId,
    setRunId,
    factorRunId,
    setFactorRunId,
    showFactorOverlay,
  } = useWorkspace()

  const [zoomCommand, setZoomCommand] = useState<ZoomCommand | null>(null)
  const [activeRange, setActiveRange] = useState<ChartRangeKey | null>('all')
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null)
  const [downloading, setDownloading] = useState(false)
  const zoomSeqRef = useRef(0)
  const appliedFocusSeqRef = useRef(0)
  const barsLenRef = useRef(0)
  const lastProgrammaticZoomRef = useRef<{ start: number; end: number } | null>(null)

  const { data: products } = useQuery({ queryKey: ['products'], queryFn: productsApi.list })
  const chartedProduct = useMemo(
    () => products?.find((p) => p.code === chartSymbol),
    [products, chartSymbol],
  )

  const { data: catalog } = useQuery({
    queryKey: ['indicators'],
    queryFn: indicatorsApi.list,
    staleTime: 5 * 60 * 1000,
  })

  const selected: IndicatorInfo[] = useMemo(
    () =>
      (indicators ?? [])
        .map((key) => (catalog ?? []).find((c) => c.key === key))
        .filter((info): info is IndicatorInfo => Boolean(info) && info!.errors.length === 0),
    [indicators, catalog],
  )

  const overridesOf = (info: IndicatorInfo) => activeOverrides(info, indicatorParams[info.key])
  const indicatorQueries = useMemo(
    () =>
      selected.map((info) => {
        const params = activeOverrides(info, indicatorParams[info.key])
        return {
          queryKey: ['indicator', chartSymbol, chartSeries, info.key, params],
          queryFn: () =>
            chartSeries === 'weighted'
              ? indicatorsApi.values(chartSymbol, info.key, params)
              : indicatorsApi.values(chartSymbol, info.key, params, undefined, undefined, chartSeries),
          enabled: Boolean(chartSymbol),
          staleTime: 5 * 60 * 1000,
          retry: false,
        }
      }),
    [selected, indicatorParams, chartSymbol, chartSeries],
  )
  const values = useQueries({ queries: indicatorQueries, combine: combineIndicatorQueries })

  const layers: IndicatorLayer[] = useMemo(
    () =>
      selected.map((info, i) => ({
        info,
        params: { ...info.params, ...activeOverrides(info, indicatorParams[info.key]) },
        values: values[i]?.data ?? null,
      })),
    [selected, indicatorParams, values],
  )

  const failed = selected
    .map((info, i) => ({ info, error: values[i]?.error ?? null }))
    .filter((e) => e.error !== null)

  const { data: factorRun, error: factorRunError } = useQuery<RunDetail>({
    queryKey: ['run', factorRunId],
    queryFn: () => runsApi.get(factorRunId as string),
    enabled: factorRunId !== null && showFactorOverlay,
    staleTime: 5 * 60 * 1000,
    retry: false,
  })

  useEffect(() => {
    if (factorRunError instanceof ApiError && factorRunError.status === 404) setFactorRunId(null)
  }, [factorRunError, setFactorRunId])

  const symbolHasFactor = Boolean(
    showFactorOverlay &&
      factorRun?.kind === 'factor' &&
      factorRun.symbols_with_factor?.includes(chartSymbol),
  )
  const { data: factorSeries } = useQuery({
    queryKey: ['run-factor', factorRunId, chartSymbol],
    queryFn: () => runsApi.factor(factorRunId as string, chartSymbol),
    enabled: factorRunId !== null && symbolHasFactor,
    staleTime: 5 * 60 * 1000,
  })

  const factorOverlay = useMemo(() => {
    if (!symbolHasFactor || !factorSeries) return null
    const name = factorRun?.strategy ?? 'Factor'
    return {
      label: `Factor: ${name}`,
      dates: factorSeries.dates,
      signal: factorSeries.signal,
    }
  }, [symbolHasFactor, factorSeries, factorRun?.strategy])

  const subPanes = useMemo(
    () => selected.filter((info) => info.pane === 'sub').map((info) => `ind:${info.key}` as PaneKey),
    [selected],
  )
  const allPanes: PaneKey[] = useMemo(
    () => [
      ...(showVolume ? (['volume'] as PaneKey[]) : []),
      ...subPanes.slice(0, MAX_SUB_PANES),
      ...(factorOverlay ? (['factor:active'] as PaneKey[]) : []),
    ],
    [showVolume, subPanes, factorOverlay],
  )
  const hiddenPanes = Math.max(0, subPanes.length - MAX_SUB_PANES)

  const starved = layers
    .filter((l) => l.values && Object.values(l.values.outputs).every((o) => o.valid_from === null))
    .map((l) => l.info.label)

  const { data: barsData, isLoading: barsLoading, error: barsError } = useQuery({
    queryKey: ['product-bars', chartSymbol, chartSeries],
    queryFn: () =>
      chartSeries === 'weighted'
        ? productsApi.bars(chartSymbol)
        : productsApi.bars(chartSymbol, undefined, undefined, chartSeries),
    enabled: Boolean(chartSymbol),
    staleTime: 5 * 60 * 1000,
    retry: false,
  })
  const { data: rollData } = useQuery({
    queryKey: ['product-roll', chartSymbol],
    queryFn: () => productsApi.roll(chartSymbol),
    enabled: Boolean(chartSymbol) && chartSeries === 'weighted',
    staleTime: 5 * 60 * 1000,
  })

  const { data: run, error: runError } = useQuery<RunDetail>({
    queryKey: ['run', runId],
    queryFn: () => runsApi.get(runId as string),
    enabled: runId !== null,
    staleTime: 5 * 60 * 1000,
    retry: false,
  })

  useEffect(() => {
    if (runError instanceof ApiError && runError.status === 404) setRunId(null)
  }, [runError, setRunId])

  const symbolHasPrice = Boolean(run?.symbols_with_price.includes(chartSymbol))
  const { data: price } = useQuery({
    queryKey: ['run-price', runId, chartSymbol],
    queryFn: () => runsApi.price(runId as string, chartSymbol),
    enabled: runId !== null && symbolHasPrice,
    staleTime: 5 * 60 * 1000,
  })

  const runStart = run?.start ?? null
  const runEnd = run?.end ?? null
  const runWindow = useMemo(
    () => (runStart && runEnd ? { start: runStart, end: runEnd } : null),
    [runStart, runEnd],
  )
  const activeFactorRun = showFactorOverlay && factorRun?.kind === 'factor' ? factorRun : null
  const factorStart = activeFactorRun?.start ?? null
  const factorEnd = activeFactorRun?.end ?? null
  const factorWindow = useMemo(
    () => (factorStart && factorEnd ? { start: factorStart, end: factorEnd } : null),
    [factorStart, factorEnd],
  )
  const chartWindow = runWindow ?? factorWindow
  const bars = barsData?.bars
  const roll = chartSeries === 'weighted' ? rollData?.roll : undefined
  const signals = price?.signals

  barsLenRef.current = bars?.length ?? 0

  useEffect(() => {
    setHoveredIndex(null)
    setActiveRange('all')
    lastProgrammaticZoomRef.current = null
  }, [chartSymbol, chartSeries])

  const rollByDate = useMemo(() => {
    const map = new Map<string, string>()
    for (const pt of roll ?? []) map.set(pt.date, pt.contract)
    return map
  }, [roll])

  const dispatchZoom = useCallback((range: { start: number; end: number }, preset: ChartRangeKey | null) => {
    lastProgrammaticZoomRef.current = range
    setActiveRange(preset)
    zoomSeqRef.current += 1
    setZoomCommand({ ...range, seq: zoomSeqRef.current })
  }, [])

  const tooltipLabels: ChartTooltipLabels = useMemo(
    () => ({
      open: t('workspace.chartOpen'),
      close: t('workspace.chartClose'),
      low: t('workspace.chartLow'),
      high: t('workspace.chartHigh'),
      volume: t('workspace.paneVolume'),
    }),
    // Only recompute when active language changes so `option` stays stable across tab switches.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [i18n.resolvedLanguage],
  )

  const option = useMemo(
    () =>
      bars
        ? superChartOption({
            dark,
            bars,
            panes: allPanes,
            roll,
            signals,
            window: chartWindow,
            indicators: layers,
            factorOverlay,
            labels: tooltipLabels,
          })
        : null,
    [dark, bars, allPanes, roll, signals, chartWindow, layers, factorOverlay, tooltipLabels],
  )

  // Apply cross-panel zoom request (e.g. clicking a trade row in Backtest Results)
  // once bars for the target symbol have arrived.
  useEffect(() => {
    if (!chartFocus || chartFocus.seq === appliedFocusSeqRef.current) return
    if (!bars || bars.length === 0 || barsData?.symbol !== chartFocus.value.symbol) return
    const range = dateWindowToPercent(
      bars.map((b) => b.date),
      chartFocus.value.startDate,
      chartFocus.value.endDate,
      18,
    )
    if (!range) return
    appliedFocusSeqRef.current = chartFocus.seq
    dispatchZoom(range, null)
  }, [chartFocus, bars, barsData?.symbol, dispatchZoom])

  const focusRunWindow = useCallback(() => {
    if (!bars || bars.length === 0 || !runWindow) return
    const range = dateWindowToPercent(
      bars.map((b) => b.date),
      runWindow.start,
      runWindow.end,
      10,
    )
    if (!range) return
    dispatchZoom(range, null)
  }, [bars, runWindow, dispatchZoom])

  const focusFactorWindow = useCallback(() => {
    if (!bars || bars.length === 0 || !factorWindow) return
    const range = dateWindowToPercent(
      bars.map((b) => b.date),
      factorWindow.start,
      factorWindow.end,
      10,
    )
    if (!range) return
    dispatchZoom(range, null)
  }, [bars, factorWindow, dispatchZoom])

  const selectRange = useCallback(
    (key: ChartRangeKey) => {
      if (!bars || bars.length === 0) return
      if (key === 'all') {
        dispatchZoom({ start: 0, end: 100 }, 'all')
        return
      }
      const endDate = bars[bars.length - 1].date
      const startDate = subtractMonths(endDate, RANGE_MONTHS[key])
      const range = dateWindowToPercent(
        bars.map((b) => b.date),
        startDate,
        endDate,
        0,
      )
      if (!range) return
      dispatchZoom({ start: range.start, end: 100 }, key)
    },
    [bars, dispatchZoom],
  )

  const chartEvents = useMemo(
    () => ({
      updateAxisPointer: (raw: unknown) => {
        const info = (raw as { axesInfo?: Array<{ axisDim?: string; value?: unknown }> })?.axesInfo
        const xAxis = info?.find((a) => a.axisDim === 'x')
        const idx = typeof xAxis?.value === 'number' ? Math.round(xAxis.value) : null
        if (idx !== null && idx >= 0 && idx < barsLenRef.current) {
          setHoveredIndex((prev) => (prev === idx ? prev : idx))
        }
      },
      globalout: () => {
        setHoveredIndex((prev) => (prev === null ? prev : null))
      },
      datazoom: (raw: unknown) => {
        const ev = raw as { start?: number; end?: number; batch?: Array<{ start?: number; end?: number }> }
        const z = ev.batch?.[0] ?? ev
        if (typeof z.start !== 'number' || typeof z.end !== 'number') return
        const prog = lastProgrammaticZoomRef.current
        if (prog && Math.abs(z.start - prog.start) < 0.8 && Math.abs(z.end - prog.end) < 0.8) {
          return
        }
        lastProgrammaticZoomRef.current = null
        setActiveRange(z.start <= 0.1 && z.end >= 99.9 ? 'all' : null)
      },
    }),
    [],
  )

  const downloadMissing = async () => {
    if (!chartSymbol || downloading || dataJob.isActive) return
    setDownloading(true)
    try {
      const { job_id } = await dataApi.update([chartSymbol], false, false)
      dataJob.start(job_id)
    } catch (err) {
      toast.push({ kind: 'error', title: t('common.updateFailed'), message: errorMessage(err) })
    } finally {
      setDownloading(false)
    }
  }

  const validHover = hoveredIndex !== null && bars && hoveredIndex >= 0 && hoveredIndex < bars.length ? hoveredIndex : null
  const hudIndex = validHover ?? (bars && bars.length > 0 ? bars.length - 1 : null)
  const hudBar = hudIndex !== null && bars ? bars[hudIndex] : null
  const hudPrevBar = hudIndex !== null && hudIndex > 0 && bars ? bars[hudIndex - 1] : null
  const hudContract = hudBar?.contract ?? (hudBar ? rollByDate.get(hudBar.date) ?? null : null)

  const toolbar = (
    <ChartToolbar
      product={chartedProduct}
      hudBar={hudBar}
      hudPrevBar={hudPrevBar}
      hudContract={hudContract}
      isHovering={validHover !== null}
      activeRange={activeRange}
      hasBars={Boolean(bars && bars.length > 0)}
      onSelectRange={selectRange}
      activeIndicators={selected}
      run={run}
      onFocusRunWindow={runWindow && bars && bars.length > 0 ? focusRunWindow : undefined}
      factorRun={activeFactorRun}
      onFocusFactorWindow={factorWindow && bars && bars.length > 0 ? focusFactorWindow : undefined}
    />
  )

  if (!chartSymbol) {
    return (
      <div className="chart-area">
        {toolbar}
        <div className="empty-state">
          <span className="empty-state-icon">
            <Icon name="line-chart" size={18} />
          </span>
          <span className="empty-state-title">{t('workspace.noProducts')}</span>
          <p className="empty-state-hint">{t('workspace.noProductsHint')}</p>
        </div>
      </div>
    )
  }

  if (barsError) {
    const isMissing = barsError instanceof ApiError && barsError.status === 404
    const isSeriesUnavailable = chartSeries !== 'weighted' && barsError instanceof ApiError && barsError.status === 400
    return (
      <div className="chart-area">
        {toolbar}
        <div className="empty-state">
          <span className="empty-state-icon">
            <Icon name={isMissing ? 'download' : 'alert'} size={18} />
          </span>
          <span className="empty-state-title">
            {isMissing ? t('workspace.noDataForSymbol') : errorMessage(barsError)}
          </span>
          {isMissing && (
            <>
              <p className="empty-state-hint">{t('workspace.noDataForSymbolHint')}</p>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={downloading || dataJob.isActive}
                onClick={() => void downloadMissing()}
              >
                <Icon name="download" size={14} />
                {t('data.updateOne', { code: chartSymbol })}
              </button>
            </>
          )}
          {isSeriesUnavailable && (
            <button type="button" className="btn btn-sm" onClick={() => setChartSeries('weighted')}>
              {t('workspace.backToWeighted')}
            </button>
          )}
        </div>
      </div>
    )
  }

  if (barsLoading || !barsData || !option) {
    return (
      <div className="chart-area">
        {toolbar}
        <div className="empty-state">
          <span className="spinner" />
          {t('common.loading')}
        </div>
      </div>
    )
  }

  return (
    <div className="chart-area">
      {toolbar}
      {(Boolean(run && !symbolHasPrice) ||
        Boolean(activeFactorRun && !symbolHasFactor) ||
        failed.length > 0 ||
        starved.length > 0 ||
        hiddenPanes > 0) && (
        <div className="chart-notices">
          {run && !symbolHasPrice && (
            <div className="hint-banner">
              <Icon name="info" />
              <span>{t('workspace.runNotOnThisSymbol')}</span>
              {run.symbols[0] && (
                <button className="btn btn-sm" onClick={() => setChartSymbol(run.symbols[0])}>
                  {t('workspace.chartThisRunsSymbol', { symbol: run.symbols[0] })}
                </button>
              )}
            </div>
          )}
          {activeFactorRun && !symbolHasFactor && (
            <div className="hint-banner">
              <Icon name="info" />
              <span>{t('factors.factorNotOnThisSymbol')}</span>
              {activeFactorRun.symbols[0] && (
                <button className="btn btn-sm" onClick={() => setChartSymbol(activeFactorRun.symbols[0])}>
                  {t('workspace.chartThisRunsSymbol', { symbol: activeFactorRun.symbols[0] })}
                </button>
              )}
            </div>
          )}
          {failed.map(({ info, error }) => (
            <div key={info.key} className="hint-banner warning">
              <Icon name="alert" />
              <span>{t('workspace.indicatorFailed', { name: info.label, message: errorMessage(error) })}</span>
              {Object.keys(overridesOf(info)).length > 0 && (
                <button className="btn btn-sm" onClick={() => setIndicatorParams(info.key, {})}>
                  {t('workspace.resetIndicatorParams')}
                </button>
              )}
            </div>
          ))}
          {starved.length > 0 && (
            <div className="hint-banner">
              <Icon name="info" />
              <span>{t('workspace.indicatorNeedsMoreBars', { names: starved.join(', ') })}</span>
            </div>
          )}
          {hiddenPanes > 0 && (
            <div className="hint-banner">
              <Icon name="info" />
              <span>{t('workspace.tooManyIndicatorPanes', { count: hiddenPanes, max: MAX_SUB_PANES })}</span>
            </div>
          )}
        </div>
      )}
      <div className="super-chart-canvas">
        <EChart option={option} preserveDataZoom zoomCommand={zoomCommand} onEvents={chartEvents} />
      </div>
    </div>
  )
}
