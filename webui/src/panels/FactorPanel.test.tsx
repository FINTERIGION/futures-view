import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { factorsApi, runsApi } from '../api/endpoints'
import type { FactorInfo, FactorReport, RunDetail } from '../api/types'
import { renderWorkspace } from '../test/utils'
import { FactorPanel } from './FactorPanel'
import { FactorResults } from './FactorResults'

vi.mock('../components/EChart', () => ({
  EChart: ({ height }: { height?: number | string }) => <div data-testid="mock-echart" data-height={height} />,
}))

const mockCatalog: FactorInfo[] = [
  {
    key: 'vol_adj_momentum',
    label: 'Vol-Adj Momentum',
    category: 'momentum',
    mode: 'both' as const,
    direction: 1,
    class_name: 'VolAdjMomentumFactor',
    module: 'factors.vol_adj_momentum',
    file: '',
    docstring: '',
    params: { lookback: 60 },
    space: { lookback: { kind: 'int' as const, low: 10, high: 300, step: 1, log: false } },
    space_error: null,
    recommended_symbols: [],
    errors: [],
  },
  {
    key: 'term_structure_carry',
    label: 'Term-Structure Carry',
    category: 'carry',
    mode: 'both' as const,
    direction: 1,
    class_name: 'TermStructureCarryFactor',
    module: 'factors.term_structure_carry',
    file: '',
    docstring: '',
    params: { smooth: 5 },
    space: { smooth: { kind: 'int' as const, low: 1, high: 60, step: 1, log: false } },
    space_error: null,
    recommended_symbols: [],
    errors: [],
  },
  {
    key: 'vol_compression',
    label: 'Vol Compression',
    category: 'volatility',
    mode: 'cs' as const,
    direction: 1,
    class_name: 'VolCompressionFactor',
    module: 'factors.vol_compression',
    file: '',
    docstring: '',
    params: { fast: 10, slow: 60 },
    space: {
      fast: { kind: 'int' as const, low: 5, high: 40, step: 1, log: false },
      slow: { kind: 'int' as const, low: 20, high: 180, step: 1, log: false },
    },
    space_error: null,
    recommended_symbols: [],
    errors: [],
  },
]

describe('FactorPanel', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.restoreAllMocks()
  })

  it('loads catalog, adds a second factor, and submits composite evaluation', async () => {
    localStorage.setItem('ft.universe', JSON.stringify(['SA', 'FG']))
    vi.spyOn(factorsApi, 'list').mockResolvedValue(mockCatalog)
    const evalSpy = vi.spyOn(factorsApi, 'evaluate').mockResolvedValue({ job_id: 'j1', run_id: 'r1' })
    vi.spyOn(runsApi, 'get').mockResolvedValue({
      id: 'r1',
      kind: 'factor',
      created_at: 1700000000,
      strategy: 'vol_adj_momentum+term_structure_carry',
      symbols: ['SA', 'FG'],
      start: '2020-01-01',
      end: '2026-12-31',
      cash: null,
      slippage: null,
      status: 'done',
      params: {},
      metrics: {},
      error: null,
      equity_records: [],
      trade_logs: [],
      deferred: {},
      symbols_with_price: [],
      factor_report: null,
      symbols_with_factor: [],
    })

    renderWorkspace(<FactorPanel />)

    const addBtn = screen.getByRole('button', { name: /add|添加/i })
    await waitFor(() => {
      expect(addBtn).not.toBeDisabled()
    })

    // Add second factor -> composite combine selector appears
    fireEvent.click(addBtn)

    await waitFor(() => {
      expect(screen.getAllByLabelText(/^(weight|权重)$/i).length).toBe(2)
    })

    const runBtn = screen.getByRole('button', { name: /evaluate factor|运行因子分析/i })
    fireEvent.click(runBtn)

    await waitFor(() => {
      expect(evalSpy).toHaveBeenCalledTimes(1)
    })
    expect(evalSpy.mock.calls[0][0].factors.length).toBe(2)
    // Shared date range & factor draft rows persist to localStorage across tab switches
    expect(JSON.parse(localStorage.getItem('ft.factorRows') ?? '[]')).toHaveLength(2)
    expect(localStorage.getItem('ft.start')).not.toBeNull()
  })

  it('guards CS 1-symbol runs, prevents hidden-weight lockout, enforces mode/preprocess compatibility, and preserves duplicate-key prefill params', async () => {
    vi.spyOn(factorsApi, 'list').mockResolvedValue(mockCatalog)

    // 1. CS mode with only 1 symbol in universe must disable run & show warning banner
    const { unmount } = renderWorkspace(<FactorPanel />)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /evaluate factor|运行因子分析/i })).toBeDisabled()
    })
    expect(screen.getByText(/at least 2 symbols|至少需要选择 2 个品种/i)).toBeInTheDocument()
    unmount()

    // 2. Hidden weight lockout fix: set row 1 weight to "0", delete row 2 -> weight resets to "1" and run works
    localStorage.clear()
    localStorage.setItem('ft.universe', JSON.stringify(['SA', 'FG']))
    const { unmount: unmount2 } = renderWorkspace(<FactorPanel />)
    const addBtn = screen.getByRole('button', { name: /add|添加/i })
    await waitFor(() => expect(addBtn).not.toBeDisabled())
    fireEvent.click(addBtn)
    const weightInputs = await screen.findAllByLabelText(/^(weight|权重)$/i)
    fireEvent.change(weightInputs[0], { target: { value: '0' } })
    const deleteBtns = screen.getAllByRole('button', { name: /delete|删除/i })
    fireEvent.click(deleteBtns[1])
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /evaluate factor|运行因子分析/i })).not.toBeDisabled()
    })
    expect(JSON.parse(localStorage.getItem('ft.factorRows') ?? '[]')[0].weight).toBe('1')
    unmount2()

    // 3. Mode incompatibility: CS-only factor (vol_compression) disables run in TS mode;
    //    switching CS (preprocess='rank') -> TS resets preprocess to 'auto'.
    localStorage.clear()
    localStorage.setItem('ft.universe', JSON.stringify(['SA', 'FG']))
    localStorage.setItem('ft.factorPreprocess', JSON.stringify('rank'))
    const { unmount: unmount3 } = renderWorkspace(
      <FactorPanel prefill={{ factors: [{ key: 'vol_compression', weight: 1, params: {} }], mode: 'cs' }} />,
    )
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /evaluate factor|运行因子分析/i })).not.toBeDisabled()
    })
    fireEvent.click(screen.getByRole('button', { name: /time-series|时序/i }))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /evaluate factor|运行因子分析/i })).toBeDisabled()
    })
    expect(screen.getByText(/only supports cs|仅支持 cs/i)).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('ft.factorPreprocess') ?? '""')).toBe('auto')
    unmount3()

    // 4. Duplicate factor keys with distinct params in prefill must not overwrite row 2 with row 1's params
    localStorage.clear()
    localStorage.setItem('ft.universe', JSON.stringify(['SA', 'FG']))
    const evalSpy = vi.spyOn(factorsApi, 'evaluate').mockResolvedValue({ job_id: 'j3', run_id: 'r3' })
    renderWorkspace(
      <FactorPanel
        prefill={{
          factors: [
            { key: 'vol_adj_momentum', weight: 1, params: { lookback: 20 } },
            { key: 'vol_adj_momentum', weight: 1, params: {} },
          ],
          mode: 'cs',
        }}
      />,
    )
    const runBtn = screen.getByRole('button', { name: /evaluate factor|运行因子分析/i })
    await waitFor(() => expect(runBtn).not.toBeDisabled())
    fireEvent.click(runBtn)
    await waitFor(() => expect(evalSpy).toHaveBeenCalledTimes(1))
    expect(evalSpy.mock.calls[0][0].factors[0].params).toEqual({ lookback: 20 })
    expect(evalSpy.mock.calls[0][0].factors[1].params).toEqual({ lookback: 60 })
  })

  it('renders unified KPI stack, primary chart switcher with drawdown toggle, and symbol chart actions', () => {
    const report: FactorReport = {
      mode: 'cs',
      preprocess: 'auto',
      combine_method: 'weighted',
      rebalance_days: 5,
      weighting: 'inv_vol',
      vol_window: 20,
      cost_bps: 2,
      buffer: 0,
      factors: [{ key: 'vol_adj_momentum', label: 'Vol-Adj Momentum', weight: 1, params: { lookback: 60 } }],
      summary: {
        primary_horizon: 5,
        rank_ic_mean: 0.045,
        rank_icir: 0.42,
        nw_tstat: 2.35,
        rank_ic_win_rate: 58.2,
        ls_ann_return: 12.4,
        ls_gross_ann_return: 14.1,
        ls_sharpe: 1.15,
        ls_max_drawdown: -8.3,
        ls_calmar: 1.49,
        monotonicity: 0.9,
        ann_turnover: 6.2,
        avg_coverage: 18,
      },
      quantiles: [
        { quantile: 1, label: 'Q1', metrics: { annualized_return: -4.2 }, equity: [1, 0.99] },
        { quantile: 5, label: 'Q5', metrics: { annualized_return: 8.1 }, equity: [1, 1.03] },
      ],
      portfolio: {
        dates: ['2024-01-02', '2024-01-03'],
        gross_equity: [1, 1.02],
        net_equity: [1, 1.015],
        gross_metrics: {},
        net_metrics: {},
      },
      ic_series: { dates: ['2024-01-02', '2024-01-03'], rank_ic: [0.04, 0.05], rolling_ic: [0.04, 0.045], cum_rank_ic: [0.04, 0.09] },
      coverage_series: [18, 18],
      decay: [{ horizon: 5, rank_ic_mean: 0.045, rank_icir: 0.42, nw_tstat: 2.35, ls_ann_return: 12.4, ls_sharpe: 1.15 }],
      autocorr: { lag_1: 0.92, lag_5: 0.78 },
      by_year: [
        {
          year: 2024,
          n_bars: 242,
          rank_ic_mean: 0.045,
          rank_icir: 0.42,
          total_return: 12.4,
          ann_return: 12.4,
          sharpe_ratio: 1.15,
          max_drawdown: -8.3,
          avg_coverage: 18,
        },
      ],
      by_symbol: [{ symbol: 'SA', coverage_pct: 99, long_pct: 22, short_pct: 18, pnl_contrib_pct: 3.1, ts_rank_ic: 0.03 }],
      component_stats: [],
      corr_matrix: null,
      library_corr: [{ key: 'ewmac', label: 'EWMAC', category: 'momentum', signal_corr: 0.32, ic_corr: 0.28, redundant: false }],
    }
    const run: RunDetail = {
      id: 'f1',
      kind: 'factor',
      created_at: 1700000000,
      strategy: 'vol_adj_momentum',
      symbols: Array.from({ length: 22 }, (_, i) => `S${i + 1}`),
      start: '2024-01-02',
      end: '2024-01-03',
      cash: null,
      slippage: null,
      status: 'done',
      params: {},
      metrics: {},
      error: null,
      equity_records: [],
      trade_logs: [],
      deferred: {},
      symbols_with_price: [],
      factor_report: report,
      symbols_with_factor: ['SA'],
    }

    renderWorkspace(<FactorResults run={run} report={report} onSendToBacktest={vi.fn()} />)

    // KPI flags & localized gross return are rendered
    expect(screen.getByText('0.920')).toBeInTheDocument()
    expect(screen.getByText(/no redundancy|无冗余/i)).toBeInTheDocument()

    // Symbol pills collapse past 18 with +4 expander
    expect(screen.getByRole('button', { name: '+4' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '+4' }))
    expect(screen.getByRole('button', { name: 'S22' })).toBeInTheDocument()

    // Primary chart drawdown toggle works
    const ddBtn = screen.getByRole('button', { name: /drawdown|回撤/i })
    expect(ddBtn).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(ddBtn)
    expect(ddBtn).toHaveAttribute('aria-pressed', 'false')

    // Switching primary chart to IC hides drawdown button
    fireEvent.click(screen.getByRole('button', { name: /^RankIC$|^IC 曲线$/i }))
    expect(screen.queryByRole('button', { name: /drawdown|回撤/i })).toBeNull()

    // By Symbol tab renders View chart button matching Backtest ResultTables
    fireEvent.click(screen.getByRole('tab', { name: /by symbol|分品种/i }))
    expect(screen.getByRole('button', { name: /view chart|查看图表/i })).toBeInTheDocument()
  })

  it('shows TS neutral deadzone input, submits ts_threshold, and renders TS active position stats', async () => {
    vi.spyOn(factorsApi, 'list').mockResolvedValue(mockCatalog)
    const evalSpy = vi.spyOn(factorsApi, 'evaluate').mockResolvedValue({ job_id: 'j2', run_id: 'r2' })
    vi.spyOn(runsApi, 'get').mockResolvedValue({
      id: 'r2',
      kind: 'factor',
      created_at: 1700000000,
      strategy: 'vol_adj_momentum',
      symbols: ['SA'],
      start: '2020-01-01',
      end: '2026-12-31',
      cash: null,
      slippage: null,
      status: 'done',
      params: {},
      metrics: {},
      error: null,
      equity_records: [],
      trade_logs: [],
      deferred: {},
      symbols_with_price: [],
      factor_report: null,
      symbols_with_factor: [],
    })

    renderWorkspace(<FactorPanel />)
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /time-series|时序/i })).toBeInTheDocument()
    })

    // Hidden in CS mode, shown once switched to TS mode
    expect(screen.queryByLabelText(/neutral deadzone|中性空仓阈值/i)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /time-series|时序/i }))

    const threshInput = screen.getByLabelText(/neutral deadzone|中性空仓阈值/i)
    fireEvent.change(threshInput, { target: { value: '0.5' } })

    const runBtn = screen.getByRole('button', { name: /evaluate factor|运行因子分析/i })
    fireEvent.click(runBtn)
    await waitFor(() => {
      expect(evalSpy).toHaveBeenCalledTimes(1)
    })
    expect(evalSpy.mock.calls[0][0].mode).toBe('ts')
    expect(evalSpy.mock.calls[0][0].ts_threshold).toBe(0.5)

    // TS FactorResults displays active_pct, deadzone flag, and symbol Active % column
    const tsReport: FactorReport = {
      mode: 'ts',
      preprocess: 'forecast',
      combine_method: 'weighted',
      rebalance_days: 5,
      weighting: 'inv_vol',
      vol_window: 20,
      cost_bps: 2,
      buffer: 0,
      ts_threshold: 0.5,
      factors: [{ key: 'vol_adj_momentum', label: 'Vol-Adj Momentum', weight: 1, params: { lookback: 60 } }],
      summary: {
        primary_horizon: 5,
        ts_threshold: 0.5,
        rank_ic_mean: 0.06,
        rank_icir: 0.5,
        nw_tstat: 2.1,
        pos_ic_symbol_pct: 80,
        ls_ann_return: 9.5,
        ls_gross_ann_return: 10.4,
        ls_sharpe: 1.05,
        ls_max_drawdown: -6.2,
        ls_calmar: 1.53,
        monotonicity: 0.8,
        ann_turnover: 3.1,
        active_pct: 42.5,
        long_pct: 22.0,
        short_pct: 20.5,
        flat_pct: 57.5,
        avg_coverage: 6,
      },
      quantiles: [
        { quantile: 1, label: 'Q1', metrics: { annualized_return: -3.0 }, equity: [1, 0.99] },
        { quantile: 3, label: 'Q3', metrics: { annualized_return: 7.0 }, equity: [1, 1.02] },
      ],
      portfolio: {
        dates: ['2024-01-02', '2024-01-03'],
        gross_equity: [1, 1.01],
        net_equity: [1, 1.008],
        gross_metrics: {},
        net_metrics: {},
      },
      ic_series: { dates: ['2024-01-02', '2024-01-03'], rank_ic: [0.05, null], rolling_ic: [null, null], cum_rank_ic: [0.05, 0.05] },
      coverage_series: [6, 6],
      decay: [{ horizon: 5, rank_ic_mean: 0.06, rank_icir: 0.5, nw_tstat: 2.1, ls_ann_return: 9.5, ls_sharpe: 1.05 }],
      autocorr: { lag_1: 0.85 },
      by_year: [],
      by_symbol: [
        {
          symbol: 'SA',
          coverage_pct: 99,
          active_pct: 42.5,
          long_pct: 22.0,
          short_pct: 20.5,
          flat_pct: 57.5,
          ts_rank_ic: 0.06,
          nw_tstat: 2.1,
          ann_return: 9.5,
          sharpe_ratio: 1.05,
          max_drawdown: -6.2,
        },
      ],
      component_stats: [],
      corr_matrix: null,
      library_corr: null,
    }
    const tsRun: RunDetail = {
      id: 'f-ts',
      kind: 'factor',
      created_at: 1700000000,
      strategy: 'vol_adj_momentum',
      symbols: ['SA'],
      start: '2024-01-02',
      end: '2024-01-03',
      cash: null,
      slippage: null,
      status: 'done',
      params: {},
      metrics: {},
      error: null,
      equity_records: [],
      trade_logs: [],
      deferred: {},
      symbols_with_price: [],
      factor_report: tsReport,
      symbols_with_factor: ['SA'],
    }
    renderWorkspace(<FactorResults run={tsRun} report={tsReport} onSendToBacktest={vi.fn()} />)
    expect(screen.getByText('42.5%')).toBeInTheDocument()
    expect(screen.getByText('±0.5')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: /by symbol|分品种/i }))
    expect(screen.getByText(/active %|持仓占比/i)).toBeInTheDocument()
  })
})
