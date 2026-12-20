import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type {
  FactorComponentStat,
  FactorDecayRow,
  FactorLibraryCorrRow,
  FactorReport,
  FactorYearRow,
  RunDetail,
} from '../api/types'
import {
  correlationHeatmapOption,
  decayBarOption,
  icSeriesOption,
  quantileBarOption,
  quantileEquityOption,
} from '../charts/factorBuilders'
import { Card } from '../components/Card'
import { EChart } from '../components/EChart'
import { Icon } from '../components/Icon'
import { Table, type Column } from '../components/Table'
import { Tabs } from '../components/Tabs'
import { useStickyState } from '../hooks/useStickyState'
import { useWorkspace } from '../shell/workspaceStore'
import { useIsDarkMode } from '../theme/useIsDarkMode'

const SYMBOL_PILL_LIMIT = 18

function fmtNum(v: unknown, digits = 3, suffix = ''): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return `${v.toFixed(digits)}${suffix}`
}

function toneClass(v: unknown, invert = false): string | undefined {
  if (typeof v !== 'number' || !Number.isFinite(v) || v === 0) return undefined
  const good = invert ? v < 0 : v > 0
  return good ? 'num-pos' : 'num-neg'
}

function signTone(v: unknown, invert = false): 'positive' | 'negative' | '' {
  if (typeof v !== 'number' || !Number.isFinite(v) || v === 0) return ''
  return (invert ? v < 0 : v > 0) ? 'positive' : 'negative'
}

export function FactorResults({
  run,
  report,
  onSendToBacktest,
}: {
  run: RunDetail
  report: FactorReport
  onSendToBacktest: () => void
}) {
  const { t } = useTranslation()
  const dark = useIsDarkMode()
  const { chartSymbol, setChartSymbol, showFactorOverlay, setShowFactorOverlay } = useWorkspace()
  const [primaryChart, setPrimaryChart] = useState<'equity' | 'ic'>('equity')
  const [showDrawdown, setShowDrawdown] = useStickyState<boolean>('factorDrawdown', true)
  const [tab, setTab] = useState<'analysis' | 'year' | 'symbol' | 'corr'>('analysis')
  const [corrKind, setCorrKind] = useState<'signal' | 'ic'>('signal')
  const [symbolsExpanded, setSymbolsExpanded] = useState(false)

  const isCs = report.mode === 'cs'
  const summary = report.summary
  const hasCorr = Boolean(report.corr_matrix || (report.library_corr && report.library_corr.length > 0))
  const activeTab = tab === 'corr' && !hasCorr ? 'analysis' : tab
  const redundantItems = (report.library_corr ?? []).filter((r) => r.redundant)

  const visibleSymbols = useMemo(() => {
    if (symbolsExpanded || run.symbols.length <= SYMBOL_PILL_LIMIT) return run.symbols
    const slice = run.symbols.slice(0, SYMBOL_PILL_LIMIT)
    if (run.symbols.includes(chartSymbol) && !slice.includes(chartSymbol)) {
      return [...slice.slice(0, SYMBOL_PILL_LIMIT - 1), chartSymbol]
    }
    return slice
  }, [run.symbols, symbolsExpanded, chartSymbol])
  const hiddenSymbolCount = Math.max(0, run.symbols.length - visibleSymbols.length)

  const equityOption = useMemo(
    () =>
      quantileEquityOption(
        dark,
        report.portfolio.dates,
        report.quantiles,
        {
          grossEquity: report.portfolio.gross_equity,
          netEquity: report.portfolio.net_equity,
          grossLabel: isCs ? t('factors.lsGross') : t('factors.tsGross'),
          netLabel: isCs ? t('factors.lsNet') : t('factors.tsNet'),
        },
        report.mode,
        { showDrawdown, drawdownLabel: t('backtest.drawdown') },
      ),
    [dark, report, isCs, showDrawdown, t],
  )

  const qBarOption = useMemo(
    () => quantileBarOption(dark, report.quantiles, t('factors.annReturn')),
    [dark, report.quantiles, t],
  )

  const icOption = useMemo(
    () =>
      icSeriesOption(dark, report.ic_series, {
        daily: isCs ? t('factors.dailyRankIc') : t('factors.dailyEdge'),
        rolling: t('factors.rollingIc60'),
        cumulative: t('factors.cumIc'),
      }),
    [dark, report.ic_series, isCs, t],
  )

  const decayOption = useMemo(
    () =>
      decayBarOption(dark, report.decay, {
        rankIc: t('factors.rankIcMean'),
        sharpe: t('factors.netSharpe'),
      }),
    [dark, report.decay, t],
  )

  const heatmapOption = useMemo(() => {
    if (!report.corr_matrix) return null
    const mat = corrKind === 'signal' ? report.corr_matrix.signal_corr : report.corr_matrix.ic_corr
    return correlationHeatmapOption(dark, report.corr_matrix.keys, mat)
  }, [dark, report.corr_matrix, corrKind])

  const kpiItem = (label: string, value: string, tone?: 'positive' | 'negative' | '') => ({
    label,
    value,
    tone: tone ?? '',
  })

  const heroKpis = [
    kpiItem(
      isCs ? t('factors.rankIcMean') : t('factors.tsRankIcMean'),
      fmtNum(summary.rank_ic_mean, 4),
      signTone(summary.rank_ic_mean),
    ),
    kpiItem(t('factors.nwTstat'), fmtNum(summary.nw_tstat, 2), signTone(summary.nw_tstat)),
    kpiItem(
      isCs ? t('factors.lsAnnReturn') : t('factors.tsAnnReturn'),
      fmtNum(summary.ls_ann_return, 2, '%'),
      signTone(summary.ls_ann_return),
    ),
    kpiItem(t('factors.netSharpe'), fmtNum(summary.ls_sharpe, 3), signTone(summary.ls_sharpe)),
  ]

  const secondaryKpis = [
    kpiItem(t('factors.rankIcir'), fmtNum(summary.rank_icir, 3), signTone(summary.rank_icir)),
    kpiItem(
      isCs ? t('factors.icWinRate') : t('factors.posIcSymbolPct'),
      fmtNum(isCs ? summary.rank_ic_win_rate : summary.pos_ic_symbol_pct, 1, '%'),
    ),
    kpiItem(
      t('backtest.metrics.max_drawdown'),
      fmtNum(summary.ls_max_drawdown, 2, '%'),
      signTone(summary.ls_max_drawdown, true),
    ),
    kpiItem(t('backtest.metrics.calmar_ratio'), fmtNum(summary.ls_calmar, 2), signTone(summary.ls_calmar)),
    kpiItem(t('factors.monotonicity'), fmtNum(summary.monotonicity, 3), signTone(summary.monotonicity)),
    kpiItem(t('factors.annTurnover'), fmtNum(summary.ann_turnover, 2, 'x')),
    kpiItem(t('factors.avgCoverage'), fmtNum(summary.avg_coverage, 1)),
    kpiItem(
      t('factors.grossAnnReturn'),
      fmtNum(summary.ls_gross_ann_return, 2, '%'),
      signTone(summary.ls_gross_ann_return),
    ),
  ]

  const primaryHorizon = typeof summary.primary_horizon === 'number' ? summary.primary_horizon : report.rebalance_days
  const lag1Autocorr = report.autocorr?.lag_1

  const subTabs = [
    { key: 'analysis', label: t('factors.tabQuantilesDecay') },
    { key: 'year', label: t('factors.tabByYear') },
    { key: 'symbol', label: t('factors.tabBySymbol') },
    ...(hasCorr ? [{ key: 'corr', label: t('factors.tabCorrelation') }] : []),
  ]

  const decayCols: Column<FactorDecayRow>[] = [
    { key: 'horizon', header: t('factors.horizon'), render: (r) => `${r.horizon}d` },
    {
      key: 'ic',
      header: t('factors.rankIcMean'),
      numeric: true,
      render: (r) => <span className={toneClass(r.rank_ic_mean)}>{fmtNum(r.rank_ic_mean, 4)}</span>,
    },
    { key: 'icir', header: t('factors.rankIcir'), numeric: true, render: (r) => fmtNum(r.rank_icir, 3) },
    { key: 'nwt', header: t('factors.nwTstat'), numeric: true, render: (r) => fmtNum(r.nw_tstat, 2) },
    {
      key: 'ret',
      header: t('factors.annReturn'),
      numeric: true,
      render: (r) => <span className={toneClass(r.ls_ann_return)}>{fmtNum(r.ls_ann_return, 2, '%')}</span>,
    },
    {
      key: 'sharpe',
      header: t('factors.netSharpe'),
      numeric: true,
      render: (r) => <span className={toneClass(r.ls_sharpe)}>{fmtNum(r.ls_sharpe, 3)}</span>,
    },
  ]

  const yearCols: Column<FactorYearRow>[] = [
    { key: 'year', header: t('factors.year'), render: (r) => <strong>{r.year}</strong> },
    {
      key: 'ic',
      header: t('factors.rankIcMean'),
      numeric: true,
      render: (r) => <span className={toneClass(r.rank_ic_mean)}>{fmtNum(r.rank_ic_mean, 4)}</span>,
    },
    { key: 'icir', header: t('factors.rankIcir'), numeric: true, render: (r) => fmtNum(r.rank_icir, 3) },
    {
      key: 'ret',
      header: t('factors.annReturn'),
      numeric: true,
      render: (r) => <span className={toneClass(r.ann_return)}>{fmtNum(r.ann_return, 2, '%')}</span>,
    },
    {
      key: 'sharpe',
      header: t('factors.netSharpe'),
      numeric: true,
      render: (r) => <span className={toneClass(r.sharpe_ratio)}>{fmtNum(r.sharpe_ratio, 3)}</span>,
    },
    { key: 'mdd', header: t('backtest.metrics.max_drawdown'), numeric: true, render: (r) => fmtNum(r.max_drawdown, 2, '%') },
    { key: 'cov', header: t('factors.avgCoverage'), numeric: true, render: (r) => fmtNum(r.avg_coverage, 1) },
  ]

  const viewChartCol: Column<Record<string, unknown>> = {
    key: 'chart',
    header: '',
    render: (r) => (
      <button
        type="button"
        className="btn btn-xs btn-ghost"
        onClick={(e) => {
          e.stopPropagation()
          setChartSymbol(String(r.symbol))
        }}
      >
        <Icon name="line-chart" size={13} />
        {t('alerts.viewChart')}
      </button>
    ),
  }

  const symbolCols: Column<Record<string, unknown>>[] = isCs
    ? [
        { key: 'symbol', header: t('common.symbols'), render: (r) => <strong className="alert-strategy">{String(r.symbol)}</strong> },
        { key: 'cov', header: t('factors.coveragePct'), numeric: true, render: (r) => fmtNum(r.coverage_pct, 1, '%') },
        { key: 'long', header: t('factors.longPct'), numeric: true, render: (r) => fmtNum(r.long_pct, 1, '%') },
        { key: 'short', header: t('factors.shortPct'), numeric: true, render: (r) => fmtNum(r.short_pct, 1, '%') },
        {
          key: 'pnl',
          header: t('factors.pnlContrib'),
          numeric: true,
          render: (r) => <span className={toneClass(r.pnl_contrib_pct)}>{fmtNum(r.pnl_contrib_pct, 2, '%')}</span>,
        },
        {
          key: 'tsic',
          header: t('factors.tsRankIcMean'),
          numeric: true,
          render: (r) => <span className={toneClass(r.ts_rank_ic)}>{fmtNum(r.ts_rank_ic, 4)}</span>,
        },
        viewChartCol,
      ]
    : [
        { key: 'symbol', header: t('common.symbols'), render: (r) => <strong className="alert-strategy">{String(r.symbol)}</strong> },
        { key: 'cov', header: t('factors.coveragePct'), numeric: true, render: (r) => fmtNum(r.coverage_pct, 1, '%') },
        {
          key: 'active',
          header: t('factors.activePct'),
          numeric: true,
          render: (r) => {
            const title =
              typeof r.long_pct === 'number' && typeof r.short_pct === 'number' && typeof r.flat_pct === 'number'
                ? t('factors.longShortFlatHint', {
                    long: r.long_pct.toFixed(1),
                    short: r.short_pct.toFixed(1),
                    flat: r.flat_pct.toFixed(1),
                  })
                : undefined
            return <span title={title}>{fmtNum(r.active_pct, 1, '%')}</span>
          },
        },
        {
          key: 'tsic',
          header: t('factors.tsRankIcMean'),
          numeric: true,
          render: (r) => <span className={toneClass(r.ts_rank_ic)}>{fmtNum(r.ts_rank_ic, 4)}</span>,
        },
        { key: 'nwt', header: t('factors.nwTstat'), numeric: true, render: (r) => fmtNum(r.nw_tstat, 2) },
        {
          key: 'ret',
          header: t('factors.annReturn'),
          numeric: true,
          render: (r) => <span className={toneClass(r.ann_return)}>{fmtNum(r.ann_return, 2, '%')}</span>,
        },
        {
          key: 'sharpe',
          header: t('factors.netSharpe'),
          numeric: true,
          render: (r) => <span className={toneClass(r.sharpe_ratio)}>{fmtNum(r.sharpe_ratio, 3)}</span>,
        },
        { key: 'mdd', header: t('backtest.metrics.max_drawdown'), numeric: true, render: (r) => fmtNum(r.max_drawdown, 2, '%') },
        viewChartCol,
      ]

  const compCols: Column<FactorComponentStat>[] = [
    { key: 'key', header: t('factors.factor'), render: (r) => <strong>{r.label}</strong> },
    { key: 'weight', header: t('factors.weight'), numeric: true, render: (r) => fmtNum(r.weight, 2) },
    {
      key: 'ic',
      header: t('factors.rankIcMean'),
      numeric: true,
      render: (r) => <span className={toneClass(r.rank_ic_mean)}>{fmtNum(r.rank_ic_mean, 4)}</span>,
    },
    { key: 'icir', header: t('factors.rankIcir'), numeric: true, render: (r) => fmtNum(r.rank_icir, 3) },
    {
      key: 'ret',
      header: t('factors.annReturn'),
      numeric: true,
      render: (r) => <span className={toneClass(r.ann_return)}>{fmtNum(r.ann_return, 2, '%')}</span>,
    },
    {
      key: 'sharpe',
      header: t('factors.netSharpe'),
      numeric: true,
      render: (r) => <span className={toneClass(r.sharpe_ratio)}>{fmtNum(r.sharpe_ratio, 3)}</span>,
    },
    { key: 'to', header: t('factors.annTurnover'), numeric: true, render: (r) => fmtNum(r.ann_turnover, 2, 'x') },
  ]

  const libCols: Column<FactorLibraryCorrRow>[] = [
    { key: 'key', header: t('factors.factor'), render: (r) => <strong>{r.label}</strong> },
    { key: 'cat', header: t('factors.category'), render: (r) => <span className="badge badge-neutral">{r.category}</span> },
    {
      key: 'sc',
      header: t('factors.signalCorr'),
      numeric: true,
      render: (r) => <span className={r.redundant ? 'num-neg' : undefined}>{fmtNum(r.signal_corr, 3)}</span>,
    },
    { key: 'ic', header: t('factors.icCorr'), numeric: true, render: (r) => fmtNum(r.ic_corr, 3) },
    {
      key: 'flag',
      header: t('common.status'),
      render: (r) =>
        r.redundant ? (
          <span className="badge badge-danger">{t('factors.redundantBadge')}</span>
        ) : (
          <span className="badge badge-success">{t('factors.orthogonalBadge')}</span>
        ),
    },
  ]

  const primaryTitle =
    primaryChart === 'equity'
      ? isCs
        ? t('factors.quantileEquityTitle')
        : t('factors.tsPortfolioTitle')
      : t('factors.icTimelineTitle')

  return (
    <div>
      <div className="factor-result-header">
        <div className="result-context-bar">
          <span className="result-context-strategy">{run.strategy ?? report.factors.map((f) => f.key).join('+')}</span>
          <span className="badge badge-accent">{isCs ? 'CS' : 'TS'}</span>
          {run.start && run.end && (
            <span className="result-context-window">
              {run.start} → {run.end}
            </span>
          )}
          <div className="spacer" />
          <div className="factor-result-actions">
            <button
              type="button"
              className={`btn btn-xs ${showFactorOverlay ? 'btn-soft' : 'btn-ghost'}`}
              aria-pressed={showFactorOverlay}
              onClick={() => setShowFactorOverlay(!showFactorOverlay)}
              title={t('factors.overlayChartHint')}
            >
              <Icon name="layers" size={12} />
              {t('factors.overlayChart')}
            </button>
            <button
              type="button"
              className="btn btn-xs btn-primary"
              onClick={onSendToBacktest}
              title={t('factors.sendToBacktestHint')}
            >
              <Icon name="arrow-up-right" size={12} />
              {t('factors.sendToBacktest')}
            </button>
          </div>
        </div>

        {run.symbols.length > 0 && (
          <div className="result-symbol-pills">
            {visibleSymbols.map((sym) => (
              <button
                key={sym}
                type="button"
                className={`result-symbol-pill ${chartSymbol === sym ? 'active' : ''}`}
                onClick={() => setChartSymbol(sym)}
                title={t('alerts.viewChart')}
              >
                {sym}
              </button>
            ))}
            {hiddenSymbolCount > 0 && (
              <button
                type="button"
                className="result-symbol-pill"
                onClick={() => setSymbolsExpanded(true)}
                title={t('factors.showAllSymbols', { count: run.symbols.length })}
              >
                +{hiddenSymbolCount}
              </button>
            )}
            {symbolsExpanded && run.symbols.length > SYMBOL_PILL_LIMIT && (
              <button
                type="button"
                className="result-symbol-pill"
                onClick={() => setSymbolsExpanded(false)}
              >
                {t('workspace.collapseDrawer')}
              </button>
            )}
          </div>
        )}
      </div>

      {redundantItems.length > 0 && (
        <div className="hint-banner warning">
          <strong>{t('factors.redundancyWarningTitle')}</strong> —{' '}
          {t('factors.redundancyWarningBody', {
            names: redundantItems.map((r) => `${r.key} (${fmtNum(r.signal_corr, 2)})`).join(', '),
          })}
        </div>
      )}

      <div className="result-metrics">
        <div className="kpi-stack">
          <div className="kpi-hero">
            {heroKpis.map((item) => (
              <div className="kpi-hero-item" key={item.label}>
                <div className="kpi-label">{item.label}</div>
                <div className={`kpi-value ${item.tone}`}>{item.value}</div>
              </div>
            ))}
          </div>
          <div className="kpi-secondary">
            {secondaryKpis.map((item) => (
              <div className="kpi-sec-item" key={item.label}>
                <span className="kpi-label">{item.label}</span>
                <span className={`kpi-value ${item.tone}`}>{item.value}</span>
              </div>
            ))}
          </div>
          <div className="kpi-flags">
            <span className="kpi-flag">
              <span>{t('factors.horizonFlag')}</span>
              <strong>{primaryHorizon}d</strong>
            </span>
            {typeof lag1Autocorr === 'number' && Number.isFinite(lag1Autocorr) && (
              <span className="kpi-flag">
                <span>{t('factors.autocorrFlag')}</span>
                <strong>{lag1Autocorr.toFixed(3)}</strong>
              </span>
            )}
            <span className="kpi-flag">
              <span>{t('factors.weighting')}</span>
              <strong>
                {report.weighting === 'inv_vol' ? t('factors.weightingInvVolShort') : t('factors.weightingEqual')} ·{' '}
                {report.rebalance_days}d
              </strong>
            </span>
            {!isCs && typeof summary.active_pct === 'number' && Number.isFinite(summary.active_pct) && (
              <span
                className="kpi-flag"
                title={
                  typeof summary.long_pct === 'number' &&
                  typeof summary.short_pct === 'number' &&
                  typeof summary.flat_pct === 'number'
                    ? t('factors.longShortFlatHint', {
                        long: summary.long_pct.toFixed(1),
                        short: summary.short_pct.toFixed(1),
                        flat: summary.flat_pct.toFixed(1),
                      })
                    : undefined
                }
              >
                <span>{t('factors.activePctFlag')}</span>
                <strong>{summary.active_pct.toFixed(1)}%</strong>
              </span>
            )}
            {!isCs && typeof report.ts_threshold === 'number' && Number.isFinite(report.ts_threshold) && report.ts_threshold > 0 && (
              <span className="kpi-flag">
                <span>{t('factors.tsThresholdFlag')}</span>
                <strong>±{report.ts_threshold}</strong>
              </span>
            )}
            {report.library_corr && report.library_corr.length > 0 && (
              <span className={`kpi-flag${redundantItems.length > 0 ? ' is-alert' : ''}`}>
                <span>{t('factors.libraryRedundancyShort')}</span>
                <strong>
                  {redundantItems.length > 0
                    ? t('factors.libraryRedundantFlag', { count: redundantItems.length })
                    : t('factors.libraryCleanFlag')}
                </strong>
              </span>
            )}
          </div>
        </div>
      </div>

      <div className="result-equity">
        <Card
          title={primaryTitle}
          actions={
            <div className="factor-chart-controls">
              <div className="segmented" role="group" aria-label={t('factors.primaryChartSwitcher')}>
                <button
                  type="button"
                  className={`segmented-btn ${primaryChart === 'equity' ? 'active' : ''}`}
                  aria-pressed={primaryChart === 'equity'}
                  onClick={() => setPrimaryChart('equity')}
                >
                  {t('factors.primaryChartEquity')}
                </button>
                <button
                  type="button"
                  className={`segmented-btn ${primaryChart === 'ic' ? 'active' : ''}`}
                  aria-pressed={primaryChart === 'ic'}
                  onClick={() => setPrimaryChart('ic')}
                >
                  {t('factors.primaryChartIc')}
                </button>
              </div>
              {primaryChart === 'equity' && (
                <button
                  type="button"
                  className={`btn btn-xs ${showDrawdown ? 'btn-soft' : ''}`}
                  aria-pressed={showDrawdown}
                  title={t('backtest.toggleDrawdown')}
                  onClick={() => setShowDrawdown((v) => !v)}
                >
                  {t('backtest.drawdown')}
                </button>
              )}
            </div>
          }
        >
          {primaryChart === 'equity' ? (
            <EChart
              key={`${run.id}-eq-${showDrawdown ? 'dd' : 'plain'}`}
              option={equityOption}
              height={showDrawdown ? 304 : 230}
              preserveDataZoom
            />
          ) : (
            <EChart key={`${run.id}-ic`} option={icOption} height={230} preserveDataZoom />
          )}
        </Card>
      </div>

      <div className="result-details">
        <div className="tabs-bar">
          <Tabs items={subTabs} active={activeTab} onChange={(k) => setTab(k as typeof tab)} />
        </div>

        {activeTab === 'analysis' && (
          <div className="factor-detail-stack">
            <div className="grid-2">
              <Card title={isCs ? t('factors.quantileBarTitle') : t('factors.tsBucketBarTitle')}>
                <EChart key={`${run.id}-qbar`} option={qBarOption} height={200} />
              </Card>
              <Card title={t('factors.decayTitle')}>
                <EChart key={`${run.id}-decay`} option={decayOption} height={200} />
              </Card>
            </div>
            <Table columns={decayCols} rows={report.decay} rowKey={(r) => String(r.horizon)} maxHeight={220} />
          </div>
        )}

        {activeTab === 'year' && (
          <Table columns={yearCols} rows={report.by_year} rowKey={(r) => String(r.year)} maxHeight={380} />
        )}

        {activeTab === 'symbol' && (
          <>
            <p className="field-hint" style={{ marginBottom: 6 }}>
              {t('factors.clickSymbolHint')}
            </p>
            <Table
              columns={symbolCols}
              rows={report.by_symbol}
              rowKey={(r) => String(r.symbol)}
              onRowClick={(r) => setChartSymbol(String(r.symbol))}
              rowClassName={(r) =>
                [chartSymbol === String(r.symbol) ? 'row-open' : '', 'row-selectable'].filter(Boolean).join(' ')
              }
              maxHeight={380}
            />
          </>
        )}

        {activeTab === 'corr' && hasCorr && (
          <div className="factor-detail-stack">
            {report.corr_matrix && heatmapOption && (
              <Card
                title={t('factors.corrMatrixTitle')}
                actions={
                  <div className="segmented">
                    <button
                      type="button"
                      className={`segmented-btn ${corrKind === 'signal' ? 'active' : ''}`}
                      onClick={() => setCorrKind('signal')}
                    >
                      {t('factors.signalCorr')}
                    </button>
                    <button
                      type="button"
                      className={`segmented-btn ${corrKind === 'ic' ? 'active' : ''}`}
                      onClick={() => setCorrKind('ic')}
                    >
                      {t('factors.icCorr')}
                    </button>
                  </div>
                }
              >
                <EChart key={`${run.id}-hm-${corrKind}`} option={heatmapOption} height={240} />
              </Card>
            )}
            {report.component_stats.length > 0 && (
              <Card title={t('factors.componentComparison')}>
                <Table
                  columns={compCols}
                  rows={report.component_stats}
                  rowKey={(r) => r.id ?? `${r.key}:${JSON.stringify(r.params)}:${r.weight}`}
                  maxHeight={260}
                />
              </Card>
            )}
            {report.library_corr && report.library_corr.length > 0 && (
              <Card title={t('factors.libraryRedundancy')}>
                <Table columns={libCols} rows={report.library_corr} rowKey={(r) => r.key} maxHeight={280} />
              </Card>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
