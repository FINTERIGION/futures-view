import type { EChartsOption } from 'echarts'
import { baseOption, categoryAxis, chartTokens, escapeHtml, sliderZoomStyle, valueAxis } from './theme'

/** Compute running peak-to-trough drawdown percentage (<= 0) for an equity series. */
export function computeDrawdownPct(
  equities: (number | null)[],
  fixedBase?: number | null,
): (number | null)[] {
  let peak = -Infinity
  const base =
    typeof fixedBase === 'number' && Number.isFinite(fixedBase) && fixedBase > 0 ? fixedBase : null
  return equities.map((v) => {
    if (v === null || !Number.isFinite(v)) return null
    if (v > peak) peak = v
    const denom = base ?? peak
    if (denom <= 0) return 0
    const dd = ((v - peak) / denom) * 100
    return dd >= 0 ? 0 : Number(dd.toFixed(2))
  })
}

const formatMoneyAxis = (v: number) =>
  Math.abs(v) >= 1_000_000
    ? `${(v / 1_000_000).toFixed(1)}M`
    : v.toLocaleString(undefined, { maximumFractionDigits: 0 })

const formatMoneyTooltip = (v: unknown) =>
  typeof v === 'number'
    ? v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : String(v ?? '--')

const formatPercentTooltip = (v: unknown) =>
  typeof v === 'number' ? `${v.toFixed(2)}%` : String(v ?? '--')

export function equityDrawdownOption(
  dark: boolean,
  dates: string[],
  equities: (number | null)[],
  opts: { showDrawdown: boolean; equityLabel: string; drawdownLabel: string; fixedBase?: number | null },
): EChartsOption {
  if (!opts.showDrawdown) {
    return lineSeriesOption(dark, dates, [{ name: opts.equityLabel, values: equities }], {
      money: true,
      area: true,
    })
  }

  const base = baseOption(dark)
  const { categorical, ink } = chartTokens(dark)
  const eqColor = categorical[0]
  const ddColor = dark ? '#f06a6a' : '#dc2626'
  const drawdowns = computeDrawdownPct(equities, opts.fixedBase)
  const nameCss = `font-size:12px;color:${ink.secondary};font-weight:400`
  const valueCss = `font-size:12px;color:${ink.primary};font-weight:600;font-variant-numeric:tabular-nums`

  const formatEquityTooltip = (raw: unknown): string => {
    const items = (Array.isArray(raw) ? raw : [raw]) as Array<{
      axisValueLabel?: string
      marker?: string
      seriesName?: string
      value?: unknown
    }>
    if (!items.length) return ''
    // Keep equity row above drawdown row regardless of which pane the cursor is in.
    const sorted = [...items].sort((a, b) =>
      a.seriesName === opts.equityLabel ? -1 : b.seriesName === opts.equityLabel ? 1 : 0,
    )
    const rows = sorted.map((p) => {
      const val =
        p.seriesName === opts.drawdownLabel ? formatPercentTooltip(p.value) : formatMoneyTooltip(p.value)
      return (
        `<div style="margin:5px 0 0;line-height:1.2">${p.marker ?? ''}` +
        `<span style="${nameCss};margin-left:2px">${escapeHtml(p.seriesName ?? '')}</span>` +
        `<span style="float:right;margin-left:18px;${valueCss}">${escapeHtml(val)}</span>` +
        '<div style="clear:both"></div></div>'
      )
    })
    return (
      `<div style="font-size:12px;color:${ink.primary};font-weight:600;line-height:1.2;margin-bottom:2px">` +
      `${escapeHtml(items[0].axisValueLabel ?? '')}</div>${rows.join('')}`
    )
  }

  return {
    ...base,
    legend: { show: false },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: 60, right: 18, top: 12, height: '45%', containLabel: false },
      { left: 60, right: 18, top: '60%', height: '21%', containLabel: false },
    ],
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      axisPointer: { type: 'line' },
      formatter: formatEquityTooltip,
    },
    xAxis: [
      categoryAxis(dark, dates, {
        gridIndex: 0,
        axisLabel: { show: false },
        axisPointer: { label: { show: false } },
      }),
      categoryAxis(dark, dates, {
        gridIndex: 1,
        axisLabel: {
          show: true,
          margin: 6,
          alignMinLabel: 'left',
          alignMaxLabel: 'right',
          hideOverlap: true,
        },
      }),
    ],
    yAxis: [
      valueAxis(dark, {
        gridIndex: 0,
        scale: true,
        axisLabel: { formatter: formatMoneyAxis },
      }),
      valueAxis(dark, {
        gridIndex: 1,
        max: 0,
        splitNumber: 2,
        axisLabel: { formatter: '{value}%' },
      }),
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: [0, 1] },
      { type: 'slider', xAxisIndex: [0, 1], ...sliderZoomStyle(dark) },
    ],
    series: [
      {
        name: opts.equityLabel,
        type: 'line',
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: equities,
        showSymbol: false,
        lineStyle: { width: 1.8, color: eqColor },
        itemStyle: { color: eqColor },
        areaStyle: { color: eqColor, opacity: 0.09 },
        tooltip: { valueFormatter: formatMoneyTooltip },
        connectNulls: false,
      },
      {
        name: opts.drawdownLabel,
        type: 'line',
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: drawdowns,
        showSymbol: false,
        lineStyle: { width: 1.25, color: ddColor },
        itemStyle: { color: ddColor },
        areaStyle: {
          color: {
            type: 'linear' as const,
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: dark ? 'rgba(240, 106, 106, 0.24)' : 'rgba(220, 38, 38, 0.16)' },
              { offset: 1, color: dark ? 'rgba(240, 106, 106, 0.04)' : 'rgba(220, 38, 38, 0.02)' },
            ],
          },
        },
        tooltip: { valueFormatter: formatPercentTooltip },
        connectNulls: false,
      },
    ],
  }
}

export function lineSeriesOption(
  dark: boolean,
  dates: string[],
  series: { name: string; values: (number | null)[] }[],
  opts: { percent?: boolean; area?: boolean; money?: boolean } = {},
): EChartsOption {
  const { categorical } = chartTokens(dark)
  const showLegend = series.length > 1
  return {
    ...baseOption(dark),
    legend: showLegend ? { ...baseOption(dark).legend, data: series.map((s) => s.name) } : { show: false },
    grid: { ...(baseOption(dark).grid as object), top: showLegend ? 32 : 16, bottom: 44 },
    tooltip: {
      ...baseOption(dark).tooltip,
      trigger: 'axis',
      ...(opts.money
        ? {
            valueFormatter: formatMoneyTooltip,
          }
        : {}),
    },
    xAxis: categoryAxis(dark, dates, {
      axisLabel: {
        margin: 6,
        alignMinLabel: 'left',
        alignMaxLabel: 'right',
        hideOverlap: true,
      },
    }),
    yAxis: valueAxis(
      dark,
      opts.percent
        ? { axisLabel: { formatter: '{value}%' } }
        : opts.money
          ? {
              scale: true,
              axisLabel: {
                formatter: formatMoneyAxis,
              },
            }
          : {},
    ),
    dataZoom: [
      { type: 'inside' },
      { type: 'slider', ...sliderZoomStyle(dark) },
    ],
    series: series.map((s, i) => ({
      name: s.name,
      type: 'line',
      data: s.values,
      showSymbol: false,
      lineStyle: { width: 1.8, color: categorical[i % categorical.length] },
      itemStyle: { color: categorical[i % categorical.length] },
      areaStyle: opts.area ? { color: categorical[i % categorical.length], opacity: 0.09 } : undefined,
      connectNulls: false,
    })),
  }
}
