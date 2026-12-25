import type { EChartsOption } from 'echarts'
import type { FactorDecayRow, FactorQuantileRow } from '../api/types'
import { computeDrawdownPct } from './builders'
import { baseOption, categoryAxis, chartTokens, escapeHtml, sliderZoomStyle, valueAxis } from './theme'

const fmtPct = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? `${v.toFixed(2)}%` : '--')
const fmtNum = (v: unknown, digits = 3) => (typeof v === 'number' && Number.isFinite(v) ? v.toFixed(digits) : '--')

interface AxisTooltipItem {
  axisValueLabel?: string
  marker?: string
  seriesName?: string
  value?: unknown
}

function buildAxisTooltip(
  dark: boolean,
  raw: unknown,
  formatValue: (seriesName: string, value: unknown) => string,
  orderWeight?: (seriesName: string) => number,
): string {
  const { ink } = chartTokens(dark)
  const items = (Array.isArray(raw) ? raw : [raw]) as AxisTooltipItem[]
  if (!items.length) return ''
  const sorted = orderWeight
    ? [...items].sort((a, b) => orderWeight(a.seriesName ?? '') - orderWeight(b.seriesName ?? ''))
    : items
  const nameCss = `font-size:12px;color:${ink.secondary};font-weight:400`
  const valueCss = `font-size:12px;color:${ink.primary};font-weight:600;font-variant-numeric:tabular-nums`
  const rows = sorted.map((p) => {
    const name = p.seriesName ?? ''
    const val = formatValue(name, p.value)
    return (
      `<div style="margin:5px 0 0;line-height:1.2">${p.marker ?? ''}` +
      `<span style="${nameCss};margin-left:2px">${escapeHtml(name)}</span>` +
      `<span style="float:right;margin-left:18px;${valueCss}">${escapeHtml(val)}</span>` +
      '<div style="clear:both"></div></div>'
    )
  })
  return (
    `<div style="font-size:12px;color:${ink.primary};font-weight:600;line-height:1.2;margin-bottom:2px">` +
    `${escapeHtml(items[0].axisValueLabel ?? '')}</div>${rows.join('')}`
  )
}

export function quantileEquityOption(
  dark: boolean,
  dates: string[],
  quantiles: FactorQuantileRow[],
  portfolio: {
    grossEquity: (number | null)[]
    netEquity: (number | null)[]
    grossLabel: string
    netLabel: string
  },
  mode: 'cs' | 'ts',
  opts: { showDrawdown?: boolean; drawdownLabel?: string } = {},
): EChartsOption {
  const base = baseOption(dark)
  const { categorical, candle } = chartTokens(dark)
  const eqColor = categorical[0]
  const ddColor = dark ? '#f06a6a' : '#dc2626'
  const showDrawdown = Boolean(opts.showDrawdown)
  const drawdownLabel = opts.drawdownLabel ?? 'Drawdown'
  const series: Array<Record<string, unknown>> = []

  if (mode === 'cs') {
    quantiles.forEach((q, idx) => {
      const color = categorical[(idx + 1) % categorical.length]
      series.push({
        name: q.label,
        type: 'line',
        ...(showDrawdown ? { xAxisIndex: 0, yAxisIndex: 0 } : {}),
        data: q.equity,
        showSymbol: false,
        lineStyle: { width: 1.25, color, opacity: 0.72 },
        itemStyle: { color },
        connectNulls: false,
      })
    })
  }

  series.push({
    name: portfolio.grossLabel,
    type: 'line',
    ...(showDrawdown ? { xAxisIndex: 0, yAxisIndex: 0 } : {}),
    data: portfolio.grossEquity,
    showSymbol: false,
    lineStyle: { width: 1.35, color: candle.up, type: 'dashed', opacity: 0.72 },
    itemStyle: { color: candle.up },
    connectNulls: false,
  })

  series.push({
    name: portfolio.netLabel,
    type: 'line',
    ...(showDrawdown ? { xAxisIndex: 0, yAxisIndex: 0 } : {}),
    data: portfolio.netEquity,
    showSymbol: false,
    lineStyle: { width: 2.0, color: eqColor },
    itemStyle: { color: eqColor },
    areaStyle: mode === 'ts' ? { color: eqColor, opacity: 0.09 } : undefined,
    connectNulls: false,
  })

  const legendNames = series.map((s) => String(s.name))

  if (showDrawdown) {
    const drawdowns = computeDrawdownPct(portfolio.netEquity)
    series.push({
      name: drawdownLabel,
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
      connectNulls: false,
    })
  }

  const tooltipFormatter = (raw: unknown) =>
    buildAxisTooltip(
      dark,
      raw,
      (name, value) => (name === drawdownLabel ? fmtPct(value) : fmtNum(value, 3)),
      (name) => (name === portfolio.netLabel ? 0 : name === portfolio.grossLabel ? 1 : name === drawdownLabel ? 99 : 2),
    )

  if (!showDrawdown) {
    return {
      ...base,
      legend: {
        ...base.legend,
        top: 2,
        data: legendNames,
      },
      grid: { left: 54, right: 18, top: 34, bottom: 44 },
      tooltip: {
        ...base.tooltip,
        trigger: 'axis',
        axisPointer: { type: 'line' },
        formatter: tooltipFormatter,
      },
      xAxis: categoryAxis(dark, dates, {
        axisLabel: { margin: 6, alignMinLabel: 'left', alignMaxLabel: 'right', hideOverlap: true },
      }),
      yAxis: valueAxis(dark, {
        scale: true,
        axisLabel: { formatter: (v: number) => v.toFixed(2) },
      }),
      dataZoom: [
        { type: 'inside' },
        { type: 'slider', ...sliderZoomStyle(dark) },
      ],
      series: series as EChartsOption['series'],
    }
  }

  return {
    ...base,
    legend: {
      ...base.legend,
      top: 2,
      data: legendNames,
    },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: 54, right: 18, top: 34, height: '42%', containLabel: false },
      { left: 54, right: 18, top: '62%', height: '20%', containLabel: false },
    ],
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      axisPointer: { type: 'line' },
      formatter: tooltipFormatter,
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
        axisLabel: { formatter: (v: number) => v.toFixed(2) },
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
    series: series as EChartsOption['series'],
  }
}

export function quantileBarOption(
  dark: boolean,
  quantiles: FactorQuantileRow[],
  label: string,
): EChartsOption {
  const base = baseOption(dark)
  const { candle } = chartTokens(dark)
  const names = quantiles.map((q) => q.label)
  const values = quantiles.map((q) => {
    const raw = q.metrics?.annualized_return
    return typeof raw === 'number' && Number.isFinite(raw) ? Number(raw.toFixed(2)) : null
  })
  return {
    ...base,
    legend: { show: false },
    grid: { left: 54, right: 16, top: 18, bottom: 28 },
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (raw: unknown) => buildAxisTooltip(dark, raw, (_n, v) => fmtPct(v)),
    },
    xAxis: categoryAxis(dark, names, { boundaryGap: true }),
    yAxis: valueAxis(dark, { axisLabel: { formatter: '{value}%' } }),
    series: [
      {
        name: label,
        type: 'bar',
        barMaxWidth: 34,
        data: values.map((v) => ({
          value: v,
          itemStyle: { color: (v ?? 0) >= 0 ? candle.up : candle.down, borderRadius: [3, 3, 0, 0] },
        })),
      },
    ],
  }
}

export function icSeriesOption(
  dark: boolean,
  ic: { dates: string[]; rank_ic: (number | null)[]; rolling_ic: (number | null)[]; cum_rank_ic: (number | null)[] },
  labels: { daily: string; rolling: string; cumulative: string },
): EChartsOption {
  const base = baseOption(dark)
  const { candle, categorical } = chartTokens(dark)
  const cumColor = categorical[0]
  const rollColor = categorical[1]
  return {
    ...base,
    legend: {
      ...base.legend,
      top: 2,
      data: [labels.daily, labels.rolling, labels.cumulative],
    },
    grid: { left: 54, right: 52, top: 34, bottom: 44 },
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      axisPointer: { type: 'line' },
      formatter: (raw: unknown) =>
        buildAxisTooltip(dark, raw, (name, v) => (name === labels.cumulative ? fmtNum(v, 3) : fmtNum(v, 4))),
    },
    xAxis: categoryAxis(dark, ic.dates, {
      axisLabel: { margin: 6, alignMinLabel: 'left', alignMaxLabel: 'right', hideOverlap: true },
    }),
    yAxis: [
      valueAxis(dark, {
        scale: true,
        axisLabel: { formatter: (v: number) => v.toFixed(2) },
      }),
      valueAxis(dark, {
        scale: true,
        splitLine: { show: false },
        axisLabel: { formatter: (v: number) => v.toFixed(1) },
      }),
    ],
    dataZoom: [
      { type: 'inside' },
      { type: 'slider', ...sliderZoomStyle(dark) },
    ],
    series: [
      {
        name: labels.daily,
        type: 'bar',
        yAxisIndex: 0,
        barMaxWidth: 4,
        data: ic.rank_ic.map((v) => ({
          value: v,
          itemStyle: { color: (v ?? 0) >= 0 ? candle.up : candle.down, opacity: 0.42 },
        })),
      },
      {
        name: labels.rolling,
        type: 'line',
        yAxisIndex: 0,
        showSymbol: false,
        lineStyle: { width: 1.5, color: rollColor },
        itemStyle: { color: rollColor },
        data: ic.rolling_ic,
        connectNulls: false,
      },
      {
        name: labels.cumulative,
        type: 'line',
        yAxisIndex: 1,
        showSymbol: false,
        lineStyle: { width: 2, color: cumColor },
        itemStyle: { color: cumColor },
        data: ic.cum_rank_ic,
        connectNulls: false,
      },
    ],
  }
}

export function decayBarOption(
  dark: boolean,
  decay: FactorDecayRow[],
  labels: { rankIc: string; sharpe: string },
): EChartsOption {
  const base = baseOption(dark)
  const { categorical } = chartTokens(dark)
  const horizons = decay.map((d) => `${d.horizon}d`)
  return {
    ...base,
    legend: { ...base.legend, top: 2, data: [labels.rankIc, labels.sharpe] },
    grid: { left: 52, right: 48, top: 34, bottom: 28 },
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (raw: unknown) =>
        buildAxisTooltip(dark, raw, (name, v) => (name === labels.rankIc ? fmtNum(v, 4) : fmtNum(v, 3))),
    },
    xAxis: categoryAxis(dark, horizons, { boundaryGap: true }),
    yAxis: [
      valueAxis(dark, {
        scale: true,
        axisLabel: { formatter: (v: number) => v.toFixed(3) },
      }),
      valueAxis(dark, {
        scale: true,
        splitLine: { show: false },
        axisLabel: { formatter: (v: number) => v.toFixed(2) },
      }),
    ],
    series: [
      {
        name: labels.rankIc,
        type: 'bar',
        yAxisIndex: 0,
        barMaxWidth: 26,
        itemStyle: { color: categorical[0], borderRadius: [3, 3, 0, 0] },
        data: decay.map((d) => (d.rank_ic_mean !== null ? Number(d.rank_ic_mean.toFixed(4)) : null)),
      },
      {
        name: labels.sharpe,
        type: 'line',
        yAxisIndex: 1,
        symbolSize: 7,
        lineStyle: { width: 2, color: categorical[2] },
        itemStyle: { color: categorical[2] },
        data: decay.map((d) => (d.ls_sharpe !== null ? Number(d.ls_sharpe.toFixed(3)) : null)),
      },
    ],
  }
}

export function correlationHeatmapOption(
  dark: boolean,
  keys: string[],
  matrix: (number | null)[][],
): EChartsOption {
  const base = baseOption(dark)
  const { ink, surface } = chartTokens(dark)
  const data: Array<{ value: [number, number, number]; label: { color: string } }> = []
  for (let i = 0; i < keys.length; i++) {
    for (let j = 0; j < keys.length; j++) {
      const v = matrix[i]?.[j]
      if (typeof v === 'number' && Number.isFinite(v)) {
        const rounded = Number(v.toFixed(3))
        data.push({
          value: [j, i, rounded],
          label: { color: Math.abs(rounded) >= 0.6 ? '#ffffff' : ink.primary },
        })
      }
    }
  }
  return {
    ...base,
    legend: { show: false },
    grid: { left: 112, right: 56, top: 14, bottom: 56 },
    tooltip: {
      ...base.tooltip,
      position: 'top',
      formatter: (raw: unknown) => {
        const p = raw as { value?: [number, number, number] }
        if (!p.value) return ''
        const [x, y, v] = p.value
        return `${escapeHtml(keys[y] ?? '')} × ${escapeHtml(keys[x] ?? '')}: <strong style="font-variant-numeric:tabular-nums">${v.toFixed(3)}</strong>`
      },
    },
    xAxis: {
      type: 'category',
      data: keys,
      axisLabel: { color: ink.secondary, fontSize: 11, rotate: keys.length > 4 ? 25 : 0 },
      splitArea: { show: true },
    },
    yAxis: {
      type: 'category',
      data: keys,
      axisLabel: { color: ink.secondary, fontSize: 11 },
      splitArea: { show: true },
    },
    visualMap: {
      min: -1,
      max: 1,
      calculable: false,
      orient: 'vertical',
      right: 4,
      top: 'center',
      itemHeight: 120,
      itemWidth: 10,
      textStyle: { color: ink.secondary, fontSize: 10 },
      inRange: {
        color: dark
          ? ['#2563eb', '#1e3a5f', '#262626', '#7f1d1d', '#dc2626']
          : ['#2563eb', '#93c5fd', '#f4f4f5', '#fca5a5', '#dc2626'],
      },
    },
    series: [
      {
        type: 'heatmap',
        data,
        label: {
          show: true,
          fontSize: 11,
          formatter: (raw: unknown) => {
            const p = raw as { value?: [number, number, number] }
            return p.value ? p.value[2].toFixed(2) : ''
          },
        },
        itemStyle: { borderColor: surface, borderWidth: 1.5 },
      },
    ],
  }
}
