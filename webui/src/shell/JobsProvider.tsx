import { useMemo, useRef, type ReactNode } from 'react'
import { useJob } from '../hooks/useJob'
import { JobsContext, type JobLifecycleTracker } from './jobsStore'

interface LifecycleState {
  announced: Set<string>
  pendingBacktestRunId: string | null
  overlaidBacktestRunId: string | null
  pendingFactorRunId: string | null
  claimedFactorRunId: string | null
  pendingMineRunId: string | null
  claimedMineRunId: string | null
}

export function JobsProvider({ children }: { children: ReactNode }) {
  const backtest = useJob()
  const factor = useJob()
  const mine = useJob()
  const data = useJob()
  const alert = useJob()
  const dispatch = useJob()
  const lifecycleRef = useRef<LifecycleState>({
    announced: new Set<string>(),
    pendingBacktestRunId: null,
    overlaidBacktestRunId: null,
    pendingFactorRunId: null,
    claimedFactorRunId: null,
    pendingMineRunId: null,
    claimedMineRunId: null,
  })

  const lifecycle = useMemo<JobLifecycleTracker>(
    () => ({
      claimAnnouncement: (key: string) => {
        if (lifecycleRef.current.announced.has(key)) return false
        lifecycleRef.current.announced.add(key)
        return true
      },
      trackBacktestRun: (runId: string) => {
        lifecycleRef.current.pendingBacktestRunId = runId
        lifecycleRef.current.overlaidBacktestRunId = null
      },
      clearPendingBacktestRun: () => {
        lifecycleRef.current.pendingBacktestRunId = null
      },
      claimBacktestOverlay: (fallbackRunId: string | null) => {
        const resolved = lifecycleRef.current.pendingBacktestRunId ?? fallbackRunId
        if (!resolved || lifecycleRef.current.overlaidBacktestRunId === resolved) return null
        lifecycleRef.current.overlaidBacktestRunId = resolved
        return resolved
      },
      trackFactorRun: (runId: string) => {
        lifecycleRef.current.pendingFactorRunId = runId
        lifecycleRef.current.claimedFactorRunId = null
      },
      claimFactorRun: (fallbackRunId: string | null) => {
        const resolved = lifecycleRef.current.pendingFactorRunId ?? fallbackRunId
        if (!resolved || lifecycleRef.current.claimedFactorRunId === resolved) return null
        lifecycleRef.current.claimedFactorRunId = resolved
        return resolved
      },
      trackMineRun: (runId: string) => {
        lifecycleRef.current.pendingMineRunId = runId
        lifecycleRef.current.claimedMineRunId = null
      },
      claimMineRun: (fallbackRunId: string | null) => {
        const resolved = lifecycleRef.current.pendingMineRunId ?? fallbackRunId
        if (!resolved || lifecycleRef.current.claimedMineRunId === resolved) return null
        lifecycleRef.current.claimedMineRunId = resolved
        return resolved
      },
    }),
    [],
  )

  const value = useMemo(
    () => ({
      slots: { backtest, factor, mine, data, alert, dispatch },
      lifecycle,
    }),
    [backtest, factor, mine, data, alert, dispatch, lifecycle],
  )
  return <JobsContext.Provider value={value}>{children}</JobsContext.Provider>
}
