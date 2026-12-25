import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from '../api/client'
import { miningApi } from '../api/endpoints'
import type { FactorMode } from '../api/types'
import { Icon } from '../components/Icon'
import { Modal } from '../components/Modal'
import { useToast } from '../components/toastStore'
import { useJobs } from '../shell/jobsStore'

export interface ExportDraft {
  expr: string
  direction: 1 | -1
  suggestedKey: string
  suggestedLabel: string
  mode: FactorMode
}

export function MiningExportModal({
  draft,
  onClose,
  onEvaluateFactor,
  onBacktestFactor,
}: {
  draft: ExportDraft | null
  onClose: () => void
  onEvaluateFactor: (key: string, mode: FactorMode) => void
  onBacktestFactor: (key: string, mode: FactorMode) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const toast = useToast()
  const jobs = useJobs()

  const [key, setKey] = useState(() => draft?.suggestedKey ?? '')
  const [label, setLabel] = useState(() => draft?.suggestedLabel ?? '')
  const [category, setCategory] = useState<'momentum' | 'carry' | 'volatility' | 'flow' | 'mean_reversion' | 'custom'>(() => {
    const ex = draft?.expr ?? ''
    if (ex.includes('carry') || ex.includes('basis_ret')) return 'carry'
    if (ex.includes('oi') || ex.includes('vol')) return 'flow'
    return 'momentum'
  })
  const [mode, setMode] = useState<'cs' | 'ts' | 'both'>(() => (draft?.expr.includes('cs_') ? 'cs' : 'both'))
  const [direction, setDirection] = useState<1 | -1>(() => draft?.direction ?? 1)
  const [paramWindows, setParamWindows] = useState(true)
  const [overwriteCustom, setOverwriteCustom] = useState(false)
  const [exportedKey, setExportedKey] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)

  const anyJobActive =
    jobs.backtest.isActive ||
    jobs.factor.isActive ||
    jobs.mine.isActive ||
    jobs.data.isActive ||
    jobs.alert.isActive ||
    jobs.dispatch.isActive

  const { data: preview, error: previewErr, isFetching: previewLoading } = useQuery({
    queryKey: ['mine-export-preview', key, draft?.expr, label, category, mode, direction, paramWindows],
    queryFn: () =>
      miningApi.exportPreview({
        key: key.trim(),
        expr: draft!.expr,
        label: label.trim(),
        category,
        mode,
        direction,
        parameterize_windows: paramWindows,
      }),
    enabled: Boolean(draft && key.trim().length >= 2),
    retry: false,
  })

  const exportMut = useMutation({
    mutationFn: () =>
      miningApi.exportFactor({
        key: key.trim(),
        expr: draft!.expr,
        label: label.trim(),
        category,
        mode,
        direction,
        parameterize_windows: paramWindows,
        overwrite_custom: overwriteCustom,
      }),
    onSuccess: (data) => {
      setSaveError(null)
      setExportedKey(data.key)
      void queryClient.invalidateQueries({ queryKey: ['factors'] })
      toast.push({ kind: 'success', title: t('mining.exportSuccess', { key: data.key }) })
    },
    onError: (err) => {
      setSaveError(errorMessage(err))
      toast.push({ kind: 'error', title: t('mining.exportFailed'), message: errorMessage(err) })
    },
  })

  const canSave =
    Boolean(draft) &&
    Boolean(preview) &&
    !previewErr &&
    !anyJobActive &&
    !exportMut.isPending &&
    (!preview?.exists || overwriteCustom)

  return (
    <Modal
      open={draft !== null}
      onClose={onClose}
      title={t('mining.exportModalTitle')}
      size="lg"
      footer={
        exportedKey ? (
          <div className="toolbar" style={{ width: '100%', justifyContent: 'flex-end' }}>
            <button type="button" className="btn" onClick={onClose}>
              {t('common.close')}
            </button>
            <button
              type="button"
              className="btn btn-soft"
              onClick={() => {
                onClose()
                onEvaluateFactor(exportedKey, draft?.mode ?? 'cs')
              }}
            >
              <Icon name="layers" size={14} />
              {t('mining.goEvaluateFactor')}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                onClose()
                onBacktestFactor(exportedKey, draft?.mode ?? 'cs')
              }}
            >
              <Icon name="arrow-up-right" size={14} />
              {t('mining.goBacktestFactor')}
            </button>
          </div>
        ) : (
          <div className="toolbar" style={{ width: '100%', justifyContent: 'flex-end' }}>
            <button type="button" className="btn" onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={!canSave}
              onClick={() => exportMut.mutate()}
            >
              {exportMut.isPending ? <span className="spinner" /> : <Icon name="download" size={14} />}
              {t('mining.exportSaveBtn')}
            </button>
          </div>
        )
      }
    >
      {draft && (
        <div className="mine-modal-stack">
          <div className="mine-expr-banner mono">{draft.expr}</div>

          <div className="form-grid">
            <div className="field">
              <label htmlFor="mine-export-key">{t('mining.exportKey')}</label>
              <input
                id="mine-export-key"
                type="text"
                className={`mono${previewErr ? ' invalid' : ''}`}
                value={key}
                onChange={(e) => {
                  setKey(e.target.value)
                  setExportedKey(null)
                }}
              />
              <span className="field-hint">{t('mining.exportKeyHint')}</span>
            </div>
            <div className="field">
              <label htmlFor="mine-export-label">{t('mining.exportLabel')}</label>
              <input
                id="mine-export-label"
                type="text"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="mine-export-cat">{t('mining.exportCategory')}</label>
              <select
                id="mine-export-cat"
                value={category}
                onChange={(e) => setCategory(e.target.value as typeof category)}
              >
                <option value="momentum">momentum</option>
                <option value="carry">carry</option>
                <option value="volatility">volatility</option>
                <option value="flow">flow</option>
                <option value="mean_reversion">mean_reversion</option>
                <option value="custom">custom</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor="mine-export-mode">{t('mining.exportMode')}</label>
              <select
                id="mine-export-mode"
                value={mode}
                onChange={(e) => setMode(e.target.value as typeof mode)}
              >
                <option value="both" disabled={draft.expr.includes('cs_')}>
                  both (CS + TS)
                </option>
                <option value="cs">cs</option>
                <option value="ts" disabled={draft.expr.includes('cs_')}>
                  ts
                </option>
              </select>
            </div>
            <div className="field field-wide">
              <label htmlFor="mine-export-dir">{t('mining.exportDirection')}</label>
              <select
                id="mine-export-dir"
                value={String(direction)}
                onChange={(e) => setDirection(Number(e.target.value) === -1 ? -1 : 1)}
              >
                <option value="1">{t('mining.exportDirPos')}</option>
                <option value="-1">{t('mining.exportDirNeg')}</option>
              </select>
            </div>
          </div>

          <label className="checkbox-row compact">
            <input
              type="checkbox"
              checked={paramWindows}
              onChange={(e) => setParamWindows(e.target.checked)}
            />
            <span>{t('mining.exportParamWindows')}</span>
          </label>

          {preview?.exists && (
            <div className="hint-banner warning">
              <span>{t('mining.exportExistsWarn', { key: preview.key })}</span>
              <label className="checkbox-row compact" style={{ marginLeft: 'auto' }}>
                <input
                  type="checkbox"
                  checked={overwriteCustom}
                  onChange={(e) => setOverwriteCustom(e.target.checked)}
                />
                <span>{t('mining.exportOverwrite', { key: preview.key })}</span>
              </label>
            </div>
          )}

          {anyJobActive && <div className="hint-banner warning">{t('mining.exportBlockedByJob')}</div>}
          {previewErr && <div className="hint-banner warning">{errorMessage(previewErr)}</div>}
          {saveError && <div className="hint-banner warning">{saveError}</div>}

          <div className="field" style={{ marginBottom: 0 }}>
            <div className="field-label-row">
              <label>{t('mining.exportCodePreview')}</label>
              {preview && <span className="badge badge-neutral mono">{preview.filename}</span>}
              {previewLoading && <span className="spinner" />}
            </div>
            <pre className="mine-code-preview">{preview?.code ?? ''}</pre>
          </div>
        </div>
      )}
    </Modal>
  )
}
