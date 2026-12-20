import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type {
  FactorCombineMethod,
  FactorInfo,
  FactorMode,
  FactorPreprocess,
  FactorWeighting,
  RollMode,
} from '../api/types'
import { editableParams, type ParamFieldErrors } from '../chart/indicatorParams'
import { Icon } from '../components/Icon'
import { StrategyParamFields } from './StrategyParamFields'

const RANGE_PRESETS = [1, 3, 5, 10]

function localIsoDate(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function isoYearRange(years: number): { start: string; end: string } {
  const end = new Date()
  const start = new Date(end)
  start.setFullYear(start.getFullYear() - years)
  return { start: localIsoDate(start), end: localIsoDate(end) }
}

export interface FactorDraftRow {
  id: string
  key: string
  weight: string
  paramDraft: Record<string, string>
}

export function FactorForm({
  catalog,
  rows,
  rowErrors,
  onAddRow,
  onRemoveRow,
  onChangeKey,
  onChangeWeight,
  onChangeParamDraft,
  onResetRowParams,
  onReloadFactors,
  reloadingFactors,
  canReloadFactors,
  mode,
  onModeChange,
  combineMethod,
  onCombineMethodChange,
  preprocess,
  onPreprocessChange,
  universe,
  recommended,
  onApplyRecommended,
  onToggleUniverse,
  onManageUniverse,
  start,
  onStartChange,
  end,
  onEndChange,
  rollMode,
  onRollModeChange,
  horizonsText,
  onHorizonsTextChange,
  rebalanceDays,
  onRebalanceDaysChange,
  nQuantiles,
  onNQuantilesChange,
  weighting,
  onWeightingChange,
  volWindow,
  onVolWindowChange,
  costBps,
  onCostBpsChange,
  buffer,
  onBufferChange,
  tsThreshold,
  onTsThresholdChange,
  checkLibraryCorr,
  onCheckLibraryCorrChange,
  windowValid,
  rebalanceValid,
  quantilesValid,
  costValid,
  volValid,
  bufferValid,
  tsThresholdValid,
  horizonsValid,
}: {
  catalog: FactorInfo[]
  rows: FactorDraftRow[]
  rowErrors: Record<string, { weight?: boolean; modeMismatch?: boolean; params: ParamFieldErrors }>
  onAddRow: () => void
  onRemoveRow: (id: string) => void
  onChangeKey: (id: string, key: string) => void
  onChangeWeight: (id: string, raw: string) => void
  onChangeParamDraft: (id: string, name: string, raw: string) => void
  onResetRowParams: (id: string) => void
  onReloadFactors: () => void
  reloadingFactors: boolean
  canReloadFactors: boolean
  mode: FactorMode
  onModeChange: (m: FactorMode) => void
  combineMethod: FactorCombineMethod
  onCombineMethodChange: (c: FactorCombineMethod) => void
  preprocess: FactorPreprocess
  onPreprocessChange: (p: FactorPreprocess) => void
  universe: string[]
  recommended: string[]
  onApplyRecommended: (symbols: string[]) => void
  onToggleUniverse: (sym: string) => void
  onManageUniverse: () => void
  start: string
  onStartChange: (v: string) => void
  end: string
  onEndChange: (v: string) => void
  rollMode: RollMode
  onRollModeChange: (v: RollMode) => void
  horizonsText: string
  onHorizonsTextChange: (v: string) => void
  rebalanceDays: number
  onRebalanceDaysChange: (v: number) => void
  nQuantiles: number
  onNQuantilesChange: (v: number) => void
  weighting: FactorWeighting
  onWeightingChange: (v: FactorWeighting) => void
  volWindow: number
  onVolWindowChange: (v: number) => void
  costBps: number
  onCostBpsChange: (v: number) => void
  buffer: number
  onBufferChange: (v: number) => void
  tsThreshold: number
  onTsThresholdChange: (v: number) => void
  checkLibraryCorr: boolean
  onCheckLibraryCorrChange: (v: boolean) => void
  windowValid: boolean
  rebalanceValid: boolean
  quantilesValid: boolean
  costValid: boolean
  volValid: boolean
  bufferValid: boolean
  tsThresholdValid: boolean
  horizonsValid: boolean
}) {
  const { t } = useTranslation()
  const idPrefix = useId()
  const [expandedRow, setExpandedRow] = useState<string | null>(null)
  const hasNonDefaultAdvanced =
    rollMode !== 'calendar' || preprocess !== 'auto' || volWindow !== 20 || buffer > 0
  const [advancedOpen, setAdvancedOpen] = useState(hasNonDefaultAdvanced)
  const hasAdvancedError = !volValid || !bufferValid || !horizonsValid
  const showAdvanced = advancedOpen || hasAdvancedError
  const broken = catalog.filter((f) => f.errors.length > 0)
  const isComposite = rows.length >= 2
  const numberValue = (v: number) => (typeof v === 'number' && Number.isFinite(v) ? v : '')

  return (
    <div className="backtest-form">
      <section className="form-section">
        <div className="form-section-head">
          <h3 className="form-section-title">
            {isComposite ? `${t('factors.factorSelection')} (${rows.length})` : t('factors.factor')}
          </h3>
          <div className="toolbar">
            <button
              type="button"
              className="btn btn-xs btn-ghost"
              onClick={onAddRow}
              disabled={
                rows.length >= 12 ||
                catalog.every((f) => f.errors.length > 0 || (f.mode !== 'both' && f.mode !== mode))
              }
              title={t('factors.addFactorHint')}
            >
              <Icon name="plus" size={11} />
              {t('factors.addFactor')}
            </button>
            {isComposite && (
              <button
                type="button"
                className="btn btn-xs btn-ghost btn-icon"
                disabled={!canReloadFactors || reloadingFactors}
                onClick={onReloadFactors}
                title={t('factors.reloadFactorsHint')}
                aria-label={t('factors.reloadFactors')}
              >
                {reloadingFactors ? <span className="spinner" /> : <Icon name="refresh" size={13} />}
              </button>
            )}
          </div>
        </div>

        <div
          className="segmented segmented-full"
          role="group"
          aria-label={t('factors.mode')}
          style={{ marginBottom: 8 }}
        >
          <button
            type="button"
            className={`segmented-btn ${mode === 'cs' ? 'active' : ''}`}
            aria-pressed={mode === 'cs'}
            onClick={() => onModeChange('cs')}
          >
            {t('factors.modeCs')}
          </button>
          <button
            type="button"
            className={`segmented-btn ${mode === 'ts' ? 'active' : ''}`}
            aria-pressed={mode === 'ts'}
            onClick={() => onModeChange('ts')}
          >
            {t('factors.modeTs')}
          </button>
        </div>

        {rows.map((row) => {
          const info = catalog.find((f) => f.key === row.key)
          const hasParams = info ? editableParams(info).length > 0 : false
          const err = rowErrors[row.id]
          const hasParamErr = Boolean(err && Object.keys(err.params).length > 0)
          const showWeight = isComposite || row.weight !== '1' || Boolean(err?.weight)
          const paramsVisible = Boolean(info && hasParams && (!isComposite || expandedRow === row.id || hasParamErr))

          return (
            <div key={row.id} className="field factor-row">
              <div className="field-row">
                <select
                  aria-label={t('factors.factor')}
                  className={err?.modeMismatch ? 'invalid' : undefined}
                  value={row.key}
                  onChange={(e) => onChangeKey(row.id, e.target.value)}
                >
                  {catalog.map((f) => {
                    const incompatible = f.mode !== 'both' && f.mode !== mode
                    const modeSuffix = f.mode !== 'both' ? ` (${f.mode.toUpperCase()})` : ''
                    return (
                      <option
                        key={f.key}
                        value={f.key}
                        disabled={f.errors.length > 0 || (incompatible && f.key !== row.key)}
                      >
                        {f.errors.length > 0
                          ? `${f.key} (${t('factors.factorBroken')})`
                          : `${f.label}${modeSuffix}`}
                      </option>
                    )
                  })}
                </select>
                {!isComposite && (
                  <button
                    type="button"
                    className="btn btn-icon"
                    disabled={!canReloadFactors || reloadingFactors}
                    onClick={onReloadFactors}
                    title={t('factors.reloadFactorsHint')}
                    aria-label={t('factors.reloadFactors')}
                  >
                    {reloadingFactors ? <span className="spinner" /> : <Icon name="refresh" size={14} />}
                  </button>
                )}
                {showWeight && (
                  <input
                    type="number"
                    step="0.1"
                    aria-label={t('factors.weight')}
                    title={t('factors.weight')}
                    value={row.weight}
                    className={`factor-weight-input${err?.weight ? ' invalid' : ''}`}
                    onChange={(e) => onChangeWeight(row.id, e.target.value)}
                  />
                )}
                {isComposite && hasParams && (
                  <button
                    type="button"
                    className={`btn btn-icon${paramsVisible ? ' btn-soft' : ''}`}
                    aria-pressed={paramsVisible}
                    onClick={() => setExpandedRow((cur) => (cur === row.id ? null : row.id))}
                    title={t('alerts.params')}
                    aria-label={t('alerts.params')}
                  >
                    <Icon name="pencil" size={13} />
                  </button>
                )}
                {isComposite && (
                  <button
                    type="button"
                    className="btn btn-icon btn-danger-ghost"
                    onClick={() => onRemoveRow(row.id)}
                    title={t('common.delete')}
                    aria-label={t('common.delete')}
                  >
                    <Icon name="close" size={13} />
                  </button>
                )}
              </div>

              {err?.modeMismatch && info && (
                <div className="field-error">
                  {t('factors.factorModeIncompatible', { mode: info.mode.toUpperCase() })}
                </div>
              )}

              {paramsVisible && info && (
                <div className={isComposite ? 'factor-row-params' : undefined}>
                  <StrategyParamFields
                    strategy={info}
                    paramDraft={row.paramDraft}
                    onParamDraftChange={(name, raw) => onChangeParamDraft(row.id, name, raw)}
                    onResetParams={() => onResetRowParams(row.id)}
                    paramErrors={err?.params ?? {}}
                    idPrefix={`${idPrefix}-${row.id}`}
                  />
                </div>
              )}
            </div>
          )
        })}

        {isComposite && (
          <div className="field" style={{ marginTop: 8, marginBottom: 0 }}>
            <label htmlFor={`${idPrefix}-combine`}>{t('factors.combineMethod')}</label>
            <select
              id={`${idPrefix}-combine`}
              value={combineMethod}
              onChange={(e) => onCombineMethodChange(e.target.value as FactorCombineMethod)}
            >
              <option value="weighted">{t('factors.combineWeighted')}</option>
              <option value="icir_weighted">{t('factors.combineIcir')}</option>
              <option value="orthogonal">{t('factors.combineOrthogonal')}</option>
            </select>
          </div>
        )}

        {broken.length > 0 && (
          <div className="field-error" style={{ marginTop: 6 }}>
            {t('factors.factorBrokenHint')}
            {broken.map((f) => (
              <div key={f.key}>
                <code>{f.module}</code>: {f.errors.join('; ')}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="form-section">
        <div className="form-section-head">
          <h3 className="form-section-title">{`${t('common.symbols')} (${universe.length})`}</h3>
          <div className="toolbar">
            {recommended.length > 0 && (
              <button
                type="button"
                className="btn btn-xs btn-ghost"
                title={t('backtest.applyRecommendedHint')}
                onClick={() => onApplyRecommended(recommended)}
              >
                {t('backtest.applyRecommended', { count: recommended.length })}
              </button>
            )}
            <button type="button" className="btn btn-xs btn-ghost" onClick={onManageUniverse}>
              {t('workspace.manageProducts')}
            </button>
          </div>
        </div>
        <div className="universe-chip-list">
          {universe.length === 0 ? (
            <span className="badge badge-neutral">{t('workspace.noProducts')}</span>
          ) : (
            universe.map((sym) => (
              <button
                key={sym}
                type="button"
                className="universe-chip"
                title={t('workspace.removeFromUniverse', { symbol: sym })}
                aria-label={t('workspace.removeFromUniverse', { symbol: sym })}
                onClick={() => onToggleUniverse(sym)}
              >
                {sym}
                <Icon name="close" size={10} />
              </button>
            ))
          )}
        </div>
      </section>

      <section className="form-section">
        <div className="form-section-head">
          <h3 className="form-section-title">{t('backtest.range')}</h3>
          <div className="range-pills">
            {RANGE_PRESETS.map((years) => {
              const range = isoYearRange(years)
              const active = start === range.start && end === range.end
              return (
                <button
                  key={years}
                  type="button"
                  className={`range-pill ${active ? 'active' : ''}`}
                  title={t('backtest.lastYears', { n: years })}
                  onClick={() => {
                    onStartChange(range.start)
                    onEndChange(range.end)
                  }}
                >
                  {years}Y
                </button>
              )
            })}
          </div>
        </div>
        <div className="form-grid">
          <div className="field">
            <label htmlFor={`${idPrefix}-start`}>{t('common.start')}</label>
            <input
              id={`${idPrefix}-start`}
              type="date"
              value={start}
              className={windowValid ? undefined : 'invalid'}
              onChange={(e) => onStartChange(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor={`${idPrefix}-end`}>{t('common.end')}</label>
            <input
              id={`${idPrefix}-end`}
              type="date"
              value={end}
              className={windowValid ? undefined : 'invalid'}
              onChange={(e) => onEndChange(e.target.value)}
            />
          </div>
        </div>
      </section>

      <section className="form-section">
        <div className="form-grid">
          <div className="field">
            <label htmlFor={`${idPrefix}-reb`}>{t('factors.rebalanceDays')}</label>
            <input
              id={`${idPrefix}-reb`}
              type="number"
              min={1}
              max={60}
              step={1}
              className={rebalanceValid ? undefined : 'invalid'}
              value={numberValue(rebalanceDays)}
              onChange={(e) => onRebalanceDaysChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
            />
          </div>
          <div className="field">
            <label htmlFor={`${idPrefix}-q`}>{t('factors.quantiles')}</label>
            <input
              id={`${idPrefix}-q`}
              type="number"
              min={2}
              max={10}
              step={1}
              className={quantilesValid ? undefined : 'invalid'}
              value={numberValue(nQuantiles)}
              onChange={(e) => onNQuantilesChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
            />
          </div>
          <div className="field">
            <label htmlFor={`${idPrefix}-cost`}>{t('factors.costBps')}</label>
            <input
              id={`${idPrefix}-cost`}
              type="number"
              min={0}
              max={100}
              step="0.5"
              className={costValid ? undefined : 'invalid'}
              value={numberValue(costBps)}
              onChange={(e) => onCostBpsChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
            />
          </div>
          <div className="field">
            <label htmlFor={`${idPrefix}-weighting`}>{t('factors.weighting')}</label>
            <select
              id={`${idPrefix}-weighting`}
              value={weighting}
              onChange={(e) => onWeightingChange(e.target.value as FactorWeighting)}
            >
              <option value="inv_vol">{t('factors.weightingInvVol')}</option>
              <option value="equal">{t('factors.weightingEqual')}</option>
            </select>
          </div>
          {mode === 'ts' && (
            <div className="field field-wide">
              <label htmlFor={`${idPrefix}-ts-thresh`}>{t('factors.tsThreshold')}</label>
              <input
                id={`${idPrefix}-ts-thresh`}
                type="number"
                min={0}
                max={2}
                step="0.05"
                className={tsThresholdValid ? undefined : 'invalid'}
                value={numberValue(tsThreshold)}
                title={t('factors.tsThresholdHint')}
                onChange={(e) => onTsThresholdChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
          )}
        </div>
        <label className="checkbox-row compact">
          <input
            type="checkbox"
            checked={checkLibraryCorr}
            onChange={(e) => onCheckLibraryCorrChange(e.target.checked)}
          />
          <span>{t('factors.checkLibraryCorr')}</span>
        </label>
      </section>

      <section className="form-section">
        <button
          type="button"
          className="backtest-advanced-toggle"
          aria-expanded={showAdvanced}
          onClick={() => setAdvancedOpen((v) => !v)}
        >
          <span>{t('factors.evalSettings')}</span>
          <Icon name="chevron-down" size={13} />
        </button>
        {showAdvanced && (
          <div className="form-grid" style={{ marginTop: 8 }}>
            <div className="field field-wide">
              <label htmlFor={`${idPrefix}-roll`}>{t('backtest.rollMode')}</label>
              <select
                id={`${idPrefix}-roll`}
                value={rollMode}
                onChange={(e) => onRollModeChange(e.target.value as RollMode)}
              >
                <option value="calendar">{t('backtest.rollModeCalendar')}</option>
                <option value="oi">{t('backtest.rollModeOi')}</option>
              </select>
            </div>
            <div className="field field-wide">
              <label htmlFor={`${idPrefix}-prep`}>{t('factors.preprocess')}</label>
              <select
                id={`${idPrefix}-prep`}
                value={preprocess}
                onChange={(e) => onPreprocessChange(e.target.value as FactorPreprocess)}
              >
                <option value="auto">{t('factors.preprocessAuto')}</option>
                <option value="rank" disabled={mode === 'ts'}>
                  {t('factors.preprocessRank')}
                </option>
                <option value="zscore" disabled={mode === 'ts'}>
                  {t('factors.preprocessZscore')}
                </option>
                <option value="forecast">{t('factors.preprocessForecast')}</option>
                <option value="ts_zscore">{t('factors.preprocessTsZscore')}</option>
                <option value="ts_rank">{t('factors.preprocessTsRank')}</option>
                <option value="sign">{t('factors.preprocessSign')}</option>
                <option value="raw">{t('factors.preprocessRaw')}</option>
              </select>
            </div>
            <div className="field">
              <label htmlFor={`${idPrefix}-vol`}>{t('factors.volWindow')}</label>
              <input
                id={`${idPrefix}-vol`}
                type="number"
                min={5}
                max={120}
                step={1}
                className={volValid ? undefined : 'invalid'}
                value={numberValue(volWindow)}
                onChange={(e) => onVolWindowChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
            <div className="field">
              <label htmlFor={`${idPrefix}-buf`}>{t('factors.buffer')}</label>
              <input
                id={`${idPrefix}-buf`}
                type="number"
                min={0}
                max={0.5}
                step="0.05"
                className={bufferValid ? undefined : 'invalid'}
                value={numberValue(buffer)}
                onChange={(e) => onBufferChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
            <div className="field field-wide">
              <label htmlFor={`${idPrefix}-hor`}>{t('factors.horizons')}</label>
              <input
                id={`${idPrefix}-hor`}
                type="text"
                className={horizonsValid ? undefined : 'invalid'}
                value={horizonsText}
                placeholder="1, 5, 10, 20"
                onChange={(e) => onHorizonsTextChange(e.target.value)}
              />
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
