import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { MineAstNode, MineCandidate, MineReport, RunDetail } from '../api/types'
import { correlationHeatmapOption } from '../charts/factorBuilders'
import {
  candidateByYearOption,
  crossCorrHeatmapOption,
  evolutionCurveOption,
  overfitScatterOption,
  threePhaseEquityOption,
} from '../charts/miningBuilders'
import { Card } from '../components/Card'
import { EChart } from '../components/EChart'
import { Icon } from '../components/Icon'
import { Table, type Column } from '../components/Table'
import { useToast } from '../components/toastStore'
import { useWorkspace } from '../shell/workspaceStore'
import { useIsDarkMode } from '../theme/useIsDarkMode'

function fmtNum(v: unknown, digits = 3, suffix = ''): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return `${v.toFixed(digits)}${suffix}`
}

function toneClass(v: unknown): string | undefined {
  if (typeof v !== 'number' || !Number.isFinite(v) || v === 0) return undefined
  return v > 0 ? 'num-pos' : 'num-neg'
}

function signTone(v: unknown): 'positive' | 'negative' | '' {
  if (typeof v !== 'number' || !Number.isFinite(v) || v === 0) return ''
  return v > 0 ? 'positive' : 'negative'
}

function renderAstText(node: MineAstNode, depth = 0): string {
  const pad = '  '.repeat(depth)
  if (node.kind === 'feature') return `${pad}${node.name}`
  if (node.kind === 'window' || node.kind === 'scalar') return `${pad}${node.value}`
  const kids = (node.args ?? []).map((a) => renderAstText(a, depth + 1)).join('\n')
  return `${pad}${node.op}(\n${kids}\n${pad})`
}

function statusBadge(status: MineCandidate['status'], t: (k: string) => string) {
  if (status === 'passed') return <span className="badge badge-success">{t('mining.statusPassed')}</span>
  if (status === 'high_corr') return <span className="badge badge-danger">{t('mining.statusHighCorr')}</span>
  if (status === 'high_turnover') return <span className="badge badge-neutral">{t('mining.statusHighTurnover')}</span>
  return <span className="badge badge-neutral">{t('mining.statusOosDecay')}</span>
}

export function MiningResults({
  run,
  report,
  onOpenExport,
  onOpenSandbox,
  onAddSeed,
}: {
  run: RunDetail
  report: MineReport
  onOpenExport: (cand: MineCandidate) => void
  onOpenSandbox: (expr: string) => void
  onAddSeed: (expr: string) => void
}) {
  const { t, i18n } = useTranslation()
  const isZh = i18n.resolvedLanguage === 'zh'
  const dark = useIsDarkMode()
  const toast = useToast()
  const { chartSymbol, setChartSymbol, mineOverlay, setMineOverlay } = useWorkspace()

  const hasEvolution = report.evolution.length > 0
  const [chartTab, setChartTab] = useState<'evolution' | 'scatter' | 'heatmap' | 'pool'>(
    hasEvolution ? 'evolution' : 'scatter',
  )
  const [scatterY, setScatterY] = useState<'oos' | 'val'>('oos')
  const [heatmapMode, setHeatmapMode] = useState<'pool' | 'library'>('pool')
  const [filterMode, setFilterMode] = useState<'all' | 'passed' | 'orthogonal'>('all')
  const [sortKey, setSortKey] = useState<'rank' | 'oos_icir' | 'val_icir' | 'oos_sharpe' | 'turnover' | 'nodes'>('rank')
  const [selectedId, setSelectedId] = useState<string | null>(report.candidates[0]?.id ?? null)

  const summary = report.summary
  const activeChartTab = chartTab === 'evolution' && !hasEvolution ? 'scatter' : chartTab

  const passedCount = report.candidates.filter((c) => c.status === 'passed').length
  const orthoCount = report.candidates.filter((c) => c.max_lib_corr < report.max_corr).length

  const filteredCandidates = useMemo(() => {
    const base = report.candidates.filter((c) => {
      if (filterMode === 'passed') return c.status === 'passed'
      if (filterMode === 'orthogonal') return c.max_lib_corr < report.max_corr
      return true
    })
    return [...base].sort((a, b) => {
      if (sortKey === 'oos_icir') return (b.oos.rank_icir ?? -1e9) - (a.oos.rank_icir ?? -1e9)
      if (sortKey === 'val_icir') return (b.val.rank_icir ?? -1e9) - (a.val.rank_icir ?? -1e9)
      if (sortKey === 'oos_sharpe') return (b.oos.net_sharpe ?? -1e9) - (a.oos.net_sharpe ?? -1e9)
      if (sortKey === 'turnover') return (a.oos.ann_turnover ?? 1e9) - (b.oos.ann_turnover ?? 1e9)
      if (sortKey === 'nodes') return a.stats.nodes - b.stats.nodes
      return a.rank - b.rank
    })
  }, [report.candidates, report.max_corr, filterMode, sortKey])

  const selectedCand = useMemo(
    () => report.candidates.find((c) => c.id === selectedId) ?? filteredCandidates[0] ?? null,
    [report.candidates, selectedId, filteredCandidates],
  )

  const isPreviewing = (candId: string) =>
    mineOverlay?.source === 'run' && mineOverlay.runId === run.id && mineOverlay.candidateId === candId

  const togglePreview = (cand: MineCandidate) => {
    if (isPreviewing(cand.id)) {
      setMineOverlay(null)
      return
    }
    if (run.symbols.length > 0 && !run.symbols.includes(chartSymbol)) {
      setChartSymbol(run.symbols[0])
    }
    setMineOverlay({
      source: 'run',
      runId: run.id,
      candidateId: cand.id,
      expr: cand.expr,
      direction: cand.direction,
      mode: report.mode,
      rollMode: run.config?.roll_mode ?? 'calendar',
      symbols: run.symbols,
      start: run.start ?? report.splits.train_start,
      end: run.end ?? report.splits.oos_end,
      splits: {
        valStart: report.splits.val_start,
        oosStart: report.splits.oos_start,
      },
    })
  }

  const copyExpr = (expr: string) => {
    void navigator.clipboard?.writeText(expr)
    toast.push({ kind: 'success', title: t('mining.copiedExpr') })
  }

  const evoOption = useMemo(
    () =>
      evolutionCurveOption(dark, report.evolution, {
        trainBest: t('mining.trainBest'),
        valBest: t('mining.valBest'),
        valMedian: t('mining.valMedian'),
      }),
    [dark, report.evolution, t],
  )

  const scatterOption = useMemo(
    () =>
      overfitScatterOption(dark, report.candidates, scatterY, selectedCand?.id ?? null, {
        xLabel: t('mining.colTrain'),
        yLabel: scatterY === 'oos' ? t('mining.colOos') : t('mining.colVal'),
        passed: t('mining.statusPassed'),
        warning: t('mining.statusHighCorr'),
        decay: t('mining.statusOosDecay'),
      }),
    [dark, report.candidates, scatterY, selectedCand?.id, t],
  )

  const scatterEvents = useMemo(
    () => ({
      click: (raw: unknown) => {
        const id = (raw as { data?: { candidateId?: string } })?.data?.candidateId
        if (id) setSelectedId(id)
      },
    }),
    [],
  )

  const heatmapOption = useMemo(() => {
    const cm = report.corr_matrices
    if (!cm || cm.pool_keys.length === 0) return null
    if (heatmapMode === 'library' && cm.library_keys.length > 0) {
      return crossCorrHeatmapOption(dark, cm.pool_keys, cm.library_keys, cm.library_corr)
    }
    return correlationHeatmapOption(dark, cm.pool_keys, cm.pool_corr)
  }, [dark, report.corr_matrices, heatmapMode])

  const poolEqOption = useMemo(
    () =>
      threePhaseEquityOption(
        dark,
        report.pool_composite.dates,
        report.pool_composite.equity,
        report.splits,
        t('mining.poolEquityTitle'),
      ),
    [dark, report.pool_composite, report.splits, t],
  )

  const candEqOption = useMemo(() => {
    if (!selectedCand) return null
    return threePhaseEquityOption(
      dark,
      report.pool_composite.dates,
      selectedCand.equity,
      report.splits,
      `#${selectedCand.rank}`,
      { compact: true },
    )
  }, [dark, report.pool_composite.dates, report.splits, selectedCand])

  const candYearOption = useMemo(() => {
    if (!selectedCand) return null
    return candidateByYearOption(dark, selectedCand.by_year, t('factors.annReturn'))
  }, [dark, selectedCand, t])

  const heroKpis = [
    {
      label: t('mining.kpiOosSurvived'),
      value: `${summary.passed_count ?? 0} / ${summary.candidates_count ?? 0}`,
      tone: Number(summary.passed_count ?? 0) > 0 ? ('positive' as const) : ('' as const),
    },
    {
      label: t('mining.kpiBestOosIcir'),
      value: fmtNum(summary.best_oos_icir, 3),
      tone: signTone(summary.best_oos_icir),
    },
    {
      label: t('mining.kpiPoolOosSharpe'),
      value: fmtNum(summary.pool_oos_sharpe, 2),
      tone: signTone(summary.pool_oos_sharpe),
    },
    {
      label: t('mining.kpiThroughput'),
      value: `${summary.evaluated_unique ?? 0} · ${fmtNum(summary.cache_hit_rate, 0, '%')}`,
      tone: '' as const,
    },
  ]

  const columns: Column<MineCandidate>[] = [
    { key: 'rank', header: '#', render: (r) => <strong className="num">#{r.rank}</strong> },
    {
      key: 'expr',
      header: t('mining.colFormula'),
      render: (r) => (
        <div className="mine-expr-cell">
          <code className="mine-expr-code" title={r.expr}>
            {r.direction === -1 ? `-(${r.expr})` : r.expr}
          </code>
          <span className="badge badge-neutral">{r.source.toUpperCase()}</span>
        </div>
      ),
    },
    {
      key: 'tr',
      header: t('mining.colTrain'),
      numeric: true,
      render: (r) => <span className={toneClass(r.train.rank_icir)}>{fmtNum(r.train.rank_icir, 3)}</span>,
    },
    {
      key: 'va',
      header: t('mining.colVal'),
      numeric: true,
      render: (r) => <span className={toneClass(r.val.rank_icir)}>{fmtNum(r.val.rank_icir, 3)}</span>,
    },
    {
      key: 'oo',
      header: t('mining.colOos'),
      numeric: true,
      render: (r) => {
        const decayed =
          typeof r.oos_retention === 'number' && Number.isFinite(r.oos_retention) && r.oos_retention < 0.4
        return (
          <strong className={decayed ? 'num-neg' : toneClass(r.oos.rank_icir)}>
            {fmtNum(r.oos.rank_icir, 3)}
          </strong>
        )
      },
    },
    {
      key: 'sr',
      header: t('mining.colOosSharpe'),
      numeric: true,
      render: (r) => <span className={toneClass(r.oos.net_sharpe)}>{fmtNum(r.oos.net_sharpe, 2)}</span>,
    },
    {
      key: 'to',
      header: t('mining.colTurnover'),
      numeric: true,
      render: (r) => fmtNum(r.oos.ann_turnover, 1, 'x'),
    },
    {
      key: 'size',
      header: t('mining.colComplexity'),
      numeric: true,
      render: (r) => <span className="mono">{`${r.stats.nodes}n·d${r.stats.depth}`}</span>,
    },
    {
      key: 'lib',
      header: t('mining.colLibCorr'),
      numeric: true,
      render: (r) => (
        <span
          className={r.max_lib_corr >= report.max_corr ? 'num-neg' : undefined}
          title={r.max_lib_key ?? undefined}
        >
          {r.max_lib_key ? `${r.max_lib_corr.toFixed(2)}` : '—'}
        </span>
      ),
    },
    {
      key: 'fdr',
      header: t('mining.colFdr'),
      numeric: true,
      render: (r) => (r.fdr_q !== null ? r.fdr_q.toFixed(3) : '—'),
    },
    {
      key: 'status',
      header: t('common.status'),
      render: (r) => statusBadge(r.status, t),
    },
    {
      key: 'actions',
      header: t('common.actions'),
      render: (r) => {
        const active = isPreviewing(r.id)
        return (
          <div className="toolbar" onClick={(e) => e.stopPropagation()}>
            <button
              type="button"
              className={`btn btn-xs ${active ? 'btn-soft' : 'btn-ghost'}`}
              aria-pressed={active}
              title={t('mining.previewOnChartHint')}
              onClick={() => togglePreview(r)}
            >
              <Icon name="eye" size={12} />
              {active ? t('mining.previewing') : t('mining.previewOnChart')}
            </button>
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={() => onOpenExport(r)}
            >
              <Icon name="download" size={12} />
              {t('mining.exportFactor')}
            </button>
          </div>
        )
      },
    },
  ]

  return (
    <div>
      <div className="factor-result-header">
        <div className="result-context-bar">
          <span className="result-context-strategy">{run.strategy ?? `${report.method.toUpperCase()} (${report.mode.toUpperCase()})`}</span>
          <span className="badge badge-accent">{report.mode.toUpperCase()}</span>
          <span className="badge badge-neutral">{report.method.toUpperCase()}</span>
          <span className="result-context-window">
            {report.splits.train_start} → {report.splits.val_start} → {report.splits.oos_start} → {report.splits.oos_end}
          </span>
          <div className="spacer" />
          <span className="field-hint num">{`${summary.elapsed_sec ?? 0}s`}</span>
        </div>
      </div>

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
          <div className="kpi-flags">
            <span className="kpi-flag">
              <span>{t('mining.flagFdrPassed')}</span>
              <strong>{String(summary.fdr_passed_count ?? 0)}</strong>
            </span>
            <span className="kpi-flag">
              <span>{t('mining.flagAvgRetention')}</span>
              <strong>{fmtNum(summary.avg_oos_retention, 2, 'x')}</strong>
            </span>
            <span className="kpi-flag">
              <span>{t('mining.flagEmbargo')}</span>
              <strong>{`${report.splits.embargo}d`}</strong>
            </span>
            <span className="kpi-flag">
              <span>{t('mining.flagMaxCorr')}</span>
              <strong>{report.max_corr.toFixed(2)}</strong>
            </span>
            {Boolean(summary.early_stopped) && (
              <span className="kpi-flag is-alert">
                <strong>{t('mining.flagEarlyStopped')}</strong>
              </span>
            )}
          </div>
        </div>
      </div>

      <div className="result-equity">
        <Card
          title={
            activeChartTab === 'evolution'
              ? t('mining.chartEvolution')
              : activeChartTab === 'scatter'
                ? t('mining.chartScatter')
                : activeChartTab === 'heatmap'
                  ? t('mining.chartHeatmap')
                  : t('mining.poolEquityTitle')
          }
          actions={
            <div className="factor-chart-controls">
              <div className="segmented">
                {hasEvolution && (
                  <button
                    type="button"
                    className={`segmented-btn ${activeChartTab === 'evolution' ? 'active' : ''}`}
                    onClick={() => setChartTab('evolution')}
                  >
                    {t('mining.chartEvolution')}
                  </button>
                )}
                <button
                  type="button"
                  className={`segmented-btn ${activeChartTab === 'scatter' ? 'active' : ''}`}
                  onClick={() => setChartTab('scatter')}
                >
                  {t('mining.chartScatter')}
                </button>
                <button
                  type="button"
                  className={`segmented-btn ${activeChartTab === 'heatmap' ? 'active' : ''}`}
                  onClick={() => setChartTab('heatmap')}
                >
                  {t('mining.chartHeatmap')}
                </button>
                <button
                  type="button"
                  className={`segmented-btn ${activeChartTab === 'pool' ? 'active' : ''}`}
                  onClick={() => setChartTab('pool')}
                >
                  {t('mining.chartPoolEquity')}
                </button>
              </div>
              {activeChartTab === 'scatter' && (
                <div className="segmented">
                  <button
                    type="button"
                    className={`segmented-btn ${scatterY === 'oos' ? 'active' : ''}`}
                    onClick={() => setScatterY('oos')}
                  >
                    {t('mining.scatterOos')}
                  </button>
                  <button
                    type="button"
                    className={`segmented-btn ${scatterY === 'val' ? 'active' : ''}`}
                    onClick={() => setScatterY('val')}
                  >
                    {t('mining.scatterVal')}
                  </button>
                </div>
              )}
              {activeChartTab === 'heatmap' && report.corr_matrices.library_keys.length > 0 && (
                <div className="segmented">
                  <button
                    type="button"
                    className={`segmented-btn ${heatmapMode === 'pool' ? 'active' : ''}`}
                    onClick={() => setHeatmapMode('pool')}
                  >
                    {t('mining.heatmapPool')}
                  </button>
                  <button
                    type="button"
                    className={`segmented-btn ${heatmapMode === 'library' ? 'active' : ''}`}
                    onClick={() => setHeatmapMode('library')}
                  >
                    {t('mining.heatmapLibrary')}
                  </button>
                </div>
              )}
            </div>
          }
        >
          {activeChartTab === 'evolution' && <EChart key={`${run.id}-evo`} option={evoOption} height={220} />}
          {activeChartTab === 'scatter' && (
            <EChart key={`${run.id}-sc-${scatterY}`} option={scatterOption} height={220} onEvents={scatterEvents} />
          )}
          {activeChartTab === 'heatmap' && heatmapOption && (
            <EChart key={`${run.id}-hm-${heatmapMode}`} option={heatmapOption} height={235} />
          )}
          {activeChartTab === 'pool' && (
            <EChart key={`${run.id}-peq`} option={poolEqOption} height={235} preserveDataZoom />
          )}
        </Card>
      </div>

      <div className="result-details">
        <div className="mine-table-toolbar">
          <div className="segmented">
            <button
              type="button"
              className={`segmented-btn ${filterMode === 'all' ? 'active' : ''}`}
              onClick={() => setFilterMode('all')}
            >
              {t('mining.filterAll', { count: report.candidates.length })}
            </button>
            <button
              type="button"
              className={`segmented-btn ${filterMode === 'passed' ? 'active' : ''}`}
              onClick={() => setFilterMode('passed')}
            >
              {t('mining.filterPassed', { count: passedCount })}
            </button>
            <button
              type="button"
              className={`segmented-btn ${filterMode === 'orthogonal' ? 'active' : ''}`}
              onClick={() => setFilterMode('orthogonal')}
            >
              {t('mining.filterOrthogonal', { count: orthoCount })}
            </button>
          </div>
          <div className="spacer" />
          <select
            className="mine-sort-select"
            aria-label="Sort candidates"
            value={sortKey}
            onChange={(e) => setSortKey(e.target.value as typeof sortKey)}
          >
            <option value="rank"># Val Rank</option>
            <option value="oos_icir">{t('mining.colOos')}</option>
            <option value="val_icir">{t('mining.colVal')}</option>
            <option value="oos_sharpe">{t('mining.colOosSharpe')}</option>
            <option value="turnover">{t('mining.colTurnover')}</option>
            <option value="nodes">{t('mining.colComplexity')}</option>
          </select>
        </div>

        <Table
          columns={columns}
          rows={filteredCandidates}
          rowKey={(r) => r.id}
          onRowClick={(r) => setSelectedId(r.id)}
          rowClassName={(r) =>
            [selectedCand?.id === r.id ? 'row-open' : '', 'row-selectable'].filter(Boolean).join(' ')
          }
          maxHeight={300}
        />

        {selectedCand && (
          <div className="mine-inspector">
            <Card
              title={`${t('mining.inspectorTitle')} · #${selectedCand.rank}`}
              actions={
                <div className="toolbar">
                  <button
                    type="button"
                    className={`btn btn-xs ${isPreviewing(selectedCand.id) ? 'btn-soft' : ''}`}
                    onClick={() => togglePreview(selectedCand)}
                  >
                    <Icon name="eye" size={12} />
                    {isPreviewing(selectedCand.id) ? t('mining.exitPreview') : t('mining.previewOnChart')}
                  </button>
                  <button type="button" className="btn btn-xs" onClick={() => copyExpr(selectedCand.expr)}>
                    <Icon name="copy" size={12} />
                    {t('mining.copyExpr')}
                  </button>
                  <button type="button" className="btn btn-xs" onClick={() => onOpenSandbox(selectedCand.expr)}>
                    <Icon name="code" size={12} />
                    {t('mining.openInSandbox')}
                  </button>
                  <button type="button" className="btn btn-xs" onClick={() => onAddSeed(selectedCand.expr)}>
                    <Icon name="plus" size={12} />
                    {t('mining.addToSeeds')}
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs btn-primary"
                    onClick={() => onOpenExport(selectedCand)}
                  >
                    <Icon name="download" size={12} />
                    {t('mining.exportFactor')}
                  </button>
                </div>
              }
            >
              <div className="mine-inspector-body">
                <div className="mine-explain-line">
                  <strong>{t('mining.explanation')}:</strong>{' '}
                  {isZh ? selectedCand.explanation_zh : selectedCand.explanation_en}
                </div>

                <div className="grid-2">
                  {candEqOption && (
                    <EChart key={`${run.id}-ceq-${selectedCand.id}`} option={candEqOption} height={175} />
                  )}
                  {candYearOption && (
                    <EChart key={`${run.id}-cyr-${selectedCand.id}`} option={candYearOption} height={175} />
                  )}
                </div>

                <div className="grid-2" style={{ marginTop: 8 }}>
                  <div>
                    <div className="field-hint" style={{ marginBottom: 4 }}>
                      {t('mining.astStructure')} ({selectedCand.stats.nodes}n · d{selectedCand.stats.depth} · lookback{' '}
                      {selectedCand.stats.max_lookback}d)
                    </div>
                    <pre className="mine-ast-pre">{renderAstText(selectedCand.ast)}</pre>
                  </div>
                  <div>
                    <div className="field-hint" style={{ marginBottom: 4 }}>
                      {t('mining.similarLibrary')}
                    </div>
                    {selectedCand.most_similar_lib.length === 0 ? (
                      <p className="field-hint">{t('mining.noSimilarLibrary')}</p>
                    ) : (
                      <div className="mine-sim-list">
                        {selectedCand.most_similar_lib.map((item) => (
                          <div key={item.key} className="mine-sim-row">
                            <span className="mono">{item.key}</span>
                            <span className="badge badge-neutral">{item.category}</span>
                            <div className="spacer" />
                            <strong className={`num${item.redundant ? ' num-neg' : ''}`}>
                              {item.signal_corr.toFixed(3)}
                            </strong>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            </Card>
          </div>
        )}
      </div>
    </div>
  )
}
