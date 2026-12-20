import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from '../api/client'
import { factorsApi, runsApi } from '../api/endpoints'
import type {
  FactorCombineMethod,
  FactorInfo,
  FactorItemInput,
  FactorMode,
  FactorPreprocess,
  FactorWeighting,
  RollMode,
  RunDetail,
} from '../api/types'
import { effectiveParams, seedParamDraft, type ParamFieldErrors } from '../chart/indicatorParams'
import { Icon } from '../components/Icon'
import { JobProgress } from '../components/JobProgress'
import { useToast } from '../components/toastStore'
import { useStickyState } from '../hooks/useStickyState'
import { useJobLifecycle, useJobs } from '../shell/jobsStore'
import { useHotkeys } from '../shell/useHotkeys'
import { useWorkspace, type FactorPrefill } from '../shell/workspaceStore'
import { FactorForm, type FactorDraftRow } from './FactorForm'
import { FactorResults } from './FactorResults'
import { sharedFormDefaults } from './sharedFormDefaults'

let nextRowSeq = 1
function makeRowId(): string {
  nextRowSeq += 1
  return `f-${Date.now().toString(36)}-${nextRowSeq}`
}

function defaultFactorRows(): FactorDraftRow[] {
  return [{ id: 'f-default', key: 'vol_adj_momentum', weight: '1', paramDraft: {} }]
}

function sanitizeStoredRows(raw: unknown): FactorDraftRow[] {
  if (!Array.isArray(raw) || raw.length === 0) return defaultFactorRows()
  const valid = raw
    .filter((item): item is FactorDraftRow => {
      if (!item || typeof item !== 'object') return false
      const rec = item as Record<string, unknown>
      return typeof rec.id === 'string' && typeof rec.key === 'string' && typeof rec.weight === 'string'
    })
    .map((item) => ({
      id: item.id,
      key: item.key,
      weight: item.weight,
      paramDraft:
        item.paramDraft && typeof item.paramDraft === 'object' && !Array.isArray(item.paramDraft)
          ? item.paramDraft
          : {},
    }))
  return valid.length > 0 ? valid : defaultFactorRows()
}

function parseHorizons(raw: string): number[] | null {
  const parts = raw
    .split(/[,\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (parts.length === 0 || parts.length > 6) return null
  const nums = parts.map(Number)
  if (nums.some((n) => !Number.isInteger(n) || n < 1 || n > 120)) return null
  return Array.from(new Set(nums)).sort((a, b) => a - b)
}

function formatFactorSpec(items: FactorItemInput[]): string {
  if (items.length === 1 && items[0].weight === 1 && (!items[0].params || Object.keys(items[0].params).length === 0)) {
    return items[0].key
  }
  return JSON.stringify(
    items.map((it) => ({
      key: it.key,
      weight: it.weight,
      ...(it.params && Object.keys(it.params).length > 0 ? { params: it.params } : {}),
    })),
  )
}

function seedRowsFromPrefill(
  prefill: FactorPrefill | undefined,
  catalog?: FactorInfo[],
): FactorDraftRow[] | undefined {
  if (!prefill?.factors || prefill.factors.length === 0) return undefined
  return prefill.factors.map((it) => {
    const info = catalog?.find((f) => f.key === it.key)
    const paramDraft = info
      ? seedParamDraft(info, it.params)
      : Object.fromEntries(Object.entries(it.params ?? {}).map(([k, v]) => [k, String(v)]))
    return {
      id: makeRowId(),
      key: it.key,
      weight: String(it.weight ?? 1),
      paramDraft,
    }
  })
}

export function FactorPanel({ prefill }: { prefill?: FactorPrefill }) {
  const { t } = useTranslation()
  const jobs = useJobs()
  const job = jobs.factor
  const lifecycle = useJobLifecycle()
  const queryClient = useQueryClient()
  const toast = useToast()
  const {
    universe,
    setUniverse,
    toggleUniverse,
    setSidebarOpen,
    factorRunId,
    prefillBacktest,
  } = useWorkspace()

  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [initialPrefill] = useState<FactorPrefill | undefined>(prefill)

  const { data: catalog } = useQuery({ queryKey: ['factors'], queryFn: factorsApi.list })

  const reloadFactors = useMutation({
    mutationFn: factorsApi.reload,
    onSuccess: (data) => {
      void queryClient.invalidateQueries({ queryKey: ['factors'] })
      toast.push({ kind: 'success', title: t('factors.reloadedFactors', { count: data.factors.length }) })
    },
    onError: (err) => {
      toast.push({ kind: 'error', title: t('factors.reloadFactorsFailed'), message: errorMessage(err) })
    },
  })

  const [mode, setMode] = useStickyState<FactorMode>('factorMode', 'cs', initialPrefill?.mode)
  const [combineMethod, setCombineMethod] = useStickyState<FactorCombineMethod>(
    'factorCombine',
    'weighted',
    initialPrefill?.combine_method,
  )
  const [preprocess, setPreprocess] = useStickyState<FactorPreprocess>(
    'factorPreprocess',
    'auto',
    initialPrefill?.preprocess,
  )
  const [start, setStart] = useStickyState('start', sharedFormDefaults.start, initialPrefill?.start)
  const [end, setEnd] = useStickyState('end', sharedFormDefaults.end, initialPrefill?.end)
  const [rollMode, setRollMode] = useStickyState<RollMode>('rollMode', 'calendar', initialPrefill?.roll_mode)
  const [horizonsText, setHorizonsText] = useStickyState(
    'factorHorizons',
    '1, 5, 10, 20',
    initialPrefill?.horizons ? initialPrefill.horizons.join(', ') : undefined,
  )
  const [rebalanceDays, setRebalanceDays] = useStickyState<number>(
    'factorRebalance',
    5,
    initialPrefill?.rebalance_days,
  )
  const [nQuantiles, setNQuantiles] = useStickyState<number>('factorQuantiles', 5, initialPrefill?.n_quantiles)
  const [weighting, setWeighting] = useStickyState<FactorWeighting>(
    'factorWeighting',
    'inv_vol',
    initialPrefill?.weighting,
  )
  const [volWindow, setVolWindow] = useStickyState<number>('factorVolWindow', 20, initialPrefill?.vol_window)
  const [costBps, setCostBps] = useStickyState<number>('factorCostBps', 2, initialPrefill?.cost_bps)
  const [buffer, setBuffer] = useStickyState<number>('factorBuffer', 0, initialPrefill?.buffer)
  const [tsThreshold, setTsThreshold] = useStickyState<number>(
    'factorTsThreshold',
    0,
    initialPrefill?.ts_threshold,
  )
  const [checkLibraryCorr, setCheckLibraryCorr] = useStickyState<boolean>(
    'factorCheckCorr',
    false,
    initialPrefill?.check_library_corr,
  )

  const [prefilledRows] = useState<FactorDraftRow[] | undefined>(() => seedRowsFromPrefill(initialPrefill))
  const [storedRows, setRows] = useStickyState<FactorDraftRow[]>('factorRows', defaultFactorRows, prefilledRows)
  const rawRows = useMemo(() => sanitizeStoredRows(storedRows), [storedRows])

  // Resolve defaults from the loaded catalog without calling setState inside an effect.
  const rows = useMemo<FactorDraftRow[]>(() => {
    if (!catalog) return rawRows
    const firstOk = catalog.find((f) => f.errors.length === 0)
    return rawRows.map((row) => {
      const match = catalog.find((f) => f.key === row.key && f.errors.length === 0) ?? firstOk
      if (!match) return row
      const prefillParams = initialPrefill?.factors?.find((it) => it.key === match.key)?.params
      const seeded = seedParamDraft(match, prefillParams)
      const mergedDraft =
        Object.keys(row.paramDraft).length > 0 ? { ...seeded, ...row.paramDraft } : seeded
      return {
        ...row,
        key: match.key,
        paramDraft: mergedDraft,
      }
    })
  }, [rawRows, catalog, initialPrefill])

  const rowValidation = useMemo(() => {
    const errors: Record<string, { weight?: boolean; params: ParamFieldErrors }> = {}
    const parsedItems: FactorItemInput[] = []
    let ok = rows.length > 0

    for (const row of rows) {
      const info = catalog?.find((f) => f.key === row.key)
      const w = Number(row.weight)
      const weightInvalid = !Number.isFinite(w) || w === 0
      const parsed = info
        ? effectiveParams(info, row.paramDraft)
        : { ok: false as const, params: null, errors: {} as ParamFieldErrors }
      const broken = !info || info.errors.length > 0
      errors[row.id] = { weight: weightInvalid, params: parsed.errors }
      if (broken || weightInvalid || !parsed.ok) {
        ok = false
      } else {
        parsedItems.push({ key: info.key, weight: w, params: parsed.params })
      }
    }
    return { ok, errors, items: parsedItems }
  }, [rows, catalog])

  const horizons = useMemo(() => parseHorizons(horizonsText), [horizonsText])
  const recommended = useMemo(() => {
    const seen = new Set<string>()
    const out: string[] = []
    for (const row of rows) {
      const info = catalog?.find((f) => f.key === row.key)
      for (const sym of info?.recommended_symbols ?? []) {
        if (!seen.has(sym)) {
          seen.add(sym)
          out.push(sym)
        }
      }
    }
    return out
  }, [rows, catalog])
  const windowValid = start !== '' && end !== '' && start <= end
  const rebalanceValid = Number.isInteger(rebalanceDays) && rebalanceDays >= 1 && rebalanceDays <= 60
  const quantilesValid = Number.isInteger(nQuantiles) && nQuantiles >= 2 && nQuantiles <= 10
  const volValid = Number.isInteger(volWindow) && volWindow >= 5 && volWindow <= 120
  const costValid = Number.isFinite(costBps) && costBps >= 0 && costBps <= 100
  const bufferValid = Number.isFinite(buffer) && buffer >= 0 && buffer <= 0.5
  const tsThresholdValid = mode !== 'ts' || (Number.isFinite(tsThreshold) && tsThreshold >= 0 && tsThreshold <= 2)
  const anyJobActive =
    jobs.backtest.isActive || jobs.factor.isActive || jobs.data.isActive || jobs.alert.isActive || jobs.dispatch.isActive

  const canRun =
    !submitting &&
    !job.isActive &&
    Boolean(catalog) &&
    rowValidation.ok &&
    universe.length > 0 &&
    windowValid &&
    horizons !== null &&
    rebalanceValid &&
    quantilesValid &&
    volValid &&
    costValid &&
    bufferValid &&
    tsThresholdValid

  const hasInlineBanner =
    !windowValid ||
    horizons === null ||
    !rebalanceValid ||
    !quantilesValid ||
    !volValid ||
    !costValid ||
    !bufferValid ||
    !tsThresholdValid

  const runBlockReason = submitting || job.isActive
    ? t('jobs.running')
    : !catalog
      ? t('common.loading')
      : !rowValidation.ok
        ? t('factors.fixFactors')
        : universe.length === 0
          ? t('workspace.noProducts')
          : !windowValid
            ? t('common.windowInverted')
            : horizons === null
              ? t('factors.horizonsInvalid')
              : !rebalanceValid
                ? t('factors.rebalanceInvalid')
                : !quantilesValid
                  ? t('factors.quantilesInvalid')
                  : !costValid
                    ? t('factors.costInvalid')
                    : !volValid
                      ? t('factors.volInvalid')
                      : !bufferValid
                        ? t('factors.bufferInvalid')
                        : !tsThresholdValid
                          ? t('factors.tsThresholdInvalid')
                          : null

  const runEvaluation = async () => {
    if (!canRun || !horizons) return
    setSubmitting(true)
    setError(null)
    try {
      const { job_id, run_id } = await factorsApi.evaluate({
        factors: rowValidation.items,
        symbols: universe,
        start,
        end,
        roll_mode: rollMode,
        mode,
        preprocess,
        combine_method: combineMethod,
        horizons,
        rebalance_days: rebalanceDays,
        n_quantiles: nQuantiles,
        weighting,
        vol_window: volWindow,
        cost_bps: costBps,
        buffer,
        ts_threshold: mode === 'ts' ? tsThreshold : 0,
        check_library_corr: checkLibraryCorr,
      })
      lifecycle.trackFactorRun(run_id)
      job.start(job_id)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }

  useHotkeys({
    'mod+enter': () => {
      if (canRun) void runEvaluation()
    },
  })

  const { data: run } = useQuery<RunDetail>({
    queryKey: ['run', factorRunId],
    queryFn: () => runsApi.get(factorRunId as string),
    enabled: factorRunId !== null,
    staleTime: 5 * 60 * 1000,
  })

  const activeReport = run?.kind === 'factor' ? run.factor_report ?? null : null

  const sendToBacktest = (items: FactorItemInput[], cfg?: {
    mode?: FactorMode
    preprocess?: FactorPreprocess
    combine_method?: FactorCombineMethod
    rebalance_days?: number
    n_quantiles?: number
    weighting?: FactorWeighting
    vol_window?: number
    buffer?: number
    ts_threshold?: number
    start?: string
    end?: string
    roll_mode?: RollMode
    symbols?: string[]
  }) => {
    const q = cfg?.n_quantiles ?? nQuantiles
    const effMode = cfg?.mode ?? mode
    const topPct = Math.max(0.05, Math.min(0.5, Number((1 / Math.max(2, q)).toFixed(2))))
    const rawThresh = cfg?.ts_threshold ?? tsThreshold
    const effTsThresh = effMode === 'ts' && Number.isFinite(rawThresh) ? Math.max(0, Math.min(2, rawThresh)) : 0
    prefillBacktest({
      strategy: 'factor_portfolio',
      symbols: cfg?.symbols ?? [...universe],
      start: cfg?.start ?? start,
      end: cfg?.end ?? end,
      roll_mode: cfg?.roll_mode ?? rollMode,
      params: {
        factor_spec: formatFactorSpec(items),
        mode: effMode,
        preprocess: cfg?.preprocess ?? preprocess,
        combine_method: cfg?.combine_method ?? combineMethod,
        rebalance_days: cfg?.rebalance_days ?? rebalanceDays,
        top_pct: topPct,
        ts_threshold: effTsThresh,
        weighting: cfg?.weighting ?? weighting,
        vol_window: cfg?.vol_window ?? volWindow,
        turnover_buffer: Math.max(0.05, cfg?.buffer ?? buffer),
      },
    })
  }

  const onAddRow = () => {
    const runnable = (catalog ?? []).filter((f) => f.errors.length === 0)
    if (runnable.length === 0 || rows.length >= 12) return
    const used = new Set(rows.map((r) => r.key))
    const pick = runnable.find((f) => !used.has(f.key)) ?? runnable[0]
    setRows([
      ...rows,
      { id: makeRowId(), key: pick.key, weight: '1', paramDraft: seedParamDraft(pick, {}) },
    ])
  }

  return (
    <div className="panel-split">
      <div className="panel-rail">
        <div className="panel-rail-scroll">
          <FactorForm
            catalog={catalog ?? []}
            rows={rows}
            rowErrors={rowValidation.errors}
            onAddRow={onAddRow}
            onRemoveRow={(id) => {
              if (rows.length > 1) setRows(rows.filter((r) => r.id !== id))
            }}
            onChangeKey={(id, key) => {
              const info = catalog?.find((f) => f.key === key)
              setRows(
                rows.map((r) =>
                  r.id === id ? { ...r, key, paramDraft: info ? seedParamDraft(info, {}) : {} } : r,
                ),
              )
            }}
            onChangeWeight={(id, raw) =>
              setRows(rows.map((r) => (r.id === id ? { ...r, weight: raw } : r)))
            }
            onChangeParamDraft={(id, name, raw) =>
              setRows(
                rows.map((r) => (r.id === id ? { ...r, paramDraft: { ...r.paramDraft, [name]: raw } } : r)),
              )
            }
            onResetRowParams={(id) =>
              setRows(
                rows.map((r) => {
                  if (r.id !== id) return r
                  const info = catalog?.find((f) => f.key === r.key)
                  return info ? { ...r, paramDraft: seedParamDraft(info, {}) } : r
                }),
              )
            }
            onReloadFactors={() => reloadFactors.mutate()}
            reloadingFactors={reloadFactors.isPending}
            canReloadFactors={!anyJobActive}
            mode={mode}
            onModeChange={setMode}
            combineMethod={combineMethod}
            onCombineMethodChange={setCombineMethod}
            preprocess={preprocess}
            onPreprocessChange={setPreprocess}
            universe={universe}
            recommended={recommended}
            onApplyRecommended={(syms) => setUniverse([...syms])}
            onToggleUniverse={toggleUniverse}
            onManageUniverse={() => setSidebarOpen(true)}
            start={start}
            onStartChange={setStart}
            end={end}
            onEndChange={setEnd}
            rollMode={rollMode}
            onRollModeChange={setRollMode}
            horizonsText={horizonsText}
            onHorizonsTextChange={setHorizonsText}
            rebalanceDays={rebalanceDays}
            onRebalanceDaysChange={setRebalanceDays}
            nQuantiles={nQuantiles}
            onNQuantilesChange={setNQuantiles}
            weighting={weighting}
            onWeightingChange={setWeighting}
            volWindow={volWindow}
            onVolWindowChange={setVolWindow}
            costBps={costBps}
            onCostBpsChange={setCostBps}
            buffer={buffer}
            onBufferChange={setBuffer}
            tsThreshold={tsThreshold}
            onTsThresholdChange={setTsThreshold}
            checkLibraryCorr={checkLibraryCorr}
            onCheckLibraryCorrChange={setCheckLibraryCorr}
            windowValid={windowValid}
            rebalanceValid={rebalanceValid}
            quantilesValid={quantilesValid}
            costValid={costValid}
            volValid={volValid}
            bufferValid={bufferValid}
            tsThresholdValid={tsThresholdValid}
            horizonsValid={horizons !== null}
          />

          {error && <div className="hint-banner warning">{error}</div>}
          {!windowValid && <div className="hint-banner warning">{t('common.windowInverted')}</div>}
          {horizons === null && <div className="hint-banner warning">{t('factors.horizonsInvalid')}</div>}
          {!rebalanceValid && <div className="hint-banner warning">{t('factors.rebalanceInvalid')}</div>}
          {!quantilesValid && <div className="hint-banner warning">{t('factors.quantilesInvalid')}</div>}
          {!costValid && <div className="hint-banner warning">{t('factors.costInvalid')}</div>}
          {!volValid && <div className="hint-banner warning">{t('factors.volInvalid')}</div>}
          {!bufferValid && <div className="hint-banner warning">{t('factors.bufferInvalid')}</div>}
          {!tsThresholdValid && <div className="hint-banner warning">{t('factors.tsThresholdInvalid')}</div>}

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
              onClick={() => void runEvaluation()}
              disabled={!canRun}
              title={runBlockReason ?? t('factors.runHint')}
            >
              {job.isActive ? <span className="spinner" /> : <Icon name="layers" size={14} />}
              {t('factors.runEval')}
            </button>
            <button
              type="button"
              className="btn btn-icon"
              disabled={!rowValidation.ok || universe.length === 0}
              title={t('factors.sendToBacktestHint')}
              aria-label={t('factors.sendToBacktest')}
              onClick={() => sendToBacktest(rowValidation.items)}
            >
              <Icon name="arrow-up-right" size={14} />
            </button>
          </div>
          {!canRun && runBlockReason && !hasInlineBanner && (
            <p className="run-block-reason">{runBlockReason}</p>
          )}
        </div>
      </div>

      <div className="panel-main">
        {run && activeReport ? (
          <FactorResults
            run={run}
            report={activeReport}
            onSendToBacktest={() =>
              sendToBacktest(
                activeReport.factors.map((f) => ({ key: f.key, weight: f.weight, params: f.params })),
                {
                  mode: activeReport.mode,
                  preprocess: activeReport.preprocess,
                  combine_method: activeReport.combine_method,
                  rebalance_days: activeReport.rebalance_days,
                  n_quantiles: Number(activeReport.summary.n_quantiles ?? nQuantiles),
                  weighting: activeReport.weighting,
                  vol_window: activeReport.vol_window,
                  buffer: activeReport.buffer,
                  ts_threshold: activeReport.ts_threshold,
                  start: run.start ?? start,
                  end: run.end ?? end,
                  roll_mode: run.config?.roll_mode ?? rollMode,
                  symbols: run.symbols.length > 0 ? run.symbols : [...universe],
                },
              )
            }
          />
        ) : (
          <div className="empty-state">
            <span className="empty-state-icon">
              <Icon name="layers" size={18} />
            </span>
            <span className="empty-state-title">{t('factors.noRunYet')}</span>
            <p className="empty-state-hint">{t('factors.noRunYetHint')}</p>
          </div>
        )}
      </div>
    </div>
  )
}
