import { useMutation } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from '../api/client'
import { miningApi } from '../api/endpoints'
import type {
  ExprEvalResponse,
  FactorMode,
  FactorPreprocess,
  MineSplitMode,
  MiningMeta,
  RollMode,
} from '../api/types'
import { threePhaseEquityOption } from '../charts/miningBuilders'
import { EChart } from '../components/EChart'
import { Icon } from '../components/Icon'
import { Modal } from '../components/Modal'
import { useIsDarkMode } from '../theme/useIsDarkMode'

function fmtNum(v: unknown, digits = 3, suffix = ''): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return `${v.toFixed(digits)}${suffix}`
}

export function ExprSandboxModal({
  open,
  initialExpr,
  meta,
  symbols,
  chartSymbol,
  start,
  end,
  rollMode,
  mode,
  preprocess,
  horizon,
  rebalanceDays,
  costBps,
  tsThreshold,
  splitMode,
  trainRatio,
  valRatio,
  valStart,
  oosStart,
  onClose,
  onPreviewOnChart,
  onAddToSeeds,
  onExport,
}: {
  open: boolean
  initialExpr: string
  meta?: MiningMeta
  symbols: string[]
  chartSymbol: string
  start: string
  end: string
  rollMode: RollMode
  mode: FactorMode
  preprocess: FactorPreprocess
  horizon: number
  rebalanceDays: number
  costBps: number
  tsThreshold: number
  splitMode: MineSplitMode
  trainRatio: number
  valRatio: number
  valStart?: string | null
  oosStart?: string | null
  onClose: () => void
  onPreviewOnChart: (expr: string, direction: 1 | -1, splits?: { valStart?: string; oosStart?: string }) => void
  onAddToSeeds: (expr: string) => void
  onExport: (expr: string, direction: 1 | -1) => void
}) {
  const { t, i18n } = useTranslation()
  const isZh = i18n.resolvedLanguage === 'zh'
  const dark = useIsDarkMode()
  const [expr, setExpr] = useState(
    () => initialExpr || (mode === 'cs' ? 'cs_rank(ts_zscore(carry, 60))' : 'ts_zscore(carry, 60)'),
  )
  const [result, setResult] = useState<ExprEvalResponse | null>(null)
  const [errMsg, setErrMsg] = useState<string | null>(null)

  const evalMut = useMutation({
    mutationFn: () =>
      miningApi.evalExpr({
        expr: expr.trim(),
        symbols,
        start,
        end,
        roll_mode: rollMode,
        mode,
        split_mode: splitMode,
        train_ratio: trainRatio,
        val_ratio: valRatio,
        val_start: valStart,
        oos_start: oosStart,
        horizon,
        rebalance_days: rebalanceDays,
        preprocess,
        cost_bps: costBps,
        ts_threshold: mode === 'ts' ? tsThreshold : 0,
        preview_symbol: chartSymbol,
      }),
    onSuccess: (data) => {
      setResult(data)
      setErrMsg(null)
    },
    onError: (err) => {
      setResult(null)
      setErrMsg(errorMessage(err))
    },
  })

  const equityOption = useMemo(() => {
    if (!result) return null
    return threePhaseEquityOption(
      dark,
      result.dates,
      result.candidate.equity,
      result.splits,
      result.candidate.expr,
      { compact: true },
    )
  }, [dark, result])

  const allFeatures = useMemo(
    () => (meta?.feature_groups ?? []).flatMap((g) => g.features),
    [meta],
  )
  const allOps = useMemo(
    () =>
      (meta?.op_groups ?? [])
        .filter((g) => !(g.cs_only && mode === 'ts'))
        .flatMap((g) => g.ops)
        .filter((op) => !op.infix),
    [meta, mode],
  )

  const insertToken = (tok: string) => {
    setExpr((prev) => (prev.trim() ? `${prev}${tok}` : tok))
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('mining.sandboxTitle')}
      size="lg"
      footer={
        <div className="toolbar" style={{ width: '100%', justifyContent: 'space-between' }}>
          <div className="toolbar">
            {result && (
              <>
                <button
                  type="button"
                  className="btn btn-soft"
                  onClick={() => {
                    onPreviewOnChart(result.candidate.expr, result.candidate.direction, {
                      valStart: result.splits.val_start,
                      oosStart: result.splits.oos_start,
                    })
                    onClose()
                  }}
                >
                  <Icon name="eye" size={14} />
                  {t('mining.previewOnChart')}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => onAddToSeeds(result.candidate.expr)}
                >
                  <Icon name="plus" size={14} />
                  {t('mining.addToSeeds')}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    onClose()
                    onExport(result.candidate.expr, result.candidate.direction)
                  }}
                >
                  <Icon name="download" size={14} />
                  {t('mining.exportFactor')}
                </button>
              </>
            )}
          </div>
          <div className="toolbar">
            <button type="button" className="btn" onClick={onClose}>
              {t('common.close')}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={!expr.trim() || symbols.length === 0 || (mode === 'cs' && symbols.length < 2) || evalMut.isPending}
              onClick={() => evalMut.mutate()}
            >
              {evalMut.isPending ? <span className="spinner" /> : <Icon name="code" size={14} />}
              {t('mining.sandboxEvalBtn')}
            </button>
          </div>
        </div>
      }
    >
      <div className="mine-modal-stack">
        <div className="field" style={{ marginBottom: 0 }}>
          <label htmlFor="mine-sandbox-expr">{t('mining.sandboxExprLabel')}</label>
          <textarea
            id="mine-sandbox-expr"
            rows={2}
            className={`mono${errMsg ? ' invalid' : ''}`}
            value={expr}
            placeholder={t('mining.sandboxExprPlaceholder')}
            onChange={(e) => setExpr(e.target.value)}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && expr.trim()) {
                e.preventDefault()
                evalMut.mutate()
              }
            }}
          />
        </div>

        <div className="mine-sandbox-palette">
          <div className="field-hint" style={{ marginBottom: 4 }}>
            {t('mining.sandboxInsertHint')}
          </div>
          <div className="mine-chip-group" style={{ marginBottom: 6 }}>
            {allFeatures.map((f) => (
              <button
                key={f.name}
                type="button"
                className="mine-insert-chip mono"
                title={isZh ? f.desc_zh : f.desc_en}
                onClick={() => insertToken(f.name)}
              >
                {f.name}
              </button>
            ))}
          </div>
          <div className="mine-chip-group">
            {allOps.map((op) => (
              <button
                key={op.name}
                type="button"
                className="mine-insert-chip is-op mono"
                title={`${op.signature} — ${isZh ? op.label_zh : op.label_en}`}
                onClick={() => insertToken(`${op.name}(`)}
              >
                {op.signature}
              </button>
            ))}
          </div>
        </div>

        {errMsg && <div className="hint-banner warning">{errMsg}</div>}

        {result ? (
          <div className="mine-sandbox-result">
            <div className="mine-explain-line">
              <strong>{t('mining.explanation')}:</strong>{' '}
              {isZh ? result.candidate.explanation_zh : result.candidate.explanation_en}
            </div>
            <div className="mine-phase-grid">
              {(
                [
                  ['train', t('mining.trainSegment'), result.candidate.train],
                  ['val', t('mining.valSegment'), result.candidate.val],
                  ['oos', t('mining.oosSegment'), result.candidate.oos],
                ] as const
              ).map(([k, title, m]) => (
                <div key={k} className={`mine-phase-card is-${k}`}>
                  <div className="mine-phase-head">{title}</div>
                  <div className="mine-phase-row">
                    <span>IC / ICIR</span>
                    <strong className="num">
                      {fmtNum(m.rank_ic_mean, 4)} / {fmtNum(m.rank_icir, 3)}
                    </strong>
                  </div>
                  <div className="mine-phase-row">
                    <span>{t('factors.netSharpe')}</span>
                    <strong className="num">{fmtNum(m.net_sharpe, 2)}</strong>
                  </div>
                  <div className="mine-phase-row">
                    <span>{t('factors.annTurnover')}</span>
                    <strong className="num">{fmtNum(m.ann_turnover, 1, 'x')}</strong>
                  </div>
                </div>
              ))}
            </div>
            {equityOption && <EChart option={equityOption} height={190} />}
          </div>
        ) : (
          !errMsg && <p className="field-hint">{t('mining.sandboxResultEmpty')}</p>
        )}
      </div>
    </Modal>
  )
}
