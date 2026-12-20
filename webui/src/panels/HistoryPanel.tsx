import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { strategiesApi } from '../api/endpoints'
import type { FactorItemInput, RunSummary } from '../api/types'
import { RunHistory } from '../components/RunHistory'
import { useWorkspace } from '../shell/workspaceStore'

type RunKindFilter = 'all' | 'backtest' | 'factor'

export function HistoryPanel() {
  const { t } = useTranslation()
  const {
    runId,
    setRunId,
    factorRunId,
    setFactorRunId,
    prefillBacktest,
    prefillFactor,
  } = useWorkspace()
  const [kindFilter, setKindFilter] = useState<RunKindFilter>('all')
  const { data: strategies } = useQuery({ queryKey: ['strategies'], queryFn: strategiesApi.list })

  const openRun = (run: RunSummary) => {
    if (run.kind === 'factor') {
      const rawFactors = Array.isArray(run.params?.factors) ? (run.params.factors as FactorItemInput[]) : []
      if (rawFactors.length > 0 && run.start && run.end) {
        prefillFactor(
          {
            factors: rawFactors,
            symbols: run.symbols,
            start: run.start,
            end: run.end,
            roll_mode: run.config?.roll_mode,
            mode: run.config?.mode,
            preprocess: run.config?.preprocess,
            combine_method: run.config?.combine_method,
            horizons: run.config?.horizons,
            rebalance_days: run.config?.rebalance_days,
            n_quantiles: run.config?.n_quantiles,
            weighting: run.config?.weighting,
            vol_window: run.config?.vol_window,
            cost_bps: run.config?.cost_bps,
            buffer: run.config?.buffer,
            ts_threshold: run.config?.ts_threshold,
            check_library_corr: run.config?.check_library_corr,
          },
          run.id,
        )
      } else {
        setFactorRunId(run.id, { openFactorTab: true })
      }
      return
    }

    const strategyKey = strategies?.find((s) => s.class_name === run.strategy)?.key
    if (strategyKey && run.start && run.end && run.cash !== null && run.slippage !== null) {
      prefillBacktest(
        {
          strategy: strategyKey,
          symbols: run.symbols,
          start: run.start,
          end: run.end,
          cash: run.cash,
          slippage: run.slippage,
          roll_mode: run.config?.roll_mode,
          limit_lock_pct: run.config?.limit_lock_pct,
          min_volume: run.config?.min_volume,
          params: run.params ?? {},
        },
        run.id,
      )
    } else {
      setRunId(run.id, { openBacktestTab: true })
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div className="field-label-row">
        <div className="segmented" role="group" aria-label={t('runs.filterKind')}>
          {(['all', 'backtest', 'factor'] as const).map((k) => (
            <button
              key={k}
              type="button"
              className={`segmented-btn ${kindFilter === k ? 'active' : ''}`}
              aria-pressed={kindFilter === k}
              onClick={() => setKindFilter(k)}
            >
              {k === 'all' ? t('runs.kindAll') : k === 'backtest' ? t('runs.kindBacktest') : t('runs.kindFactor')}
            </button>
          ))}
        </div>
      </div>
      <RunHistory
        kind={kindFilter === 'all' ? undefined : kindFilter}
        onOpen={openRun}
        onDeleted={(id) => {
          if (runId === id) setRunId(null)
          if (factorRunId === id) setFactorRunId(null)
        }}
        openRunId={kindFilter === 'factor' ? factorRunId : runId}
        openFactorRunId={factorRunId}
      />
    </div>
  )
}
