import { useQuery } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from '../api/client'
import { miningApi, runsApi } from '../api/endpoints'
import type {
  FactorMode,
  FactorPreprocess,
  MineCandidate,
  MineFeatureGroup,
  MineMethod,
  MineObjective,
  MineOpGroup,
  MineSplitMode,
  RollMode,
  RunDetail,
} from '../api/types'
import { Icon } from '../components/Icon'
import { JobProgress } from '../components/JobProgress'
import { useToast } from '../components/toastStore'
import { useStickyState } from '../hooks/useStickyState'
import { useJobLifecycle, useJobs } from '../shell/jobsStore'
import { useHotkeys } from '../shell/useHotkeys'
import { useWorkspace, type MinePrefill } from '../shell/workspaceStore'
import { ExprSandboxModal } from './ExprSandboxModal'
import { MiningExportModal, type ExportDraft } from './MiningExportModal'
import { MiningForm, type SplitPresetKey } from './MiningForm'
import { MiningResults } from './MiningResults'
import { sharedFormDefaults } from './sharedFormDefaults'

function parseWindows(raw: string): number[] | null {
  const parts = raw
    .split(/[,\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (parts.length === 0 || parts.length > 12) return null
  const nums = parts.map(Number)
  if (nums.some((n) => !Number.isInteger(n) || n < 2 || n > 252)) return null
  return Array.from(new Set(nums)).sort((a, b) => a - b)
}

function deriveSplitPreset(prefill?: MinePrefill): SplitPresetKey | undefined {
  if (!prefill) return undefined
  if (prefill.split_mode === 'walk_forward') return 'wf3'
  if (prefill.val_start && prefill.oos_start) return 'custom'
  if (prefill.train_ratio === 0.7 && prefill.val_ratio === 0.15) return '70_15_15'
  if (prefill.train_ratio !== undefined) return '60_20_20'
  return undefined
}

function makeSuggestedKey(cand: MineCandidate | null, fallbackSuffix: string): string {
  const feats = cand?.stats.features.slice(0, 2).join('_') || fallbackSuffix
  const clean = `mined_${feats}`.toLowerCase().replace(/[^a-z0-9_]/g, '').replace(/_+/g, '_')
  return clean.slice(0, 36)
}

export function MiningPanel({ prefill }: { prefill?: MinePrefill }) {
  const { t } = useTranslation()
  const jobs = useJobs()
  const job = jobs.mine
  const lifecycle = useJobLifecycle()
  const toast = useToast()
  const {
    chartSymbol,
    setChartSymbol,
    universe,
    toggleUniverse,
    setSidebarOpen,
    mineRunId,
    setMineOverlay,
    prefillFactor,
    prefillBacktest,
  } = useWorkspace()

  const [initialPrefill] = useState<MinePrefill | undefined>(prefill)
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [sandboxOpen, setSandboxOpen] = useState(false)
  const [sandboxExpr, setSandboxExpr] = useState('')
  const [exportDraft, setExportDraft] = useState<ExportDraft | null>(null)

  const { data: meta } = useQuery({
    queryKey: ['mining-meta'],
    queryFn: miningApi.meta,
    staleTime: 10 * 60 * 1000,
  })

  const [mode, setMode] = useStickyState<FactorMode>('mineMode', 'cs', initialPrefill?.mode)
  const [method, setMethod] = useStickyState<MineMethod>('mineMethod', 'hybrid', initialPrefill?.method)
  const [start, setStart] = useStickyState('mineStart', sharedFormDefaults.start, initialPrefill?.start)
  const [end, setEnd] = useStickyState('mineEnd', sharedFormDefaults.end, initialPrefill?.end)
  const [splitPreset, setSplitPreset] = useStickyState<SplitPresetKey>(
    'mineSplitPreset',
    '60_20_20',
    deriveSplitPreset(initialPrefill),
  )
  const [valStart, setValStart] = useStickyState('mineValStart', '2023-01-01', initialPrefill?.val_start ?? undefined)
  const [oosStart, setOosStart] = useStickyState('mineOosStart', '2024-06-01', initialPrefill?.oos_start ?? undefined)
  const [featureGroups, setFeatureGroups] = useStickyState<MineFeatureGroup[]>(
    'mineFeatureGroups',
    ['ohlc', 'flow', 'term_structure'],
    initialPrefill?.feature_groups,
  )
  const [opGroups, setOpGroups] = useStickyState<MineOpGroup[]>(
    'mineOpGroups',
    ['trend', 'extremes', 'volatility_corr', 'cross_section', 'math'],
    initialPrefill?.op_groups,
  )
  const [windowsText, setWindowsText] = useStickyState(
    'mineWindows',
    '5, 10, 20, 40, 60, 120',
    initialPrefill?.windows ? initialPrefill.windows.join(', ') : undefined,
  )
  const [horizon, setHorizon] = useStickyState<number>('mineHorizon', 5, initialPrefill?.horizon)
  const [rebalanceDays, setRebalanceDays] = useStickyState<number>(
    'mineRebalance',
    5,
    initialPrefill?.rebalance_days,
  )
  const [costBps, setCostBps] = useStickyState<number>('mineCostBps', 2, initialPrefill?.cost_bps)
  const [tsThreshold, setTsThreshold] = useStickyState<number>('mineTsThreshold', 0, initialPrefill?.ts_threshold)
  const [objective, setObjective] = useStickyState<MineObjective>(
    'mineObjective',
    'icir',
    initialPrefill?.objective,
  )
  const [maxCorr, setMaxCorr] = useStickyState<number>('mineMaxCorr', 0.7, initialPrefill?.max_corr)
  const [maxDepth, setMaxDepth] = useStickyState<number>('mineMaxDepth', 4, initialPrefill?.max_depth)
  const [excludeLibRedundant, setExcludeLibRedundant] = useStickyState<boolean>(
    'mineExcludeLib',
    true,
    initialPrefill?.exclude_library_redundant,
  )
  const [usePoolOrthogonal, setUsePoolOrthogonal] = useStickyState<boolean>(
    'minePoolOrtho',
    true,
    initialPrefill?.use_pool_orthogonal,
  )
  const [rollMode, setRollMode] = useStickyState<RollMode>('rollMode', 'calendar', initialPrefill?.roll_mode)
  const [preprocess, setPreprocess] = useStickyState<FactorPreprocess>(
    'minePreprocess',
    'auto',
    initialPrefill?.preprocess,
  )
  const [populationSize, setPopulationSize] = useStickyState<number>(
    'minePop',
    160,
    initialPrefill?.population_size,
  )
  const [generations, setGenerations] = useStickyState<number>('mineGen', 15, initialPrefill?.generations)
  const [topK, setTopK] = useStickyState<number>('mineTopK', 20, initialPrefill?.top_k)
  const [seed, setSeed] = useStickyState<number>('mineSeed', 42, initialPrefill?.seed)
  const [maxTurnover, setMaxTurnover] = useStickyState<number>('mineMaxTo', 40, undefined)
  const [parsimony, setParsimony] = useStickyState<number>('mineParsimony', 0.008, undefined)
  const [customSeedsText, setCustomSeedsText] = useStickyState(
    'mineCustomSeeds',
    '',
    initialPrefill?.custom_seeds ? initialPrefill.custom_seeds.join('\n') : undefined,
  )

  const windows = useMemo(() => parseWindows(windowsText), [windowsText])
  const effOpGroups = useMemo(
    () => (mode === 'ts' ? opGroups.filter((g) => g !== 'cross_section') : opGroups),
    [mode, opGroups],
  )
  const effPreprocess: FactorPreprocess =
    mode === 'ts' && (preprocess === 'rank' || preprocess === 'zscore') ? 'auto' : preprocess

  const splitMode: MineSplitMode = splitPreset === 'wf3' ? 'walk_forward' : 'holdout'
  const trainRatio = splitPreset === '70_15_15' ? 0.7 : 0.6
  const valRatio = splitPreset === '70_15_15' ? 0.15 : 0.2
  const windowValid = start !== '' && end !== '' && start < end
  const splitDatesValid =
    splitPreset !== 'custom' || (valStart !== '' && oosStart !== '' && start < valStart && valStart < oosStart && oosStart < end)
  const csUniverseValid = mode !== 'cs' || universe.length >= 2
  const horizonValid = Number.isInteger(horizon) && horizon >= 1 && horizon <= 60
  const rebalanceValid = Number.isInteger(rebalanceDays) && rebalanceDays >= 1 && rebalanceDays <= 60
  const costValid = Number.isFinite(costBps) && costBps >= 0 && costBps <= 100
  const maxCorrValid = Number.isFinite(maxCorr) && maxCorr >= 0.2 && maxCorr <= 0.98
  const maxDepthValid = Number.isInteger(maxDepth) && maxDepth >= 2 && maxDepth <= 6
  const popValid = Number.isInteger(populationSize) && populationSize >= 20 && populationSize <= 600
  const genValid = Number.isInteger(generations) && generations >= 1 && generations <= 50

  const canRun =
    !submitting &&
    !job.isActive &&
    universe.length > 0 &&
    csUniverseValid &&
    windowValid &&
    splitDatesValid &&
    featureGroups.length > 0 &&
    effOpGroups.length > 0 &&
    windows !== null &&
    horizonValid &&
    rebalanceValid &&
    costValid &&
    maxCorrValid &&
    maxDepthValid &&
    popValid &&
    genValid

  const runMining = async () => {
    if (!canRun || !windows) return
    setSubmitting(true)
    setError(null)
    try {
      const customSeeds = customSeedsText
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
      const { job_id, run_id } = await miningApi.run({
        symbols: universe,
        start,
        end,
        roll_mode: rollMode,
        mode,
        method,
        split_mode: splitMode,
        train_ratio: trainRatio,
        val_ratio: valRatio,
        val_start: splitPreset === 'custom' ? valStart : null,
        oos_start: splitPreset === 'custom' ? oosStart : null,
        feature_groups: featureGroups,
        op_groups: effOpGroups,
        windows,
        horizon,
        rebalance_days: rebalanceDays,
        preprocess: effPreprocess,
        cost_bps: costBps,
        ts_threshold: mode === 'ts' ? tsThreshold : 0,
        objective,
        max_corr: maxCorr,
        exclude_library_redundant: excludeLibRedundant,
        use_pool_orthogonal: usePoolOrthogonal,
        max_depth: maxDepth,
        max_turnover: maxTurnover,
        parsimony,
        population_size: populationSize,
        generations,
        seed,
        top_k: topK,
        custom_seeds: customSeeds,
      })
      lifecycle.trackMineRun(run_id)
      job.start(job_id)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }

  useHotkeys({
    'mod+enter': () => {
      if (canRun && !sandboxOpen && !exportDraft) void runMining()
    },
  })

  const { data: run } = useQuery<RunDetail>({
    queryKey: ['run', mineRunId],
    queryFn: () => runsApi.get(mineRunId as string),
    enabled: mineRunId !== null,
    staleTime: 5 * 60 * 1000,
  })
  const activeReport = run?.kind === 'mine' ? run.mine_report ?? null : null

  const toggleFeatureGroup = (g: MineFeatureGroup) => {
    setFeatureGroups((prev) => (prev.includes(g) ? prev.filter((x) => x !== g) : [...prev, g]))
  }
  const toggleOpGroup = (g: MineOpGroup) => {
    setOpGroups((prev) => (prev.includes(g) ? prev.filter((x) => x !== g) : [...prev, g]))
  }
  const appendSeed = (expr: string) => {
    setCustomSeedsText((prev) => {
      const existing = prev
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
      if (existing.includes(expr.trim())) return prev
      return [...existing, expr.trim()].join('\n')
    })
    toast.push({ kind: 'success', title: t('mining.addedToSeeds') })
  }

  return (
    <div className="panel-split">
      <div className="panel-rail">
        <div className="panel-rail-scroll">
          <MiningForm
            meta={meta}
            mode={mode}
            onModeChange={(next) => {
              setMode(next)
              if (next === 'ts' && (preprocess === 'rank' || preprocess === 'zscore')) setPreprocess('auto')
            }}
            method={method}
            onMethodChange={setMethod}
            universe={universe}
            onToggleUniverse={toggleUniverse}
            onManageUniverse={() => setSidebarOpen(true)}
            start={start}
            onStartChange={setStart}
            end={end}
            onEndChange={setEnd}
            splitPreset={splitPreset}
            onSplitPresetChange={setSplitPreset}
            valStart={valStart}
            onValStartChange={setValStart}
            oosStart={oosStart}
            onOosStartChange={setOosStart}
            featureGroups={featureGroups}
            onToggleFeatureGroup={toggleFeatureGroup}
            opGroups={opGroups}
            onToggleOpGroup={toggleOpGroup}
            windowsText={windowsText}
            onWindowsTextChange={setWindowsText}
            horizon={horizon}
            onHorizonChange={setHorizon}
            rebalanceDays={rebalanceDays}
            onRebalanceDaysChange={setRebalanceDays}
            costBps={costBps}
            onCostBpsChange={setCostBps}
            tsThreshold={tsThreshold}
            onTsThresholdChange={setTsThreshold}
            objective={objective}
            onObjectiveChange={setObjective}
            maxCorr={maxCorr}
            onMaxCorrChange={setMaxCorr}
            maxDepth={maxDepth}
            onMaxDepthChange={setMaxDepth}
            excludeLibRedundant={excludeLibRedundant}
            onExcludeLibRedundantChange={setExcludeLibRedundant}
            usePoolOrthogonal={usePoolOrthogonal}
            onUsePoolOrthogonalChange={setUsePoolOrthogonal}
            rollMode={rollMode}
            onRollModeChange={setRollMode}
            preprocess={effPreprocess}
            onPreprocessChange={setPreprocess}
            populationSize={populationSize}
            onPopulationSizeChange={setPopulationSize}
            generations={generations}
            onGenerationsChange={setGenerations}
            topK={topK}
            onTopKChange={setTopK}
            seed={seed}
            onSeedChange={setSeed}
            maxTurnover={maxTurnover}
            onMaxTurnoverChange={setMaxTurnover}
            parsimony={parsimony}
            onParsimonyChange={setParsimony}
            customSeedsText={customSeedsText}
            onCustomSeedsTextChange={setCustomSeedsText}
            windowValid={windowValid}
            splitDatesValid={splitDatesValid}
            windowsValid={windows !== null}
            horizonValid={horizonValid}
            rebalanceValid={rebalanceValid}
            costValid={costValid}
            maxCorrValid={maxCorrValid}
            maxDepthValid={maxDepthValid}
            popValid={popValid}
            genValid={genValid}
          />

          {error && <div className="hint-banner warning">{error}</div>}
          {!csUniverseValid && <div className="hint-banner warning">{t('factors.csMinSymbols')}</div>}
          {!windowValid && <div className="hint-banner warning">{t('common.windowInverted')}</div>}
          {!splitDatesValid && <div className="hint-banner warning">{t('mining.splitDatesInvalid')}</div>}
          {featureGroups.length === 0 && <div className="hint-banner warning">{t('mining.selectOneFeature')}</div>}
          {effOpGroups.length === 0 && <div className="hint-banner warning">{t('mining.selectOneOp')}</div>}
          {windows === null && <div className="hint-banner warning">{t('mining.windowsInvalid')}</div>}

          {job.state && (
            <div className="job-progress-block">
              <JobProgress
                state={job.state}
                logs={job.logs}
                onCancel={job.cancel}
                streaming={job.streaming}
                lost={job.lost}
              />
            </div>
          )}
        </div>

        <div className="backtest-run-dock">
          <div className="backtest-run-summary">
            <span>{t('backtest.runSummary', { count: universe.length })}</span>
            <span className="num">
              {start || '—'} → {end || '—'}
            </span>
          </div>
          <div className="backtest-run-actions">
            <button
              type="button"
              className="btn btn-primary"
              style={{ flex: 1 }}
              onClick={() => void runMining()}
              disabled={!canRun}
              title={t('mining.runHint')}
            >
              {job.isActive ? <span className="spinner" /> : <Icon name="sparkles" size={14} />}
              {t('mining.runMine')}
            </button>
            <button
              type="button"
              className="btn"
              title={t('mining.sandboxHint')}
              onClick={() => {
                setSandboxExpr('')
                setSandboxOpen(true)
              }}
            >
              <Icon name="code" size={14} />
              {t('mining.sandboxBtn')}
            </button>
          </div>
        </div>
      </div>

      <div className="panel-main">
        {run && activeReport ? (
          <MiningResults
            run={run}
            report={activeReport}
            onOpenExport={(cand) =>
              setExportDraft({
                expr: cand.expr,
                direction: cand.direction,
                suggestedKey: makeSuggestedKey(cand, `r${cand.rank}`),
                suggestedLabel: `Mined #${cand.rank}`,
                mode: activeReport.mode,
              })
            }
            onOpenSandbox={(expr) => {
              setSandboxExpr(expr)
              setSandboxOpen(true)
            }}
            onAddSeed={appendSeed}
          />
        ) : (
          <div className="empty-state">
            <span className="empty-state-icon">
              <Icon name="sparkles" size={18} />
            </span>
            <span className="empty-state-title">{t('mining.noRunYet')}</span>
            <p className="empty-state-hint">{t('mining.noRunYetHint')}</p>
          </div>
        )}
      </div>

      {sandboxOpen && (
        <ExprSandboxModal
          key={`${sandboxExpr}:${mode}`}
          open={sandboxOpen}
          initialExpr={sandboxExpr}
        meta={meta}
        symbols={universe}
        chartSymbol={chartSymbol}
        start={start}
        end={end}
        rollMode={rollMode}
        mode={mode}
        preprocess={effPreprocess}
        horizon={horizon}
        rebalanceDays={rebalanceDays}
        costBps={costBps}
        tsThreshold={mode === 'ts' ? tsThreshold : 0}
        splitMode={splitMode}
        trainRatio={trainRatio}
        valRatio={valRatio}
        valStart={splitPreset === 'custom' ? valStart : null}
        oosStart={splitPreset === 'custom' ? oosStart : null}
        onClose={() => setSandboxOpen(false)}
        onPreviewOnChart={(expr, direction, splits) => {
          if (universe.length > 0 && !universe.includes(chartSymbol)) {
            setChartSymbol(universe[0])
          }
          setMineOverlay({
            source: 'sandbox',
            expr,
            direction,
            mode,
            preprocess: effPreprocess,
            rollMode,
            horizon,
            rebalanceDays,
            costBps,
            tsThreshold: mode === 'ts' ? tsThreshold : 0,
            splitMode,
            trainRatio,
            valRatio,
            valStart: splitPreset === 'custom' ? valStart : null,
            oosStart: splitPreset === 'custom' ? oosStart : null,
            symbols: [...universe],
            start,
            end,
            splits,
          })
        }}
        onAddToSeeds={appendSeed}
        onExport={(expr, direction) =>
          setExportDraft({
            expr,
            direction,
            suggestedKey: 'mined_custom_alpha',
            suggestedLabel: 'Mined Custom Alpha',
            mode,
          })
        }
        />
      )}

      {exportDraft && (
        <MiningExportModal
          key={`${exportDraft.suggestedKey}:${exportDraft.expr}:${exportDraft.direction}`}
          draft={exportDraft}
        onClose={() => setExportDraft(null)}
        onEvaluateFactor={(exportedKey, effMode) =>
          prefillFactor({
            factors: [{ key: exportedKey, weight: 1 }],
            symbols: run?.symbols?.length ? run.symbols : [...universe],
            start: run?.start ?? start,
            end: run?.end ?? end,
            roll_mode: run?.config?.roll_mode ?? rollMode,
            mode: effMode,
            rebalance_days: rebalanceDays,
            cost_bps: costBps,
            check_library_corr: true,
          })
        }
        onBacktestFactor={(exportedKey, effMode) =>
          prefillBacktest({
            strategy: 'factor_portfolio',
            symbols: run?.symbols?.length ? run.symbols : [...universe],
            start: run?.start ?? start,
            end: run?.end ?? end,
            roll_mode: run?.config?.roll_mode ?? rollMode,
            params: {
              factor_spec: exportedKey,
              mode: effMode,
              rebalance_days: rebalanceDays,
            },
          })
        }
        />
      )}
    </div>
  )
}
