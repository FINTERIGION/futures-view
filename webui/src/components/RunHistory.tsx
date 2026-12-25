import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from '../api/client'
import { runsApi } from '../api/endpoints'
import type { RunKind, RunSummary } from '../api/types'
import { ConfirmDialog } from './ConfirmDialog'
import { Icon } from './Icon'
import { formatMetricValue, metricTone } from './metricFormat'
import { Table } from './Table'
import type { Column } from './Table'
import { useToast } from './toastStore'

function formatFixed(v: unknown, digits: number, naLabel: string): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return naLabel
  return v.toFixed(digits)
}

function signToneClass(v: unknown): string | undefined {
  if (typeof v !== 'number' || !Number.isFinite(v) || v === 0) return undefined
  return v > 0 ? 'num-pos' : 'num-neg'
}

function backtestToneClass(key: string, v: unknown): string | undefined {
  const tone = metricTone(key, v)
  if (tone === 'positive') return 'num-pos'
  if (tone === 'negative') return 'num-neg'
  return undefined
}

/** Per-kind run history table with explicitly named metric columns and an
 * opt-in selection mode for deleting one or more runs.
 *
 * Each kind (`backtest`, `factor`, `mine`) is persisted and queried
 * separately, so neither a kind filter ("All") nor a kind column is shown:
 * every column header names the exact metric for the active tab. Checkboxes
 * and delete actions stay hidden until the user clicks "Select". */
export function RunHistory({
  kind,
  toolbarLeft,
  onOpen,
  onDeleted,
  openRunId,
}: {
  kind: RunKind
  toolbarLeft?: ReactNode
  onOpen?: (run: RunSummary) => void
  onDeleted?: (runIds: string[]) => void
  openRunId?: string | null
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const toast = useToast()
  const [prevKind, setPrevKind] = useState<RunKind>(kind)
  const [selecting, setSelecting] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set())
  const [pendingBatchDelete, setPendingBatchDelete] = useState<string[] | null>(null)

  if (prevKind !== kind) {
    setPrevKind(kind)
    if (selecting) setSelecting(false)
    if (selectedIds.size > 0) setSelectedIds(new Set())
  }

  const { data: runs, isLoading } = useQuery({
    queryKey: ['runs', kind],
    queryFn: () => runsApi.list(kind),
    refetchInterval: (query) => (query.state.data?.some((r) => r.status === 'running') ? 3000 : false),
  })

  const deletableIds = useMemo(
    () => (runs ?? []).filter((r) => r.status !== 'running').map((r) => r.id),
    [runs],
  )
  const selectedList = useMemo(
    () => deletableIds.filter((id) => selectedIds.has(id)),
    [deletableIds, selectedIds],
  )
  const allSelected = deletableIds.length > 0 && selectedList.length === deletableIds.length
  const someSelected = selectedList.length > 0 && !allSelected

  const toggleOne = (id: string) => {
    const next = new Set(selectedList)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    setSelectedIds(next)
  }

  const toggleAll = () => {
    if (allSelected) {
      setSelectedIds(new Set())
    } else {
      setSelectedIds(new Set(deletableIds))
    }
  }

  const exitSelectMode = () => {
    setSelecting(false)
    setSelectedIds(new Set())
  }

  const batchDeleteMutation = useMutation({
    mutationFn: (ids: string[]) => runsApi.removeBatch(ids),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ['runs'] })
      setSelectedIds(new Set())
      setSelecting(false)
      if (res.deleted.length > 0) {
        onDeleted?.(res.deleted)
      }
      if (res.skipped_running.length > 0) {
        toast.push({
          kind: 'info',
          title: t('runs.batchDeletePartial', {
            deleted: res.deleted.length,
            skipped: res.skipped_running.length,
          }),
        })
      } else if (res.deleted.length > 0) {
        toast.push({
          kind: 'success',
          title: t('runs.batchDeleteSuccess', { count: res.deleted.length }),
        })
      }
    },
    onError: (err) => toast.push({ kind: 'error', title: t('runs.batchDeleteFailed'), message: errorMessage(err) }),
  })

  const isDeleting = batchDeleteMutation.isPending
  const infLabel = t('common.infinity')
  const naLabel = '—'

  // Finished runs (and early-stopped mining runs that preserved candidates) can be opened.
  const openable = (r: RunSummary) =>
    Boolean(onOpen) &&
    (r.status === 'done' ||
      (r.kind === 'mine' && r.status === 'cancelled' && Number(r.metrics?.candidates_count ?? 0) > 0))

  const nameHeader =
    kind === 'factor'
      ? t('runs.colFactor')
      : kind === 'mine'
        ? t('runs.colMineMethod')
        : t('common.strategy')

  const metricColumns: Column<RunSummary>[] =
    kind === 'factor'
      ? [
          {
            key: 'rank_ic_mean',
            header: t('factors.rankIcMean'),
            numeric: true,
            render: (r) => (
              <span className={signToneClass(r.metrics?.rank_ic_mean)}>
                {formatFixed(r.metrics?.rank_ic_mean, 4, naLabel)}
              </span>
            ),
          },
          {
            key: 'rank_icir',
            header: t('factors.rankIcir'),
            numeric: true,
            render: (r) => (
              <span className={signToneClass(r.metrics?.rank_icir)}>
                {formatFixed(r.metrics?.rank_icir, 3, naLabel)}
              </span>
            ),
          },
          {
            key: 'ls_sharpe',
            header: t('factors.netSharpe'),
            numeric: true,
            render: (r) => (
              <span className={signToneClass(r.metrics?.ls_sharpe)}>
                {formatFixed(r.metrics?.ls_sharpe, 3, naLabel)}
              </span>
            ),
          },
        ]
      : kind === 'mine'
        ? [
            {
              key: 'passed_count',
              header: t('mining.kpiOosSurvived'),
              numeric: true,
              render: (r) => {
                const total = r.metrics?.candidates_count
                if (total === null || total === undefined) return naLabel
                const passed = Number(r.metrics?.passed_count ?? 0)
                return (
                  <span className={passed > 0 ? 'num-pos' : undefined}>
                    {`${passed} / ${String(total)}`}
                  </span>
                )
              },
            },
            {
              key: 'best_oos_icir',
              header: t('mining.kpiBestOosIcir'),
              numeric: true,
              render: (r) => (
                <span className={signToneClass(r.metrics?.best_oos_icir)}>
                  {formatFixed(r.metrics?.best_oos_icir, 3, naLabel)}
                </span>
              ),
            },
            {
              key: 'pool_oos_sharpe',
              header: t('mining.kpiPoolOosSharpe'),
              numeric: true,
              render: (r) => (
                <span className={signToneClass(r.metrics?.pool_oos_sharpe)}>
                  {formatFixed(r.metrics?.pool_oos_sharpe, 2, naLabel)}
                </span>
              ),
            },
          ]
        : [
            {
              key: 'total_return',
              header: t('backtest.metrics.total_return'),
              numeric: true,
              render: (r) => (
                <span className={backtestToneClass('total_return', r.metrics?.total_return)}>
                  {formatMetricValue(
                    'total_return',
                    r.metrics?.total_return,
                    Boolean(r.metrics?.total_return_is_inf),
                    infLabel,
                    naLabel,
                  )}
                </span>
              ),
            },
            {
              key: 'max_drawdown',
              header: t('backtest.metrics.max_drawdown'),
              numeric: true,
              render: (r) => (
                <span className={backtestToneClass('max_drawdown', r.metrics?.max_drawdown)}>
                  {formatMetricValue(
                    'max_drawdown',
                    r.metrics?.max_drawdown,
                    Boolean(r.metrics?.max_drawdown_is_inf),
                    infLabel,
                    naLabel,
                  )}
                </span>
              ),
            },
            {
              key: 'sharpe_ratio',
              header: t('backtest.metrics.sharpe_ratio'),
              numeric: true,
              render: (r) => (
                <span className={backtestToneClass('sharpe_ratio', r.metrics?.sharpe_ratio)}>
                  {formatMetricValue(
                    'sharpe_ratio',
                    r.metrics?.sharpe_ratio,
                    Boolean(r.metrics?.sharpe_ratio_is_inf),
                    infLabel,
                    naLabel,
                  )}
                </span>
              ),
            },
          ]

  const selectColumn: Column<RunSummary> = {
    key: 'select',
    width: '34px',
    header: (
      <label className="run-select-cell" onClick={(e) => e.stopPropagation()}>
        <input
          type="checkbox"
          checked={allSelected}
          ref={(el) => {
            if (el) el.indeterminate = someSelected
          }}
          onChange={toggleAll}
          disabled={deletableIds.length === 0 || isDeleting}
          aria-label={t('runs.selectAll')}
          title={t('runs.selectAll')}
        />
      </label>
    ),
    render: (r) => {
      const running = r.status === 'running'
      const checked = selectedIds.has(r.id) && !running
      return (
        <label className="run-select-cell" onClick={(e) => e.stopPropagation()}>
          <input
            type="checkbox"
            checked={checked}
            onChange={() => toggleOne(r.id)}
            disabled={running || isDeleting}
            aria-label={t('runs.selectRow', { name: r.strategy ?? r.id })}
            title={running ? t('runs.deleteRunningHint') : t('runs.selectRun')}
          />
        </label>
      )
    },
  }

  const columns: Column<RunSummary>[] = [
    ...(selecting ? [selectColumn] : []),
    { key: 'strategy', header: nameHeader, render: (r) => r.strategy ?? naLabel },
    {
      key: 'symbols',
      header: t('common.symbols'),
      wrap: true,
      render: (r) => (r.symbols.length > 0 ? r.symbols.join(', ') : naLabel),
    },
    { key: 'start', header: t('common.start'), render: (r) => r.start ?? naLabel },
    { key: 'end', header: t('common.end'), render: (r) => r.end ?? naLabel },
    {
      key: 'status',
      header: t('common.status'),
      render: (r) =>
        r.status === 'done' && r.metrics?.blown_up ? (
          <span className="badge badge-danger">{t('backtest.blownUp')}</span>
        ) : (
          <span className={`badge ${r.status === 'done' ? 'badge-success' : r.status === 'error' ? 'badge-danger' : 'badge-neutral'}`}>
            {t(`jobs.${r.status}`)}
          </span>
        ),
    },
    ...metricColumns,
    { key: 'created', header: t('runs.created'), render: (r) => new Date(r.created_at * 1000).toLocaleString() },
  ]

  const hasRuns = (runs?.length ?? 0) > 0

  const toolbar = (toolbarLeft || hasRuns || selecting) && (
    <div className="history-toolbar">
      <div className="history-toolbar-left">{toolbarLeft}</div>
      {selecting ? (
        <div className="history-batch-bar">
          <span className="history-batch-count">
            {t('runs.selectedCount', { count: selectedList.length })}
          </span>
          <button
            type="button"
            className="btn btn-sm btn-danger"
            onClick={() => setPendingBatchDelete(selectedList)}
            disabled={selectedList.length === 0 || isDeleting}
          >
            <Icon name="trash" size={13} />
            {selectedList.length > 0
              ? t('runs.deleteSelected', { count: selectedList.length })
              : t('common.delete')}
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={exitSelectMode}
            disabled={isDeleting}
          >
            {t('common.cancel')}
          </button>
        </div>
      ) : (
        hasRuns && (
          <div className="history-batch-bar">
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setSelecting(true)}
              disabled={deletableIds.length === 0}
              title={deletableIds.length === 0 ? t('runs.deleteRunningHint') : t('runs.enterSelectMode')}
            >
              {t('runs.selectMode')}
            </button>
          </div>
        )
      )}
    </div>
  )

  if (isLoading)
    return (
      <>
        {toolbar}
        <div className="empty-state">
          <span className="spinner" />
          {t('common.loading')}
        </div>
      </>
    )

  return (
    <>
      {toolbar}
      <Table
        columns={columns}
        rows={runs ?? []}
        rowKey={(r) => r.id}
        emptyMessage={t('runs.noRuns')}
        onRowClick={(r) => {
          if (selecting) {
            if (r.status !== 'running' && !isDeleting) toggleOne(r.id)
            return
          }
          if (openable(r)) onOpen?.(r)
        }}
        rowClassName={(r) => {
          const rowInteractive = selecting ? r.status !== 'running' : openable(r)
          return [
            openRunId === r.id ? 'row-open' : '',
            selecting && selectedIds.has(r.id) && r.status !== 'running' ? 'row-selected' : '',
            rowInteractive ? 'row-selectable' : 'row-static',
          ]
            .filter(Boolean)
            .join(' ')
        }}
        maxHeight={360}
      />
      <ConfirmDialog
        open={pendingBatchDelete !== null}
        title={t('runs.batchDeleteTitle')}
        body={t('runs.batchDeleteConfirm', { count: pendingBatchDelete?.length ?? 0 })}
        confirmLabel={t('runs.deleteSelected', { count: pendingBatchDelete?.length ?? 0 })}
        onCancel={() => setPendingBatchDelete(null)}
        onConfirm={() => {
          if (pendingBatchDelete && pendingBatchDelete.length > 0) {
            batchDeleteMutation.mutate(pendingBatchDelete)
          }
          setPendingBatchDelete(null)
        }}
      />
    </>
  )
}
