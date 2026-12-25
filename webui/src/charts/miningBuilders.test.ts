import { describe, expect, it } from 'vitest'
import type { MineCandidate, MineEvolutionPoint, MineSplitSummary } from '../api/types'
import {
  candidateByYearOption,
  crossCorrHeatmapOption,
  evolutionCurveOption,
  overfitScatterOption,
  threePhaseEquityOption,
} from './miningBuilders'

const SPLITS: MineSplitSummary = {
  split_mode: 'holdout',
  embargo: 6,
  n_bars: 4,
  train_bars: 2,
  val_bars: 1,
  oos_bars: 1,
  train_start: '2024-01-02',
  train_end: '2024-01-03',
  val_start: '2024-01-04',
  val_end: '2024-01-04',
  oos_start: '2024-01-05',
  oos_end: '2024-01-05',
  folds: [],
}

const CAND: MineCandidate = {
  id: 'c1',
  rank: 1,
  expr: 'cs_rank(carry)',
  direction: 1,
  source: 'gp',
  status: 'passed',
  explanation_zh: '对展期收益做截面排序',
  explanation_en: 'cross-sectional rank of Carry',
  ast: { kind: 'op', op: 'cs_rank', args: [{ kind: 'feature', name: 'carry' }] },
  stats: { nodes: 2, depth: 2, max_lookback: 0, features: ['carry'], ops: ['cs_rank'] },
  train: { rank_ic_mean: 0.08, rank_icir: 0.65, nw_tstat: 3.1, win_rate: 62, net_sharpe: 1.4, ann_return: 12, max_drawdown: 5, ann_turnover: 3, coverage_pct: 99 },
  val: { rank_ic_mean: 0.07, rank_icir: 0.58, nw_tstat: 2.6, win_rate: 60, net_sharpe: 1.2, ann_return: 10, max_drawdown: 4, ann_turnover: 3.1, coverage_pct: 99 },
  oos: { rank_ic_mean: 0.06, rank_icir: 0.52, nw_tstat: 2.3, win_rate: 58, net_sharpe: 1.1, ann_return: 9, max_drawdown: 4.5, ann_turnover: 3.2, coverage_pct: 99 },
  oos_retention: 0.8,
  fdr_q: 0.02,
  max_lib_corr: 0.35,
  max_lib_key: 'ewmac',
  most_similar_lib: [],
  equity: [1, 1.02, 1.04, 1.07],
  by_year: [{ year: 2024, rank_ic_mean: 0.07, rank_icir: 0.6, ann_return: 11, sharpe_ratio: 1.3 }],
}

describe('miningBuilders', () => {
  it('builds evolution curve with 3 series', () => {
    const pts: MineEvolutionPoint[] = [
      { gen: 0, label: 'Templates', evaluated: 40, cache_hit_rate: 30, train_best: 0.5, val_best: 0.4, val_median: 0.2 },
      { gen: 1, label: 'Gen 1', evaluated: 120, cache_hit_rate: 62, train_best: 0.7, val_best: 0.55, val_median: 0.3 },
    ]
    const opt = evolutionCurveOption(false, pts, { trainBest: 'Tr', valBest: 'Va', valMedian: 'Med' })
    expect(opt.series).toHaveLength(3)
  })

  it('builds overfit scatter with diagonal guide and candidate points', () => {
    const opt = overfitScatterOption(true, [CAND], 'oos', 'c1', {
      xLabel: 'Train',
      yLabel: 'OOS',
      passed: 'Passed',
      warning: 'Warn',
      decay: 'Decay',
    })
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const scatter = (opt.series as any[])[1]
    expect(scatter.data).toHaveLength(1)
    expect(scatter.data[0].candidateId).toBe('c1')
  })

  it('adds Val and OOS markLines on three-phase equity chart', () => {
    const opt = threePhaseEquityOption(
      false,
      ['2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05'],
      [1, 1.01, 1.03, 1.06],
      SPLITS,
      'Pool',
    )
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const s0 = (opt.series as any[])[0]
    expect(s0.markLine.data.map((m: { xAxis: string }) => m.xAxis)).toEqual(['2024-01-04', '2024-01-05'])
  })

  it('builds by-year bars and cross-correlation heatmap', () => {
    const yr = candidateByYearOption(false, CAND.by_year, 'Ann Ret')
    expect(yr.series).toHaveLength(1)
    const hm = crossCorrHeatmapOption(true, ['#1'], ['ewmac', 'carry'], [[0.35, 0.8]])
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect((hm.series as any[])[0].data).toHaveLength(2)
  })

  it('escapes HTML payloads in scatter and cross-correlation heatmap tooltips', () => {
    const xssCand: MineCandidate = { ...CAND, expr: '<img src=x onerror=alert(1)>' }
    const sc = overfitScatterOption(true, [xssCand], 'oos', 'c1', {
      xLabel: '<b>Train</b>',
      yLabel: 'OOS',
      passed: 'Passed',
      warning: 'Warn',
      decay: 'Decay',
    })
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const scHtml = (sc.tooltip as any).formatter({
      data: { rank: 1, expr: xssCand.expr, value: [0.5, 0.4] },
    }) as string
    expect(scHtml).not.toContain('<img')
    expect(scHtml).toContain('&lt;img src=x onerror=alert(1)&gt;')
    expect(scHtml).toContain('&lt;b&gt;Train&lt;/b&gt;')

    const hm = crossCorrHeatmapOption(true, ['<script>x</script>'], ['<svg/onload=1>'], [[0.5]])
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const hmHtml = (hm.tooltip as any).formatter({ value: [0, 0, 0.5] }) as string
    expect(hmHtml).not.toContain('<script>')
    expect(hmHtml).not.toContain('<svg')
    expect(hmHtml).toContain('&lt;script&gt;x&lt;/script&gt;')
    expect(hmHtml).toContain('&lt;svg/onload=1&gt;')
  })
})
