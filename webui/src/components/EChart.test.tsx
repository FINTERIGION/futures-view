import { act, render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { applyThemeMode } from '../theme/themeMode'
import { EChart } from './EChart'

const mockChart = {
  setOption: vi.fn(),
  dispatchAction: vi.fn(),
  resize: vi.fn(),
  dispose: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getOption: vi.fn(() => ({ dataZoom: [{ start: 20, end: 80 }] })),
}

const initMock = vi.fn(() => mockChart)

vi.mock('echarts/core', () => ({
  use: vi.fn(),
  init: () => initMock(),
}))

class MockResizeObserver {
  observe = vi.fn()
  disconnect = vi.fn()
}

beforeEach(() => {
  initMock.mockClear()
  mockChart.setOption.mockClear()
  mockChart.dispatchAction.mockClear()
  mockChart.dispose.mockClear()
  vi.stubGlobal('ResizeObserver', MockResizeObserver)
})

afterEach(() => {
  delete document.documentElement.dataset.theme
})

describe('EChart theme transitions', () => {
  it('reuses the ECharts instance across theme toggles and disables animation on theme repaint', async () => {
    const lightOpt = { xAxis: { data: ['2024-01-02', '2024-01-03'] }, series: [] }
    const darkOpt = { xAxis: { data: ['2024-01-02', '2024-01-03'] }, series: [], backgroundColor: 'transparent' }

    const { rerender, unmount } = render(<EChart option={lightOpt} preserveDataZoom />)
    expect(initMock).toHaveBeenCalledTimes(1)
    expect(mockChart.dispose).not.toHaveBeenCalled()
    expect(mockChart.setOption).toHaveBeenLastCalledWith(lightOpt, { notMerge: true })

    act(() => {
      applyThemeMode('dark')
    })
    rerender(<EChart option={darkOpt} preserveDataZoom />)

    await waitFor(() => {
      expect(mockChart.setOption).toHaveBeenLastCalledWith(
        { ...darkOpt, animation: false },
        { notMerge: true },
      )
    })
    expect(initMock).toHaveBeenCalledTimes(1)
    expect(mockChart.dispose).not.toHaveBeenCalled()

    unmount()
    expect(mockChart.dispose).toHaveBeenCalledTimes(1)
  })
})
