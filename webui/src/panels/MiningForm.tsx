import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type {
  FactorMode,
  FactorPreprocess,
  MineFeatureGroup,
  MineMethod,
  MineObjective,
  MineOpGroup,
  MineSplitMode,
  MiningMeta,
  RollMode,
} from '../api/types'
import { Icon } from '../components/Icon'

const RANGE_PRESETS = [3, 5, 10]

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

export type SplitPresetKey = '60_20_20' | '70_15_15' | 'wf3' | 'custom'

export function MiningForm({
  meta,
  mode,
  onModeChange,
  method,
  onMethodChange,
  universe,
  onToggleUniverse,
  onManageUniverse,
  start,
  onStartChange,
  end,
  onEndChange,
  splitPreset,
  onSplitPresetChange,
  valStart,
  onValStartChange,
  oosStart,
  onOosStartChange,
  featureGroups,
  onToggleFeatureGroup,
  opGroups,
  onToggleOpGroup,
  windowsText,
  onWindowsTextChange,
  horizon,
  onHorizonChange,
  rebalanceDays,
  onRebalanceDaysChange,
  costBps,
  onCostBpsChange,
  tsThreshold,
  onTsThresholdChange,
  objective,
  onObjectiveChange,
  maxCorr,
  onMaxCorrChange,
  maxDepth,
  onMaxDepthChange,
  excludeLibRedundant,
  onExcludeLibRedundantChange,
  usePoolOrthogonal,
  onUsePoolOrthogonalChange,
  rollMode,
  onRollModeChange,
  preprocess,
  onPreprocessChange,
  populationSize,
  onPopulationSizeChange,
  generations,
  onGenerationsChange,
  topK,
  onTopKChange,
  seed,
  onSeedChange,
  maxTurnover,
  onMaxTurnoverChange,
  parsimony,
  onParsimonyChange,
  customSeedsText,
  onCustomSeedsTextChange,
  windowValid,
  splitDatesValid,
  windowsValid,
  horizonValid,
  rebalanceValid,
  costValid,
  maxCorrValid,
  maxDepthValid,
  popValid,
  genValid,
}: {
  meta?: MiningMeta
  mode: FactorMode
  onModeChange: (m: FactorMode) => void
  method: MineMethod
  onMethodChange: (m: MineMethod) => void
  universe: string[]
  onToggleUniverse: (sym: string) => void
  onManageUniverse: () => void
  start: string
  onStartChange: (v: string) => void
  end: string
  onEndChange: (v: string) => void
  splitPreset: SplitPresetKey
  onSplitPresetChange: (p: SplitPresetKey) => void
  valStart: string
  onValStartChange: (v: string) => void
  oosStart: string
  onOosStartChange: (v: string) => void
  featureGroups: MineFeatureGroup[]
  onToggleFeatureGroup: (g: MineFeatureGroup) => void
  opGroups: MineOpGroup[]
  onToggleOpGroup: (g: MineOpGroup) => void
  windowsText: string
  onWindowsTextChange: (v: string) => void
  horizon: number
  onHorizonChange: (v: number) => void
  rebalanceDays: number
  onRebalanceDaysChange: (v: number) => void
  costBps: number
  onCostBpsChange: (v: number) => void
  tsThreshold: number
  onTsThresholdChange: (v: number) => void
  objective: MineObjective
  onObjectiveChange: (v: MineObjective) => void
  maxCorr: number
  onMaxCorrChange: (v: number) => void
  maxDepth: number
  onMaxDepthChange: (v: number) => void
  excludeLibRedundant: boolean
  onExcludeLibRedundantChange: (v: boolean) => void
  usePoolOrthogonal: boolean
  onUsePoolOrthogonalChange: (v: boolean) => void
  rollMode: RollMode
  onRollModeChange: (v: RollMode) => void
  preprocess: FactorPreprocess
  onPreprocessChange: (v: FactorPreprocess) => void
  populationSize: number
  onPopulationSizeChange: (v: number) => void
  generations: number
  onGenerationsChange: (v: number) => void
  topK: number
  onTopKChange: (v: number) => void
  seed: number
  onSeedChange: (v: number) => void
  maxTurnover: number
  onMaxTurnoverChange: (v: number) => void
  parsimony: number
  onParsimonyChange: (v: number) => void
  customSeedsText: string
  onCustomSeedsTextChange: (v: string) => void
  windowValid: boolean
  splitDatesValid: boolean
  windowsValid: boolean
  horizonValid: boolean
  rebalanceValid: boolean
  costValid: boolean
  maxCorrValid: boolean
  maxDepthValid: boolean
  popValid: boolean
  genValid: boolean
}) {
  const { t, i18n } = useTranslation()
  const isZh = i18n.resolvedLanguage === 'zh'
  const idPrefix = useId()
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const hasAdvancedErr = !popValid || !genValid
  const showAdvanced = advancedOpen || hasAdvancedErr
  const numberValue = (v: number) => (typeof v === 'number' && Number.isFinite(v) ? v : '')

  const embargoDays = Number.isInteger(horizon) && horizon >= 1 ? horizon + 1 : 6
  const splitMode: MineSplitMode = splitPreset === 'wf3' ? 'walk_forward' : 'holdout'
  const trainPct = splitPreset === '70_15_15' ? 70 : 60
  const valPct = splitPreset === '70_15_15' ? 15 : 20
  const oosPct = 100 - trainPct - valPct

  const featMeta = meta?.feature_groups ?? [
    { key: 'ohlc' as const, label_zh: '基础量价', label_en: 'Price & OHLC', features: [] },
    { key: 'flow' as const, label_zh: '量仓资金流', label_en: 'Volume & OI Flow', features: [] },
    { key: 'term_structure' as const, label_zh: '期限结构', label_en: 'Term Structure', features: [] },
  ]
  const opMeta = meta?.op_groups ?? [
    { key: 'trend' as const, label_zh: '趋势均线', label_en: 'Trend & Moving Avg', cs_only: false, ops: [] },
    { key: 'extremes' as const, label_zh: '极值分位', label_en: 'Extremes & Rank', cs_only: false, ops: [] },
    { key: 'volatility_corr' as const, label_zh: '波动与相关', label_en: 'Volatility & Corr', cs_only: false, ops: [] },
    { key: 'cross_section' as const, label_zh: '截面变换', label_en: 'Cross-Sectional', cs_only: true, ops: [] },
    { key: 'math' as const, label_zh: '算术非线性', label_en: 'Arithmetic & Nonlinear', cs_only: false, ops: [] },
  ]

  return (
    <div className="backtest-form">
      <section className="form-section">
        <div className="form-section-head">
          <h3 className="form-section-title">{t('mining.modeAndEngine')}</h3>
        </div>
        <div className="segmented segmented-full" role="group" aria-label={t('factors.mode')} style={{ marginBottom: 6 }}>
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
        <div className="segmented segmented-full" role="group" aria-label={t('mining.method')}>
          {(
            [
              ['template', t('mining.methodTemplate')],
              ['gp', t('mining.methodGp')],
              ['hybrid', t('mining.methodHybrid')],
            ] as const
          ).map(([k, lbl]) => (
            <button
              key={k}
              type="button"
              className={`segmented-btn ${method === k ? 'active' : ''}`}
              aria-pressed={method === k}
              onClick={() => onMethodChange(k)}
            >
              {lbl}
            </button>
          ))}
        </div>
      </section>

      <section className="form-section">
        <div className="form-section-head">
          <h3 className="form-section-title">{`${t('common.symbols')} (${universe.length})`}</h3>
          <button type="button" className="btn btn-xs btn-ghost" onClick={onManageUniverse}>
            {t('workspace.manageProducts')}
          </button>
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
          <h3 className="form-section-title">{t('mining.splitTitle')}</h3>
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
        <div className="form-grid" style={{ marginBottom: 8 }}>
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

        <div className="range-pills" style={{ marginBottom: 7 }}>
          {(
            [
              ['60_20_20', t('mining.splitHoldout60')],
              ['70_15_15', t('mining.splitHoldout70')],
              ['wf3', t('mining.splitWalkForward')],
              ['custom', t('mining.splitCustom')],
            ] as const
          ).map(([k, lbl]) => (
            <button
              key={k}
              type="button"
              className={`range-pill ${splitPreset === k ? 'active' : ''}`}
              aria-pressed={splitPreset === k}
              onClick={() => onSplitPresetChange(k)}
            >
              {lbl}
            </button>
          ))}
        </div>

        <div className="mine-split-bar" aria-label={t('mining.splitTitle')}>
          {splitMode === 'walk_forward' ? (
            <>
              <span className="mine-split-seg is-train" style={{ flex: 20 }}>
                {t('mining.trainSegment')}
              </span>
              <span className="mine-split-seg is-val" style={{ flex: 60 }}>
                WF 3× {t('mining.valSegment')}
              </span>
              <span className="mine-split-embargo" title={`Embargo ${embargoDays}d`} />
              <span className="mine-split-seg is-oos" style={{ flex: 20 }}>
                {t('mining.oosSegment')} 20%
              </span>
            </>
          ) : (
            <>
              <span className="mine-split-seg is-train" style={{ flex: trainPct }}>
                {t('mining.trainSegment')} {splitPreset === 'custom' ? '' : `${trainPct}%`}
              </span>
              <span className="mine-split-embargo" title={`Embargo ${embargoDays}d`} />
              <span className="mine-split-seg is-val" style={{ flex: valPct }}>
                {t('mining.valSegment')} {splitPreset === 'custom' ? '' : `${valPct}%`}
              </span>
              <span className="mine-split-embargo" title={`Embargo ${embargoDays}d`} />
              <span className="mine-split-seg is-oos" style={{ flex: oosPct }}>
                {t('mining.oosSegment')} {splitPreset === 'custom' ? '' : `${oosPct}%`}
              </span>
            </>
          )}
        </div>
        <p className="field-hint" style={{ marginTop: 4 }}>
          {t('mining.embargoHint', { days: embargoDays })}
        </p>

        {splitPreset === 'custom' && (
          <div className="form-grid" style={{ marginTop: 6 }}>
            <div className="field">
              <label htmlFor={`${idPrefix}-vstart`}>{t('mining.valStart')}</label>
              <input
                id={`${idPrefix}-vstart`}
                type="date"
                value={valStart}
                className={splitDatesValid ? undefined : 'invalid'}
                onChange={(e) => onValStartChange(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor={`${idPrefix}-ostart`}>{t('mining.oosStart')}</label>
              <input
                id={`${idPrefix}-ostart`}
                type="date"
                value={oosStart}
                className={splitDatesValid ? undefined : 'invalid'}
                onChange={(e) => onOosStartChange(e.target.value)}
              />
            </div>
          </div>
        )}
      </section>

      <section className="form-section">
        <div className="form-section-head">
          <h3 className="form-section-title">{t('mining.searchSpace')}</h3>
        </div>
        <div className="field" style={{ marginBottom: 8 }}>
          <label>{t('mining.featureGroups')}</label>
          <div className="mine-chip-group">
            {featMeta.map((g) => {
              const active = featureGroups.includes(g.key)
              return (
                <button
                  key={g.key}
                  type="button"
                  className={`mine-toggle-chip ${active ? 'active' : ''}`}
                  aria-pressed={active}
                  onClick={() => onToggleFeatureGroup(g.key)}
                >
                  {isZh ? g.label_zh : g.label_en}
                </button>
              )
            })}
          </div>
        </div>
        <div className="field" style={{ marginBottom: 8 }}>
          <label>{t('mining.opGroups')}</label>
          <div className="mine-chip-group">
            {opMeta.map((g) => {
              const disabled = g.cs_only && mode === 'ts'
              const active = !disabled && opGroups.includes(g.key)
              return (
                <button
                  key={g.key}
                  type="button"
                  className={`mine-toggle-chip ${active ? 'active' : ''}`}
                  aria-pressed={active}
                  disabled={disabled}
                  onClick={() => onToggleOpGroup(g.key)}
                >
                  {isZh ? g.label_zh : g.label_en}
                </button>
              )
            })}
          </div>
        </div>
        <div className="field" style={{ marginBottom: 0 }}>
          <div className="field-label-row">
            <label htmlFor={`${idPrefix}-wins`}>{t('mining.windows')}</label>
            <div className="range-pills">
              <button
                type="button"
                className="range-pill"
                onClick={() => onWindowsTextChange('3, 5, 10, 15, 20')}
              >
                {t('mining.windowPresetShort')}
              </button>
              <button
                type="button"
                className="range-pill"
                onClick={() => onWindowsTextChange('5, 10, 20, 40, 60')}
              >
                {t('mining.windowPresetMedium')}
              </button>
              <button
                type="button"
                className="range-pill"
                onClick={() => onWindowsTextChange('5, 10, 20, 40, 60, 120')}
              >
                {t('mining.windowPresetFull')}
              </button>
            </div>
          </div>
          <input
            id={`${idPrefix}-wins`}
            type="text"
            className={windowsValid ? undefined : 'invalid'}
            value={windowsText}
            placeholder="5, 10, 20, 40, 60, 120"
            onChange={(e) => onWindowsTextChange(e.target.value)}
          />
        </div>
      </section>

      <section className="form-section">
        <div className="form-section-head">
          <h3 className="form-section-title">{t('mining.fitnessAndGuards')}</h3>
        </div>
        <div className="form-grid">
          <div className="field field-wide">
            <label htmlFor={`${idPrefix}-obj`}>{t('mining.objective')}</label>
            <select
              id={`${idPrefix}-obj`}
              value={objective}
              onChange={(e) => onObjectiveChange(e.target.value as MineObjective)}
            >
              <option value="icir">{t('mining.objIcir')}</option>
              <option value="sharpe">{t('mining.objSharpe')}</option>
              <option value="ic">{t('mining.objIc')}</option>
              <option value="composite">{t('mining.objComposite')}</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor={`${idPrefix}-hor`}>{t('mining.horizon')}</label>
            <input
              id={`${idPrefix}-hor`}
              type="number"
              min={1}
              max={60}
              step={1}
              className={horizonValid ? undefined : 'invalid'}
              value={numberValue(horizon)}
              onChange={(e) => onHorizonChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
            />
          </div>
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
            <label htmlFor={`${idPrefix}-corr`}>{t('mining.maxCorr')}</label>
            <input
              id={`${idPrefix}-corr`}
              type="number"
              min={0.2}
              max={0.98}
              step="0.05"
              className={maxCorrValid ? undefined : 'invalid'}
              value={numberValue(maxCorr)}
              onChange={(e) => onMaxCorrChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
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
          {method !== 'template' && (
            <div className="field">
              <label htmlFor={`${idPrefix}-depth`}>{t('mining.maxDepth')}</label>
              <input
                id={`${idPrefix}-depth`}
                type="number"
                min={2}
                max={6}
                step={1}
                className={maxDepthValid ? undefined : 'invalid'}
                value={numberValue(maxDepth)}
                onChange={(e) => onMaxDepthChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
          )}
          {mode === 'ts' && (
            <div className="field">
              <label htmlFor={`${idPrefix}-tsth`}>{t('factors.tsThreshold')}</label>
              <input
                id={`${idPrefix}-tsth`}
                type="number"
                min={0}
                max={2}
                step="0.05"
                value={numberValue(tsThreshold)}
                onChange={(e) => onTsThresholdChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
          )}
        </div>
        <label className="checkbox-row compact">
          <input
            type="checkbox"
            checked={excludeLibRedundant}
            onChange={(e) => onExcludeLibRedundantChange(e.target.checked)}
          />
          <span>{t('mining.excludeLibRedundant')}</span>
        </label>
        <label className="checkbox-row compact">
          <input
            type="checkbox"
            checked={usePoolOrthogonal}
            onChange={(e) => onUsePoolOrthogonalChange(e.target.checked)}
          />
          <span>{t('mining.usePoolOrthogonal')}</span>
        </label>
      </section>

      <section className="form-section">
        <button
          type="button"
          className="backtest-advanced-toggle"
          aria-expanded={showAdvanced}
          onClick={() => setAdvancedOpen((v) => !v)}
        >
          <span>{t('mining.advancedSettings')}</span>
          <Icon name="chevron-down" size={13} />
        </button>
        {showAdvanced && (
          <div className="form-grid" style={{ marginTop: 8 }}>
            {method !== 'template' && (
              <>
                <div className="field">
                  <label htmlFor={`${idPrefix}-pop`}>{t('mining.populationSize')}</label>
                  <input
                    id={`${idPrefix}-pop`}
                    type="number"
                    min={20}
                    max={600}
                    step={20}
                    className={popValid ? undefined : 'invalid'}
                    value={numberValue(populationSize)}
                    onChange={(e) =>
                      onPopulationSizeChange(e.target.value === '' ? Number.NaN : Number(e.target.value))
                    }
                  />
                </div>
                <div className="field">
                  <label htmlFor={`${idPrefix}-gen`}>{t('mining.generations')}</label>
                  <input
                    id={`${idPrefix}-gen`}
                    type="number"
                    min={1}
                    max={50}
                    step={1}
                    className={genValid ? undefined : 'invalid'}
                    value={numberValue(generations)}
                    onChange={(e) =>
                      onGenerationsChange(e.target.value === '' ? Number.NaN : Number(e.target.value))
                    }
                  />
                </div>
              </>
            )}
            <div className="field">
              <label htmlFor={`${idPrefix}-topk`}>{t('mining.topK')}</label>
              <input
                id={`${idPrefix}-topk`}
                type="number"
                min={1}
                max={50}
                step={1}
                value={numberValue(topK)}
                onChange={(e) => onTopKChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
            <div className="field">
              <label htmlFor={`${idPrefix}-seed`}>{t('mining.seed')}</label>
              <input
                id={`${idPrefix}-seed`}
                type="number"
                min={0}
                step={1}
                value={numberValue(seed)}
                onChange={(e) => onSeedChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
            <div className="field">
              <label htmlFor={`${idPrefix}-maxto`}>{t('mining.maxTurnover')}</label>
              <input
                id={`${idPrefix}-maxto`}
                type="number"
                min={5}
                max={250}
                step={5}
                value={numberValue(maxTurnover)}
                onChange={(e) => onMaxTurnoverChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
            <div className="field">
              <label htmlFor={`${idPrefix}-pars`}>{t('mining.parsimony')}</label>
              <input
                id={`${idPrefix}-pars`}
                type="number"
                min={0}
                max={0.1}
                step="0.002"
                value={numberValue(parsimony)}
                onChange={(e) => onParsimonyChange(e.target.value === '' ? Number.NaN : Number(e.target.value))}
              />
            </div>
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
            {method !== 'template' && (
              <div className="field field-wide">
                <label htmlFor={`${idPrefix}-seeds`}>{t('mining.customSeeds')}</label>
                <textarea
                  id={`${idPrefix}-seeds`}
                  rows={2}
                  className="mono"
                  value={customSeedsText}
                  placeholder={t('mining.customSeedsPlaceholder')}
                  onChange={(e) => onCustomSeedsTextChange(e.target.value)}
                />
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  )
}
