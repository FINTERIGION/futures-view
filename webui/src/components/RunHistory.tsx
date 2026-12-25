import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from '../api/client'
import { runsApi } from '../api/endpoints'
import type { RunSummary } from '../api/types'
import { ConfirmDialog } from './ConfirmDialog'
import { Icon } from './Icon'
import { Table } from './Table'
import type { Column } from './Table'
import { useToast } from './toastStore'

function formatMetric(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'number') return v.toFixed(4).replace(/\.?0+$/, '') || '0'
  return String(v)
}

/** The backtest run index, rendered under the page that produces it --
 * there is no separate Runs tab, so neither a kind filter nor a kind column
 * is needed here.
 *
 * The index is a rolling window (`RUN_RETENTION`) over runs started from
 * this panel, and every row carries an equity curve for the results panel to
 * draw. A run kind that had neither -- a durable file on disk, or nothing to
 * plot -- would not belong here.
 *
 * The row itself is the way in, and the only per-row button is Delete. The run
 * it opens is shown in the page's own results panel rather than a drawer: this
 * detail view is a full chart panel, and an overlay wide enough to hold it
 * stops reading as one. */
export function RunHistory({
  kind,
  onOpen,
  onDeleted,
  openRunId,
  openFactorRunId,
  openMineRunId,
}: {
  kind?: string
  onOpen?: (run: RunSummary) => void
  onDeleted?: (runId: string) => void
  openRunId?: string | null
  openFactorRunId?: string | null
  openMineRunId?: string | null
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const toast = useToast()
  const [pendingDelete, setPendingDelete] = useState<RunSummary | null>(null)

  const { data: runs, isLoading } = useQuery({
    queryKey: ['runs', kind ?? 'all'],
    queryFn: () => runsApi.list(kind),
    refetchInterval: (query) => (query.state.data?.some((r) => r.status === 'running') ? 3000 : false),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: string) => runsApi.remove(id),
    onSuccess: (_data, id) => {
      void queryClient.invalidateQueries({ queryKey: ['runs'] })
      // The results panel may be reading a run that no longer exists; leaving
      // it up would sit on a stale copy of charts nothing can reload.
      onDeleted?.(id)
    },
    onError: (err) => toast.push({ kind: 'error', title: t('runs.deleteFailed'), message: errorMessage(err) }),
  })

  // Finished runs (and early-stopped mining runs that preserved candidates) can be opened.
  const openable = (r: RunSummary) =>
    Boolean(onOpen) &&
    (r.status === 'done' ||
      (r.kind === 'mine' && r.status === 'cancelled' && Number(r.metrics?.candidates_count ?? 0) > 0))

  const columns: Column<RunSummary>[] = [
    {
      key: 'kind',
      header: t('runs.kind'),
      render: (r) => (
        <span
          className={`badge ${
            r.kind === 'factor' ? 'badge-accent' : r.kind === 'mine' ? 'badge-success' : 'badge-neutral'
          }`}
        >
          {r.kind === 'factor'
            ? t('runs.kindFactorShort')
            : r.kind === 'mine'
              ? t('runs.kindMineShort')
              : t('runs.kindBacktestShort')}
        </span>
      ),
    },
    { key: 'strategy', header: t('common.strategy'), render: (r) => r.strategy ?? '—' },
    {
      key: 'symbols',
      header: t('common.symbols'),
      wrap: true,
      render: (r) => (r.symbols.length > 0 ? r.symbols.join(', ') : '—'),
    },
    { key: 'start', header: t('common.start'), render: (r) => r.start ?? '—' },
    { key: 'end', header: t('common.end'), render: (r) => r.end ?? '—' },
    {
      key: 'status',
      header: t('common.status'),
      // A blown-up run finished cleanly as a job, so its row status is `done`.
      // Showing that in green here would put a run with no usable numbers next
      // to real ones under the same badge, which is the whole reason the flag
      // is carried this far.
      render: (r) =>
        r.status === 'done' && r.metrics?.blown_up ? (
          <span className="badge badge-danger">{t('backtest.blownUp')}</span>
        ) : (
          <span className={`badge ${r.status === 'done' ? 'badge-success' : r.status === 'error' ? 'badge-danger' : 'badge-neutral'}`}>
            {t(`jobs.${r.status}`)}
          </span>
        ),
    },
    {
      key: 'metric',
      header: t('runs.keyMetric'),
      numeric: true,
      render: (r) =>
        r.kind === 'factor'
          ? `IC ${formatMetric(r.metrics?.rank_ic_mean)} · SR ${formatMetric(r.metrics?.ls_sharpe)}`
          : r.kind === 'mine'
            ? `OOS ${r.metrics?.passed_count ?? 0}/${r.metrics?.candidates_count ?? 0} · SR ${formatMetric(r.metrics?.pool_oos_sharpe)}`
            : formatMetric(r.metrics?.sharpe_ratio),
    },
    { key: 'created', header: t('runs.created'), render: (r) => new Date(r.created_at * 1000).toLocaleString() },
    {
      key: 'actions',
      header: t('common.actions'),
      // The button sits inside the row's own click target, so it has to
      // swallow its own click -- without that, confirming a delete would open
      // the deleted run in the results panel on the way out.
      render: (r) => (
        <button
          className="btn btn-sm btn-danger-ghost btn-icon"
          aria-label={t('common.delete')}
          onClick={(e) => {
            e.stopPropagation()
            setPendingDelete(r)
          }}
          // A running row's job has yet to write its artifact, and the server
          // refuses the delete (409) until it has -- so it is not offered.
          disabled={deleteMutation.isPending || r.status === 'running'}
          title={r.status === 'running' ? t('runs.deleteRunningHint') : t('common.delete')}
        >
          <Icon name="trash" size={14} />
        </button>
      ),
    },
  ]

  if (isLoading)
    return (
      <div className="empty-state">
        <span className="spinner" />
        {t('common.loading')}
      </div>
    )

  // The row is the way into the results panel -- there is no View button,
  // so `row-selectable` is what stops a click that lands beside the Delete
  // button from selecting the cell text instead.
  return (
    <>
      <Table
        columns={columns}
        rows={runs ?? []}
        rowKey={(r) => r.id}
        emptyMessage={t('runs.noRuns')}
        onRowClick={(r) => {
          if (openable(r)) onOpen?.(r)
        }}
        rowClassName={(r) =>
          [
            openRunId === r.id || openFactorRunId === r.id || openMineRunId === r.id ? 'row-open' : '',
            openable(r) ? 'row-selectable' : 'row-static',
          ]
            .filter(Boolean)
            .join(' ')
        }
        maxHeight={360}
      />
      <ConfirmDialog
        open={pendingDelete !== null}
        title={t('runs.deleteRun')}
        body={t('runs.deleteRunConfirm', { strategy: pendingDelete?.strategy ?? pendingDelete?.id ?? '' })}
        onCancel={() => setPendingDelete(null)}
        onConfirm={() => {
          if (pendingDelete) deleteMutation.mutate(pendingDelete.id)
          setPendingDelete(null)
        }}
      />
    </>
  )
}
