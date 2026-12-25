import { describe, expect, it } from 'vitest'
import { computeDrawdownPct, equityDrawdownOption } from './builders'

describe('computeDrawdownPct', () => {
  it('computes running peak-to-trough drawdown percentages and preserves nulls', () => {
    expect(computeDrawdownPct([100_000, 120_000, 108_000, null, 125_000, 100_000])).toEqual([
      0,
      0,
      -10,
      null,
      0,
      -20,
    ])
  })

  it('returns 0 when peak equity has not risen above zero', () => {
    expect(computeDrawdownPct([0, -500])).toEqual([0, 0])
  })
})

describe('equityDrawdownOption', () => {
  const dates = ['2024-01-02', '2024-01-03', '2024-01-04']
  const equities = [100_000, 120_000, 108_000]

  it('builds a linked 2-grid equity + underwater drawdown chart when enabled', () => {
    const opt = equityDrawdownOption(true, dates, equities, {
      showDrawdown: true,
      equityLabel: 'Equity Curve',
      drawdownLabel: 'Drawdown',
    })
    expect(opt.grid).toHaveLength(2)
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const series = opt.series as any[]
    expect(series).toHaveLength(2)
    expect(series[0].name).toBe('Equity Curve')
    expect(series[1].name).toBe('Drawdown')
    expect(series[1].data).toEqual([0, 0, -10])
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const dz = opt.dataZoom as any[]
    expect(dz[0].xAxisIndex).toEqual([0, 1])
    expect(dz[1].xAxisIndex).toEqual([0, 1])
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect((opt.yAxis as any[])[1].max).toBe(0)
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const fmt = (opt.tooltip as any).formatter as (p: unknown) => string
    const html = fmt([
      { axisValueLabel: '2024-01-04', seriesName: 'Drawdown', value: -10, marker: '' },
      { axisValueLabel: '2024-01-04', seriesName: 'Equity Curve', value: 108_000, marker: '' },
    ])
    expect(html.match(/2024-01-04/g)).toHaveLength(1)
    expect(html.indexOf('Equity Curve')).toBeLessThan(html.indexOf('Drawdown'))
    expect(html).toContain('-10.00%')
  })

  it('builds a single-grid equity curve when drawdown is hidden', () => {
    const opt = equityDrawdownOption(false, dates, equities, {
      showDrawdown: false,
      equityLabel: 'Equity Curve',
      drawdownLabel: 'Drawdown',
    })
    expect(Array.isArray(opt.grid)).toBe(false)
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect((opt.series as any[])).toHaveLength(1)
  })

  it('escapes HTML payloads in equity/drawdown tooltip formatter', () => {
    const opt = equityDrawdownOption(true, dates, equities, {
      showDrawdown: true,
      equityLabel: '<img src=x onerror=alert(1)>',
      drawdownLabel: 'Drawdown',
    })
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const fmt = (opt.tooltip as any).formatter as (p: unknown) => string
    const html = fmt([
      { axisValueLabel: '<script>x</script>', seriesName: '<img src=x onerror=alert(1)>', value: 100, marker: '' },
    ])
    expect(html).not.toContain('<img')
    expect(html).not.toContain('<script>')
    expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;')
    expect(html).toContain('&lt;script&gt;x&lt;/script&gt;')
  })
})
