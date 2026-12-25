import { describe, expect, it } from 'vitest'
import {
  correlationHeatmapOption,
  decayBarOption,
  icSeriesOption,
  quantileBarOption,
  quantileEquityOption,
} from './factorBuilders'

describe('factorBuilders', () => {
  it('builds quantile equity option for CS and TS modes', () => {
    const cs = quantileEquityOption(
      true,
      ['2024-01-01', '2024-01-02'],
      [
        { quantile: 1, label: 'Q1', metrics: { annualized_return: -5 }, equity: [1, 0.98] },
        { quantile: 2, label: 'Q2', metrics: { annualized_return: 8 }, equity: [1, 1.03] },
      ],
      { grossEquity: [1, 1.02], netEquity: [1, 1.01], grossLabel: 'Gross', netLabel: 'Net' },
      'cs',
    )
    expect(Array.isArray(cs.series)).toBe(true)
    expect((cs.series as unknown[]).length).toBe(4)

    const ts = quantileEquityOption(
      false,
      ['2024-01-01', '2024-01-02'],
      [],
      { grossEquity: [1, 1.02], netEquity: [1, 1.01], grossLabel: 'Gross', netLabel: 'Net' },
      'ts',
    )
    expect((ts.series as unknown[]).length).toBe(2)

    const withDd = quantileEquityOption(
      true,
      ['2024-01-01', '2024-01-02', '2024-01-03'],
      [],
      { grossEquity: [1, 1.05, 1.0], netEquity: [1, 1.04, 0.99], grossLabel: 'Gross', netLabel: 'Net' },
      'ts',
      { showDrawdown: true, drawdownLabel: 'Drawdown' },
    )
    expect(Array.isArray(withDd.grid)).toBe(true)
    expect((withDd.grid as unknown[]).length).toBe(2)
    expect((withDd.series as unknown[]).length).toBe(3)
  })

  it('builds quantile bar, IC timeline, decay bar, and correlation heatmap options', () => {
    const qbar = quantileBarOption(
      false,
      [
        { quantile: 1, label: 'Q1', metrics: { annualized_return: -3.2 }, equity: [] },
        { quantile: 2, label: 'Q2', metrics: { annualized_return: 6.4 }, equity: [] },
      ],
      'Ann Ret',
    )
    expect(qbar.series).toBeDefined()

    const ic = icSeriesOption(
      true,
      { dates: ['2024-01-01'], rank_ic: [0.05], rolling_ic: [0.04], cum_rank_ic: [0.05] },
      { daily: 'Daily', rolling: 'Roll', cumulative: 'Cum' },
    )
    expect((ic.series as unknown[]).length).toBe(3)

    const decay = decayBarOption(
      false,
      [{ horizon: 5, rank_ic_mean: 0.04, rank_icir: 0.3, nw_tstat: 2.1, ls_ann_return: 5.5, ls_sharpe: 0.8 }],
      { rankIc: 'IC', sharpe: 'Sharpe' },
    )
    expect((decay.series as unknown[]).length).toBe(2)

    const hm = correlationHeatmapOption(
      true,
      ['mom', 'carry'],
      [
        [1, 0.25],
        [0.25, 1],
      ],
    )
    expect(hm.visualMap).toBeDefined()
    expect((hm.series as Array<{ data: unknown[] }>)[0].data.length).toBe(4)

    // XSS escaping on factor labels/keys in heatmap and axis tooltips
    const xssHm = correlationHeatmapOption(true, ['<img src=x onerror=1>', 'safe'], [[1, 0.2], [0.2, 1]])
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const hmHtml = (xssHm.tooltip as any).formatter({ value: [0, 1, 0.2] }) as string
    expect(hmHtml).not.toContain('<img')
    expect(hmHtml).toContain('&lt;img src=x onerror=1&gt;')

    const xssEq = quantileEquityOption(
      true,
      ['2024-01-01'],
      [],
      { grossEquity: [1], netEquity: [1], grossLabel: '<b>Gross</b>', netLabel: 'Net' },
      'ts',
    )
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const eqHtml = (xssEq.tooltip as any).formatter([
      { axisValueLabel: '<svg/onload=1>', seriesName: '<b>Gross</b>', value: 1.0, marker: '' },
    ]) as string
    expect(eqHtml).not.toContain('<svg')
    expect(eqHtml).not.toContain('<b>Gross</b>')
    expect(eqHtml).toContain('&lt;b&gt;Gross&lt;/b&gt;')
  })
})
