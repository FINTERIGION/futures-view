import { useQuery, useQueryClient } from '@tanstack/react-query'
import { lazy, Suspense, useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { productsApi } from '../api/endpoints'
import { SuperChart } from '../chart/SuperChart'
import { Icon } from '../components/Icon'
import { useToast } from '../components/toastStore'
import { BottomDrawer } from './BottomDrawer'
import { useJobLifecycle, useJobs } from './jobsStore'
import { SymbolSidebar } from './SymbolSidebar'
import { useHotkeys } from './useHotkeys'
import { useWorkspace } from './workspaceStore'
import { WorkspaceTopBar } from './WorkspaceTopBar'

const AccessDrawer = lazy(() => import('../auth/AccessDrawer').then((m) => ({ default: m.AccessDrawer })))
const AlertNotifyModal = lazy(() =>
  import('../panels/AlertNotifyModal').then((m) => ({ default: m.AlertNotifyModal })),
)
const ProductDrawer = lazy(() => import('../products/ProductDrawer').then((m) => ({ default: m.ProductDrawer })))
const ShortcutsSheet = lazy(() => import('./ShortcutsSheet').then((m) => ({ default: m.ShortcutsSheet })))

function CollapsedSidebarRail({ onExpand, universeCount }: { onExpand: () => void; universeCount: number }) {
  const { t } = useTranslation()
  return (
    <div className="sidebar-rail">
      <button
        className="btn btn-sm btn-ghost btn-icon"
        onClick={onExpand}
        title={t('workspace.expandSidebar')}
        aria-label={t('workspace.expandSidebar')}
      >
        <Icon name="panel" />
      </button>
      {universeCount > 0 && <span className="sidebar-rail-count">{universeCount}</span>}
    </div>
  )
}

export function ChartWorkspace() {
  const { t, i18n } = useTranslation()
  const queryClient = useQueryClient()
  const toast = useToast()
  const jobs = useJobs()
  const lifecycle = useJobLifecycle()
  const {
    sidebarOpen,
    setSidebarOpen,
    drawerCollapsed,
    setDrawerCollapsed,
    drawerMaximized,
    drawerHeight,
    chartSymbol,
    chartSeries,
    setChartSeries,
    universe,
    setRunId,
    setFactorRunId,
    setMineRunId,
    editingProduct,
    setEditingProduct,
  } = useWorkspace()
  const { data: products } = useQuery({ queryKey: ['products'], queryFn: productsApi.list })
  const [shortcutsOpen, setShortcutsOpen] = useState(false)
  const [accessOpen, setAccessOpen] = useState(false)
  const [notifyOpen, setNotifyOpen] = useState(false)
  const [notifyEverOpened, setNotifyEverOpened] = useState(false)
  const mountNotify = notifyOpen || notifyEverOpened || Boolean(jobs.dispatch.state)
  const isZh = i18n.resolvedLanguage === 'zh'
  const chartedProduct = products?.find((p) => p.code === chartSymbol)
  const productName = chartedProduct ? (isZh ? chartedProduct.name_zh : chartedProduct.name) : undefined

  // When switching to a different product, gracefully fall back to weighted if
  // the previously chosen month continuous series is not in the new product's
  // main delivery months (e.g. SA m09 -> AU [6, 12]).
  const prevSymbolRef = useRef(chartSymbol)
  useEffect(() => {
    if (prevSymbolRef.current === chartSymbol) return
    prevSymbolRef.current = chartSymbol
    if (!chartedProduct || !chartSeries.startsWith('m')) return
    const monthNum = Number(chartSeries.slice(1))
    const mainMonths = chartedProduct.roll?.main_months ?? []
    if (mainMonths.length > 0 && !mainMonths.includes(monthNum)) {
      setChartSeries('weighted')
    }
  }, [chartSymbol, chartSeries, chartedProduct, setChartSeries])

  const focusProductSearch = useCallback(() => {
    setSidebarOpen(true)
    requestAnimationFrame(() => {
      const input = document.querySelector<HTMLInputElement>('input[data-product-search]')
      input?.focus()
      input?.select()
    })
  }, [setSidebarOpen])

  useHotkeys({
    'mod+b': () => setSidebarOpen(!sidebarOpen),
    'mod+j': () => setDrawerCollapsed(!drawerCollapsed),
    '/': focusProductSearch,
    'mod+k': focusProductSearch,
    '?': () => setShortcutsOpen(true),
  })

  const backtestState = jobs.backtest.state
  useEffect(() => {
    if (!backtestState || !['done', 'error'].includes(backtestState.status)) return
    if (lifecycle.claimAnnouncement(`backtest:${backtestState.id}`)) {
      if (backtestState.status === 'done') void queryClient.invalidateQueries({ queryKey: ['runs'] })
      if (backtestState.status === 'error') {
        toast.push({ kind: 'error', title: t('backtest.runFailed'), message: backtestState.error ?? undefined })
      } else {
        toast.push({ kind: 'success', title: t('backtest.runFinished') })
      }
    }
    if (backtestState.status === 'done') {
      const fallbackRunId = (backtestState.result as { run_id?: string } | undefined)?.run_id ?? null
      const overlayRunId = lifecycle.claimBacktestOverlay(fallbackRunId)
      if (overlayRunId) setRunId(overlayRunId)
    }
  }, [backtestState, lifecycle, queryClient, setRunId, toast, t])

  const factorState = jobs.factor.state
  useEffect(() => {
    if (!factorState || !['done', 'error'].includes(factorState.status)) return
    if (lifecycle.claimAnnouncement(`factor:${factorState.id}`)) {
      if (factorState.status === 'done') void queryClient.invalidateQueries({ queryKey: ['runs'] })
      if (factorState.status === 'error') {
        toast.push({ kind: 'error', title: t('factors.runFailed'), message: factorState.error ?? undefined })
      } else {
        toast.push({ kind: 'success', title: t('factors.runFinished') })
      }
    }
    if (factorState.status === 'done') {
      const fallbackRunId = (factorState.result as { run_id?: string } | undefined)?.run_id ?? null
      const claimed = lifecycle.claimFactorRun(fallbackRunId)
      if (claimed) setFactorRunId(claimed)
    }
  }, [factorState, lifecycle, queryClient, setFactorRunId, toast, t])

  const mineState = jobs.mine.state
  useEffect(() => {
    if (!mineState || !['done', 'error', 'cancelled'].includes(mineState.status)) return
    const res = mineState.result as { run_id?: string; early_stopped?: boolean; candidates_count?: number } | undefined
    const hasPartial = mineState.status === 'cancelled' && Number(res?.candidates_count ?? 0) > 0
    if (lifecycle.claimAnnouncement(`mine:${mineState.id}:${mineState.status}`)) {
      if (mineState.status === 'done' || hasPartial) {
        void queryClient.invalidateQueries({ queryKey: ['runs'] })
      }
      if (mineState.status === 'error') {
        toast.push({ kind: 'error', title: t('mining.runFailed'), message: mineState.error ?? undefined })
      } else if (hasPartial) {
        toast.push({ kind: 'info', title: t('mining.runEarlyStopped') })
      } else if (mineState.status === 'done') {
        toast.push({ kind: 'success', title: t('mining.runFinished') })
      }
    }
    if (mineState.status === 'done' || hasPartial) {
      const fallbackRunId = res?.run_id ?? null
      const claimed = lifecycle.claimMineRun(fallbackRunId)
      if (claimed) setMineRunId(claimed)
    }
  }, [mineState, lifecycle, queryClient, setMineRunId, toast, t])

  const dataState = jobs.data.state
  useEffect(() => {
    if (!dataState || !['done', 'error', 'cancelled'].includes(dataState.status)) return
    if (!lifecycle.claimAnnouncement(`data:${dataState.id}:${dataState.status}`)) return
    void queryClient.invalidateQueries({ queryKey: ['products'] })
    void queryClient.invalidateQueries({ queryKey: ['product-bars'] })
    void queryClient.invalidateQueries({ queryKey: ['product-roll'] })
    void queryClient.invalidateQueries({ queryKey: ['indicator'] })
    if (dataState.status === 'done') {
      toast.push({ kind: 'success', title: t('data.updateDone') })
    }
  }, [dataState, lifecycle, queryClient, toast, t])

  useEffect(() => {
    if (!sidebarOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.key === 'Escape' &&
        !document.querySelector('[role="dialog"][aria-modal="true"]') &&
        window.matchMedia?.('(max-width: 900px)').matches
      ) {
        setSidebarOpen(false)
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [sidebarOpen, setSidebarOpen])

  const style = {
    '--sidebar-w': sidebarOpen ? '292px' : '42px',
    '--drawer-h': drawerCollapsed ? '38px' : drawerMaximized ? '74vh' : `${drawerHeight}px`,
  } as CSSProperties

  return (
    <div className="workspace-root">
      <WorkspaceTopBar
        productName={productName}
        onFocusSearch={focusProductSearch}
        onShowNotify={() => {
          setNotifyEverOpened(true)
          setNotifyOpen(true)
        }}
        onShowShortcuts={() => setShortcutsOpen(true)}
        onShowAccess={() => setAccessOpen(true)}
      />
      <div className="workspace" style={style}>
        <SuperChart />
        {sidebarOpen ? (
          <>
            <button
              type="button"
              className="sidebar-backdrop"
              aria-label={t('workspace.collapseSidebar')}
              onClick={() => setSidebarOpen(false)}
            />
            <SymbolSidebar />
          </>
        ) : (
          <CollapsedSidebarRail onExpand={() => setSidebarOpen(true)} universeCount={universe.length} />
        )}
        <BottomDrawer />
      </div>
      <Suspense fallback={null}>
        {editingProduct !== null && (
          <ProductDrawer code={editingProduct === 'new' ? null : editingProduct} onClose={() => setEditingProduct(null)} />
        )}
        {shortcutsOpen && <ShortcutsSheet open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />}
        {accessOpen && <AccessDrawer open={accessOpen} onClose={() => setAccessOpen(false)} />}
        {mountNotify && <AlertNotifyModal open={notifyOpen} onClose={() => setNotifyOpen(false)} />}
      </Suspense>
    </div>
  )
}
