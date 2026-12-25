import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { strategiesApi } from '../api/endpoints'
import type { FactorItemInput, RunSummary } from '../api/types'
import { RunHistory } from '../components/RunHistory'
import { useWorkspace } from '../shell/workspaceStore'

type RunKindFilter = 'all' | 'backtest' | 'factor' | 'mine'

export function HistoryPanel() {
  const { t } = useTranslation()
  const {
    runId,
    setRunId,
    factorRunId,
    setFactorRunId,
    mineRunId,
    setMineRunId,
    mineOverlay,
    setMineOverlay,
    prefillBacktest,
    prefillFactor,
    prefillMine,
  } = useWorkspace()
  const [kindFilter, setKindFilter] = useState<RunKindFilter>('all')
  const { data: strategies } = useQuery({ queryKey: ['strategies'], queryFn: strategiesApi.list })

  const openRun = (run: RunSummary) => {
    if (run.kind === 'mine') {
      if (run.start && run.end) {
        prefillMine(
          {
            symbols: run.symbols,
            start: run.start,
            end: run.end,
            roll_mode: run.config?.roll_mode,
            mode: run.config?.mode,
            method: run.config?.method,
            split_mode: run.config?.split_mode,
            train_ratio: run.config?.train_ratio,
            val_ratio: run.config?.val_ratio,
            val_start: run.config?.val_start,
            oos_start: run.config?.oos_start,
            feature_groups: run.config?.feature_groups,
            op_groups: run.config?.op_groups,
            windows: run.config?.windows,
            horizon: run.config?.horizon,
            rebalance_days: run.config?.rebalance_days,
            preprocess: run.config?.preprocess,
            cost_bps: run.config?.cost_bps,
            ts_threshold: run.config?.ts_threshold,
            objective: run.config?.objective,
            max_corr: run.config?.max_corr,
            exclude_library_redundant: run.config?.exclude_library_redundant,
            use_pool_orthogonal: run.config?.use_pool_orthogonal,
            max_depth: run.config?.max_depth,
            population_size: run.config?.population_size,
            generations: run.config?.generations,
            seed: run.config?.seed,
            top_k: run.config?.top_k,
            custom_seeds: run.config?.custom_seeds,
          },
          run.id,
        )
      } else {
        setMineRunId(run.id, { openMiningTab: true })
      }
      return
    }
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
          {(['all', 'backtest', 'factor', 'mine'] as const).map((k) => (
            <button
              key={k}
              type="button"
              className={`segmented-btn ${kindFilter === k ? 'active' : ''}`}
              aria-pressed={kindFilter === k}
              onClick={() => setKindFilter(k)}
            >
              {k === 'all'
                ? t('runs.kindAll')
                : k === 'backtest'
                  ? t('runs.kindBacktest')
                  : k === 'factor'
                    ? t('runs.kindFactor')
                    : t('runs.kindMine')}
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
          if (mineRunId === id) setMineRunId(null)
          if (mineOverlay?.source === 'run' && mineOverlay.runId === id) setMineOverlay(null)
        }}
        openRunId={kindFilter === 'factor' ? factorRunId : kindFilter === 'mine' ? mineRunId : runId}
        openFactorRunId={factorRunId}
        openMineRunId={mineRunId}
      />
    </div>
  )
}
