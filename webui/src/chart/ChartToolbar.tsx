import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Bar, BarSeries, IndicatorInfo, Product, RunDetail } from '../api/types'
import { indicatorChipColors } from '../charts/indicatorColor'
import { Icon } from '../components/Icon'
import { useJobLifecycle, useJobSlot } from '../shell/jobsStore'
import { useWorkspace } from '../shell/workspaceStore'
import { useIsDarkMode } from '../theme/useIsDarkMode'
import { IndicatorPicker } from './IndicatorPicker'

const ALL_MONTHS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]

export type ChartRangeKey = '3m' | '6m' | '1y' | '3y' | 'all'

const CHART_RANGES: Array<{ key: ChartRangeKey; label?: string }> = [
  { key: '3m', label: '3M' },
  { key: '6m', label: '6M' },
  { key: '1y', label: '1Y' },
  { key: '3y', label: '3Y' },
  { key: 'all' },
]

function monthSeriesKey(month: number): BarSeries {
  return `m${String(month).padStart(2, '0')}` as BarSeries
}

function monthNumOf(series: BarSeries): number | null {
  if (!series.startsWith('m')) return null
  const n = Number(series.slice(1))
  return Number.isInteger(n) && n >= 1 && n <= 12 ? n : null
}

function formatPrice(v: number | null | undefined): string {
  return typeof v === 'number' && Number.isFinite(v) ? v.toFixed(2) : '--'
}

function formatVolume(v: number | null | undefined): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '--'
  const abs = Math.abs(v)
  if (abs >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`
  if (abs >= 1_000) return `${(v / 1_000).toFixed(1)}k`
  return v.toLocaleString(undefined, { maximumFractionDigits: 0 })
}

export function ChartToolbar({
  product,
  hudBar,
  hudPrevBar,
  hudContract,
  isHovering = false,
  activeRange = null,
  hasBars = false,
  onSelectRange,
  activeIndicators = [],
  run,
  onFocusRunWindow,
  factorRun,
  onFocusFactorWindow,
  onFocusMineWindow,
}: {
  product?: Product
  hudBar?: Bar | null
  hudPrevBar?: Bar | null
  hudContract?: string | null
  isHovering?: boolean
  activeRange?: ChartRangeKey | null
  hasBars?: boolean
  onSelectRange?: (range: ChartRangeKey) => void
  activeIndicators?: IndicatorInfo[]
  run?: RunDetail | null
  onFocusRunWindow?: () => void
  factorRun?: RunDetail | null
  onFocusFactorWindow?: () => void
  onFocusMineWindow?: () => void
}) {
  const { t } = useTranslation()
  const dark = useIsDarkMode()
  const {
    chartSymbol,
    setChartSymbol,
    chartSeries,
    setChartSeries,
    toggleIndicator,
    runId,
    setRunId,
    factorRunId,
    showFactorOverlay,
    setShowFactorOverlay,
    mineOverlay,
    setMineOverlay,
  } = useWorkspace()
  const job = useJobSlot('backtest')
  const lifecycle = useJobLifecycle()
  const [moreOpen, setMoreOpen] = useState(false)
  const moreRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!moreOpen) return
    const onPointerDown = (e: MouseEvent) => {
      if (!moreRef.current?.contains(e.target as Node)) setMoreOpen(false)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMoreOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [moreOpen])

  const exitBacktest = () => {
    setRunId(null)
    if (!job.isActive) {
      lifecycle.clearPendingBacktestRun()
      job.reset()
    }
  }

  const mainMonths = product?.roll?.main_months ?? [1, 5, 9]
  const inlineMonths = mainMonths.length <= 4 ? mainMonths : []
  const selectedMonth = monthNumOf(chartSeries)
  const isMoreMonthActive = selectedMonth !== null && !inlineMonths.includes(selectedMonth)

  // Show main-pane overlays first so their colour swatches stay visible in the toolbar.
  const orderedIndicators = useMemo(
    () => [
      ...activeIndicators.filter((info) => info.pane === 'main'),
      ...activeIndicators.filter((info) => info.pane !== 'main'),
    ],
    [activeIndicators],
  )
  const swatchMap = useMemo(
    () => indicatorChipColors(activeIndicators, dark),
    [activeIndicators, dark],
  )

  // OHLCV HUD figures (crosshair-hovered bar when active, otherwise latest bar)
  const closeVal = typeof hudBar?.close === 'number' && Number.isFinite(hudBar.close) ? hudBar.close : null
  const refClose =
    typeof hudPrevBar?.close === 'number' && Number.isFinite(hudPrevBar.close)
      ? hudPrevBar.close
      : typeof hudBar?.open === 'number' && Number.isFinite(hudBar.open)
        ? hudBar.open
        : null
  const pctChange =
    closeVal !== null && refClose !== null && refClose > 0 ? ((closeVal - refClose) / refClose) * 100 : null

  return (
    <div className="chart-header-wrap">
      <div className="chart-toolbar">
        {chartSymbol && (
          <div className="series-switcher" role="group" aria-label={t('workspace.contractSeries')}>
            <button
              type="button"
              className={`series-btn ${chartSeries === 'weighted' ? 'active' : ''}`}
              aria-pressed={chartSeries === 'weighted'}
              onClick={() => setChartSeries('weighted')}
              title={t('workspace.seriesWeightedHint')}
            >
              {t('workspace.seriesWeighted')}
            </button>
            <button
              type="button"
              className={`series-btn ${chartSeries === 'main' ? 'active' : ''}`}
              aria-pressed={chartSeries === 'main'}
              onClick={() => setChartSeries('main')}
              title={t('workspace.seriesMainHint')}
            >
              {t('workspace.seriesMain')}
            </button>
            <button
              type="button"
              className={`series-btn ${chartSeries === 'main_adj' ? 'active' : ''}`}
              aria-pressed={chartSeries === 'main_adj'}
              onClick={() => setChartSeries('main_adj')}
              title={t('workspace.seriesMainAdjHint')}
            >
              {t('workspace.seriesMainAdj')}
            </button>
            {inlineMonths.map((m) => {
              const key = monthSeriesKey(m)
              const mm = String(m).padStart(2, '0')
              return (
                <button
                  key={key}
                  type="button"
                  className={`series-btn ${chartSeries === key ? 'active' : ''}`}
                  aria-pressed={chartSeries === key}
                  onClick={() => setChartSeries(key)}
                  title={t('workspace.seriesMonthHint', { month: mm })}
                >
                  {t('workspace.seriesMonthShort', { month: mm })}
                </button>
              )
            })}
            <div className="series-more" ref={moreRef}>
              <button
                type="button"
                className={`series-btn ${isMoreMonthActive ? 'active' : ''}`}
                aria-expanded={moreOpen}
                aria-haspopup="true"
                aria-label={t('workspace.seriesMoreMonths')}
                title={t('workspace.seriesMoreMonths')}
                onClick={() => setMoreOpen((v) => !v)}
              >
                {isMoreMonthActive && selectedMonth !== null
                  ? t('workspace.seriesMonthShort', { month: String(selectedMonth).padStart(2, '0') })
                  : inlineMonths.length === 0
                    ? t('workspace.seriesMonthSelect')
                    : null}
                <Icon name="chevron-down" size={12} />
              </button>
              {moreOpen && (
                <div className="series-more-menu" role="dialog" aria-label={t('workspace.seriesMoreMonths')}>
                  <div className="series-more-title">{t('workspace.seriesMonthPickerTitle')}</div>
                  <div className="series-month-grid">
                    {ALL_MONTHS.map((m) => {
                      const key = monthSeriesKey(m)
                      const mm = String(m).padStart(2, '0')
                      return (
                        <button
                          key={key}
                          type="button"
                          className={`series-month-opt ${chartSeries === key ? 'active' : ''}`}
                          onClick={() => {
                            setChartSeries(key)
                            setMoreOpen(false)
                          }}
                        >
                          {mm}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        {chartSymbol && onSelectRange && (
          <>
            <span className="chart-toolbar-sep" aria-hidden="true" />
            <div className="chart-range-pills" role="group" aria-label={t('workspace.chartRange')}>
              {CHART_RANGES.map((item) => {
                const label = item.label ?? t('workspace.rangeAll')
                return (
                  <button
                    key={item.key}
                    type="button"
                    className={`range-pill ${activeRange === item.key ? 'active' : ''}`}
                    aria-pressed={activeRange === item.key}
                    disabled={!hasBars}
                    title={
                      item.key === 'all'
                        ? t('workspace.rangeAllHint')
                        : t('workspace.rangePresetHint', { range: label })
                    }
                    onClick={() => onSelectRange(item.key)}
                  >
                    {label}
                  </button>
                )
              })}
            </div>
          </>
        )}

        <div className="spacer" />

        {orderedIndicators.length > 0 && (
          <div className="chart-ind-chips">
            {orderedIndicators.slice(0, 4).map((info) => {
              const colors = swatchMap.get(info.key) ?? []
              return (
                <button
                  key={info.key}
                  type="button"
                  className="chart-ind-chip"
                  title={t('workspace.removeIndicatorChip', { name: info.label })}
                  onClick={() => toggleIndicator(info.key)}
                >
                  {colors.length > 0 && (
                    <span className="chart-ind-dots" aria-hidden="true">
                      {colors.map((hex) => (
                        <span key={hex} className="chart-ind-dot" style={{ backgroundColor: hex }} />
                      ))}
                    </span>
                  )}
                  <span>{info.label}</span>
                  <Icon name="close" size={10} />
                </button>
              )
            })}
          </div>
        )}

        <IndicatorPicker />

        {runId && (
          <div className="run-overlay-pill">
            {run?.strategy && (
              <span className="run-overlay-name" title={run.strategy}>
                {run.strategy}
              </span>
            )}
            {run && run.symbols.length > 1 && (
              <select
                className="run-overlay-select"
                aria-label={t('workspace.switchRunSymbol')}
                value={run.symbols.includes(chartSymbol) ? chartSymbol : ''}
                onChange={(e) => {
                  if (e.target.value) setChartSymbol(e.target.value)
                }}
              >
                {!run.symbols.includes(chartSymbol) && (
                  <option value="" disabled>
                    {chartSymbol}
                  </option>
                )}
                {run.symbols.map((sym) => (
                  <option key={sym} value={sym}>
                    {sym}
                  </option>
                ))}
              </select>
            )}
            {onFocusRunWindow && run?.start && run?.end && (
              <button
                type="button"
                className="btn btn-xs btn-ghost btn-icon"
                onClick={onFocusRunWindow}
                title={t('workspace.focusBacktestWindow')}
                aria-label={t('workspace.focusBacktestWindow')}
              >
                <Icon name="target" size={13} />
              </button>
            )}
            <button type="button" className="btn btn-xs btn-ghost" onClick={exitBacktest}>
              <Icon name="close" size={12} />
              {t('workspace.exitBacktest')}
            </button>
          </div>
        )}

        {mineOverlay && (
          <div className="run-overlay-pill mine-preview-pill">
            <Icon name="sparkles" size={12} />
            <span className="badge badge-accent">{t('mining.previewPrefix')}</span>
            <span className="run-overlay-name mono" title={mineOverlay.expr}>
              {mineOverlay.expr}
            </span>
            {mineOverlay.symbols.length > 1 && (
              <select
                className="run-overlay-select"
                aria-label={t('factors.switchFactorSymbol')}
                value={mineOverlay.symbols.includes(chartSymbol) ? chartSymbol : ''}
                onChange={(e) => {
                  if (e.target.value) setChartSymbol(e.target.value)
                }}
              >
                {!mineOverlay.symbols.includes(chartSymbol) && (
                  <option value="" disabled>
                    {chartSymbol}
                  </option>
                )}
                {mineOverlay.symbols.map((sym) => (
                  <option key={sym} value={sym}>
                    {sym}
                  </option>
                ))}
              </select>
            )}
            {onFocusMineWindow && (
              <button
                type="button"
                className="btn btn-xs btn-ghost btn-icon"
                onClick={onFocusMineWindow}
                title={t('mining.focusMineWindow')}
                aria-label={t('mining.focusMineWindow')}
              >
                <Icon name="target" size={13} />
              </button>
            )}
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setMineOverlay(null)}
            >
              <Icon name="close" size={12} />
              {t('mining.exitPreview')}
            </button>
          </div>
        )}

        {!mineOverlay && factorRunId && showFactorOverlay && factorRun?.kind === 'factor' && (
          <div className="run-overlay-pill">
            <Icon name="layers" size={12} />
            <span className="run-overlay-name" title={factorRun.strategy ?? undefined}>
              {factorRun.strategy ?? t('factors.factor')}
            </span>
            {factorRun.symbols.length > 1 && (
              <select
                className="run-overlay-select"
                aria-label={t('factors.switchFactorSymbol')}
                value={factorRun.symbols.includes(chartSymbol) ? chartSymbol : ''}
                onChange={(e) => {
                  if (e.target.value) setChartSymbol(e.target.value)
                }}
              >
                {!factorRun.symbols.includes(chartSymbol) && (
                  <option value="" disabled>
                    {chartSymbol}
                  </option>
                )}
                {factorRun.symbols.map((sym) => (
                  <option key={sym} value={sym}>
                    {sym}
                  </option>
                ))}
              </select>
            )}
            {onFocusFactorWindow && factorRun.start && factorRun.end && (
              <button
                type="button"
                className="btn btn-xs btn-ghost btn-icon"
                onClick={onFocusFactorWindow}
                title={t('factors.focusFactorWindow')}
                aria-label={t('factors.focusFactorWindow')}
              >
                <Icon name="target" size={13} />
              </button>
            )}
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => setShowFactorOverlay(false)}
            >
              <Icon name="close" size={12} />
              {t('factors.exitOverlay')}
            </button>
          </div>
        )}
      </div>

      {hudBar && closeVal !== null && (
        <div
          className={`chart-hud-bar${isHovering ? ' is-hovering' : ''}`}
          aria-label={isHovering ? t('workspace.hoveredBarSummary') : t('workspace.latestBarSummary')}
        >
          {hudContract && <span className="chart-hud-contract">{hudContract}</span>}
          {hudBar.date && <span className="chart-hud-date">{hudBar.date}</span>}
          <span className="chart-hud-ohlcv">
            <span className="chart-hud-pair">
              <span className="chart-hud-k">{t('workspace.hudOpen')}</span>
              <span className="chart-hud-v num">{formatPrice(hudBar.open)}</span>
            </span>
            <span className="chart-hud-pair">
              <span className="chart-hud-k">{t('workspace.hudHigh')}</span>
              <span className="chart-hud-v num">{formatPrice(hudBar.high)}</span>
            </span>
            <span className="chart-hud-pair">
              <span className="chart-hud-k">{t('workspace.hudLow')}</span>
              <span className="chart-hud-v num">{formatPrice(hudBar.low)}</span>
            </span>
            <span className="chart-hud-pair">
              <span className="chart-hud-k">{t('workspace.hudClose')}</span>
              <span className="chart-hud-price num">{formatPrice(closeVal)}</span>
            </span>
            {pctChange !== null && (
              <span className={`chart-hud-change num ${pctChange >= 0 ? 'is-up' : 'is-down'}`}>
                {pctChange > 0 ? '+' : ''}
                {pctChange.toFixed(2)}%
              </span>
            )}
            <span className="chart-hud-pair chart-hud-vol">
              <span className="chart-hud-k">{t('workspace.hudVol')}</span>
              <span className="chart-hud-v num">{formatVolume(hudBar.volume)}</span>
            </span>
          </span>
        </div>
      )}
    </div>
  )
}
