// Validated categorical/status palette kept as plain hex/rgba literals because
// ECharts renders to canvas and cannot read CSS custom properties directly.
// Surface and ink colors match the light & dark graphite tokens in index.css.

export const CATEGORICAL_LIGHT = [
  '#2563eb', // 1 blue
  '#ea580c', // 2 orange
  '#0d9488', // 3 teal
  '#d97706', // 4 amber
  '#db2777', // 5 pink
  '#16a34a', // 6 green
  '#7c3aed', // 7 violet
  '#dc2626', // 8 red
]

export const CATEGORICAL_DARK = [
  '#60a5fa',
  '#fb923c',
  '#2dd4bf',
  '#fbbf24',
  '#f472b6',
  '#4ade80',
  '#a78bfa',
  '#f87171',
]

export const STATUS = {
  good: '#0d9448',
  warning: '#d97706',
  serious: '#ea580c',
  critical: '#dc2626',
}

// Chinese-market candlestick convention: red = price rose, green = price fell.
// Values match `--up` / `--down` in index.css per theme.
export const CANDLE = {
  up: '#e14948',
  down: '#12a572',
}

export const CANDLE_DARK = {
  up: '#ef5b5b',
  down: '#1db584',
}

export const CHART_SURFACE = { light: '#ffffff', dark: '#181818' }
export const INK = {
  light: {
    primary: '#141414',
    secondary: '#595959',
    muted: '#7a7a7a',
    grid: 'rgba(0, 0, 0, 0.06)',
    axis: 'rgba(0, 0, 0, 0.16)',
  },
  dark: {
    primary: '#ededed',
    secondary: '#a1a1a1',
    muted: '#7c7c7c',
    grid: 'rgba(255, 255, 255, 0.055)',
    axis: 'rgba(255, 255, 255, 0.14)',
  },
}
