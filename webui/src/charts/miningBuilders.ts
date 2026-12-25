import type { EChartsOption } from 'echarts'
import type { MineCandidate, MineEvolutionPoint, MineSplitSummary } from '../api/types'
import { nearestCategory } from './align'
import { baseOption, categoryAxis, chartTokens, escapeHtml, sliderZoomStyle, valueAxis } from './theme'

const fmtNum = (v: unknown, digits = 3) => (typeof v === 'number' && Number.isFinite(v) ? v.toFixed(digits) : '--')
const fmtPct = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? `${v.toFixed(2)}%` : '--')

export function evolutionCurveOption(
  dark: boolean,
  points: MineEvolutionPoint[],
  labels: { trainBest: string; valBest: string; valMedian: string },
): EChartsOption {
  const base = baseOption(dark)
  const { categorical } = chartTokens(dark)
  const xs = points.map((p) => p.label)

  return {
    ...base,
    legend: { ...base.legend, top: 2, data: [labels.trainBest, labels.valBest, labels.valMedian] },
    grid: { left: 48, right: 18, top: 34, bottom: 28 },
    tooltip: { ...base.tooltip, trigger: 'axis' },
    xAxis: categoryAxis(dark, xs, { axisLabel: { margin: 6, hideOverlap: true } }),
    yAxis: valueAxis(dark, { scale: true, axisLabel: { formatter: (v: number) => v.toFixed(2) } }),
    series: [
      {
        name: labels.trainBest,
        type: 'line',
        data: points.map((p) => p.train_best),
        showSymbol: points.length <= 20,
        symbolSize: 5,
        lineStyle: { width: 1.6, color: categorical[0], type: 'dashed' },
        itemStyle: { color: categorical[0] },
      },
      {
        name: labels.valBest,
        type: 'line',
        data: points.map((p) => p.val_best),
        showSymbol: points.length <= 20,
        symbolSize: 6,
        lineStyle: { width: 2.2, color: categorical[1] },
        itemStyle: { color: categorical[1] },
      },
      {
        name: labels.valMedian,
        type: 'line',
        data: points.map((p) => p.val_median),
        showSymbol: false,
        lineStyle: { width: 1.2, color: categorical[3], opacity: 0.75 },
        itemStyle: { color: categorical[3] },
      },
    ],
  }
}

export function overfitScatterOption(
  dark: boolean,
  candidates: MineCandidate[],
  yAxisMode: 'oos' | 'val',
  selectedId: string | null,
  labels: { xLabel: string; yLabel: string; passed: string; warning: string; decay: string },
): EChartsOption {
  const base = baseOption(dark)
  const { ink } = chartTokens(dark)
  const green = dark ? '#34d399' : '#059669'
  const amber = dark ? '#fbbf24' : '#d97706'
  const muted = dark ? '#94a3b8' : '#64748b'

  const pts = candidates
    .map((c) => {
      const x = c.train.rank_icir
      const y = yAxisMode === 'oos' ? c.oos.rank_icir : c.val.rank_icir
      if (typeof x !== 'number' || typeof y !== 'number' || !Number.isFinite(x) || !Number.isFinite(y)) {
        return null
      }
      const isSelected = c.id === selectedId
      const color = c.status === 'passed' ? green : c.status === 'oos_decay' ? muted : amber
      return {
        value: [x, y],
        candidateId: c.id,
        rank: c.rank,
        expr: c.expr,
        status: c.status,
        nodes: c.stats.nodes,
        symbolSize: isSelected ? 15 : Math.max(8, Math.min(14, 6 + c.stats.nodes * 0.45)),
        itemStyle: {
          color,
          opacity: isSelected ? 1 : 0.82,
          borderColor: isSelected ? ink.primary : 'transparent',
          borderWidth: isSelected ? 2 : 0,
        },
      }
    })
    .filter((p): p is NonNullable<typeof p> => p !== null)

  const allCoords = pts.flatMap((p) => p.value)
  const lo = allCoords.length ? Math.min(0, ...allCoords) - 0.05 : -0.2
  const hi = allCoords.length ? Math.max(0.2, ...allCoords) + 0.05 : 1.0

  return {
    ...base,
    grid: { left: 52, right: 20, top: 20, bottom: 38 },
    tooltip: {
      ...base.tooltip,
      trigger: 'item',
      formatter: (raw: unknown) => {
        const d = (raw as { data?: (typeof pts)[number] })?.data
        if (!d) return ''
        return (
          `<div style="font-size:12px;max-width:300px;white-space:normal">` +
          `<strong>#${d.rank}</strong> <code style="font-family:monospace">${escapeHtml(d.expr)}</code><br/>` +
          `${escapeHtml(labels.xLabel)}: <b>${fmtNum(d.value[0], 3)}</b> · ${escapeHtml(labels.yLabel)}: <b>${fmtNum(d.value[1], 3)}</b>` +
          `</div>`
        )
      },
    },
    xAxis: valueAxis(dark, {
      name: labels.xLabel,
      nameLocation: 'middle',
      nameGap: 24,
      min: Number(lo.toFixed(2)),
      max: Number(hi.toFixed(2)),
      axisLabel: { formatter: (v: number) => v.toFixed(2) },
    }),
    yAxis: valueAxis(dark, {
      name: labels.yLabel,
      nameLocation: 'middle',
      nameGap: 36,
      min: Number(lo.toFixed(2)),
      max: Number(hi.toFixed(2)),
      axisLabel: { formatter: (v: number) => v.toFixed(2) },
    }),
    series: [
      {
        type: 'line',
        silent: true,
        symbol: 'none',
        data: [
          [lo, lo],
          [hi, hi],
        ],
        lineStyle: { color: ink.axis, type: 'dashed', width: 1, opacity: 0.5 },
        tooltip: { show: false },
      },
      {
        type: 'scatter',
        data: pts,
        markLine: {
          symbol: 'none',
          silent: true,
          lineStyle: { color: ink.axis, type: 'dotted', width: 1, opacity: 0.5 },
          label: { show: false },
          data: [{ yAxis: 0 }, { xAxis: 0 }],
        },
      },
    ],
  }
}

export function threePhaseEquityOption(
  dark: boolean,
  dates: string[],
  equity: (number | null)[],
  splits: MineSplitSummary | null | undefined,
  label: string,
  opts: { compact?: boolean } = {},
): EChartsOption {
  const base = baseOption(dark)
  const { categorical } = chartTokens(dark)
  const eqColor = categorical[0]
  const valColor = dark ? '#fbbf24' : '#d97706'
  const oosColor = dark ? '#34d399' : '#059669'

  const valX = splits?.val_start ? nearestCategory(dates, splits.val_start, 'ceil') : null
  const oosX = splits?.oos_start ? nearestCategory(dates, splits.oos_start, 'ceil') : null
  const lastX = dates.length > 0 ? dates[dates.length - 1] : null

  const markLines: Array<Record<string, unknown>> = []
  const markAreas: Array<[{ xAxis: string; itemStyle?: { color: string } }, { xAxis: string }]> = []

  if (valX) {
    markLines.push({
      xAxis: valX,
      lineStyle: { color: valColor, type: 'dashed', width: 1.3 },
      label: { show: true, formatter: 'Val', color: valColor, fontSize: 10, position: 'insideEndTop' },
    })
  }
  if (oosX) {
    markLines.push({
      xAxis: oosX,
      lineStyle: { color: oosColor, type: 'dashed', width: 1.4 },
      label: { show: true, formatter: 'OOS', color: oosColor, fontSize: 10, position: 'insideEndTop' },
    })
    if (lastX) {
      markAreas.push([
        { xAxis: oosX, itemStyle: { color: dark ? 'rgba(52, 211, 153, 0.08)' : 'rgba(5, 150, 105, 0.07)' } },
        { xAxis: lastX },
      ])
    }
  }
  if (valX && oosX) {
    markAreas.push([
      { xAxis: valX, itemStyle: { color: dark ? 'rgba(251, 191, 36, 0.06)' : 'rgba(217, 119, 6, 0.06)' } },
      { xAxis: oosX },
    ])
  }

  return {
    ...base,
    grid: opts.compact ? { left: 46, right: 14, top: 18, bottom: 24 } : { left: 52, right: 18, top: 24, bottom: 44 },
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      valueFormatter: (v: unknown) => fmtNum(v, 3),
    },
    xAxis: categoryAxis(dark, dates, { axisLabel: { margin: 6, hideOverlap: true } }),
    yAxis: valueAxis(dark, { scale: true, axisLabel: { formatter: (v: number) => v.toFixed(2) } }),
    dataZoom: opts.compact
      ? undefined
      : [
          { type: 'inside' },
          { type: 'slider', ...sliderZoomStyle(dark) },
        ],
    series: [
      {
        name: label,
        type: 'line',
        data: equity,
        showSymbol: false,
        lineStyle: { width: 1.9, color: eqColor },
        itemStyle: { color: eqColor },
        areaStyle: { color: eqColor, opacity: 0.08 },
        markLine: markLines.length ? { symbol: 'none', silent: true, data: markLines } : undefined,
        markArea: markAreas.length ? { silent: true, data: markAreas } : undefined,
      },
    ],
  }
}

export function candidateByYearOption(
  dark: boolean,
  byYear: MineCandidate['by_year'],
  label: string,
): EChartsOption {
  const base = baseOption(dark)
  const { candle } = chartTokens(dark)
  return {
    ...base,
    grid: { left: 46, right: 14, top: 16, bottom: 24 },
    tooltip: {
      ...base.tooltip,
      trigger: 'axis',
      valueFormatter: (v: unknown) => fmtPct(v),
    },
    xAxis: categoryAxis(dark, byYear.map((r) => String(r.year)), { axisLabel: { margin: 5 } }),
    yAxis: valueAxis(dark, { axisLabel: { formatter: (v: number) => `${v.toFixed(0)}%` } }),
    series: [
      {
        name: label,
        type: 'bar',
        barMaxWidth: 22,
        data: byYear.map((r) => ({
          value: r.ann_return,
          itemStyle: { color: (r.ann_return ?? 0) >= 0 ? candle.up : candle.down },
        })),
      },
    ],
  }
}

export function crossCorrHeatmapOption(
  dark: boolean,
  rowKeys: string[],
  colKeys: string[],
  matrix: (number | null)[][],
): EChartsOption {
  const base = baseOption(dark)
  const { ink } = chartTokens(dark)
  const data: Array<[number, number, number]> = []
  for (let i = 0; i < rowKeys.length; i += 1) {
    for (let j = 0; j < colKeys.length; j += 1) {
      const val = matrix[i]?.[j]
      if (typeof val === 'number' && Number.isFinite(val)) {
        data.push([j, i, Number(val.toFixed(2))])
      }
    }
  }
  return {
    ...base,
    grid: { left: 56, right: 20, top: 12, bottom: 54 },
    tooltip: {
      ...base.tooltip,
      position: 'top',
      formatter: (raw: unknown) => {
        const v = (raw as { value?: [number, number, number] })?.value
        if (!v) return ''
        return `${escapeHtml(rowKeys[v[1]] ?? '')} vs ${escapeHtml(colKeys[v[0]] ?? '')}: <b>${v[2].toFixed(2)}</b>`
      },
    },
    xAxis: {
      type: 'category',
      data: colKeys,
      axisLabel: { color: ink.secondary, fontSize: 10, rotate: colKeys.length > 6 ? 30 : 0 },
      splitArea: { show: true },
    },
    yAxis: {
      type: 'category',
      data: rowKeys,
      axisLabel: { color: ink.secondary, fontSize: 10 },
      splitArea: { show: true },
    },
    visualMap: {
      min: -1,
      max: 1,
      calculable: false,
      show: false,
      inRange: {
        color: dark
          ? ['#3b82f6', '#1e293b', '#ef4444']
          : ['#2563eb', '#f8fafc', '#dc2626'],
      },
    },
    series: [
      {
        type: 'heatmap',
        data,
        label: {
          show: rowKeys.length <= 12 && colKeys.length <= 12,
          fontSize: 9.5,
          color: ink.primary,
        },
      },
    ],
  }
}
