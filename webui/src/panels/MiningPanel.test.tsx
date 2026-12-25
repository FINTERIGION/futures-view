import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { miningApi, runsApi } from '../api/endpoints'
import type { MineReport, MiningMeta, RunDetail } from '../api/types'
import { useWorkspace } from '../shell/workspaceStore'
import { renderWorkspace } from '../test/utils'
import { MiningPanel } from './MiningPanel'

vi.mock('../components/EChart', () => ({
  EChart: ({ height }: { height?: number | string }) => <div data-testid="mock-echart" data-height={height} />,
}))

const mockMeta: MiningMeta = {
  feature_groups: [
    { key: 'ohlc', label_zh: '基础量价', label_en: 'Price & OHLC', features: [{ name: 'close', label_zh: '收盘', label_en: 'Close', desc_zh: '', desc_en: '' }] },
    { key: 'flow', label_zh: '量仓资金流', label_en: 'Flow', features: [{ name: 'oi', label_zh: '持仓', label_en: 'OI', desc_zh: '', desc_en: '' }] },
    { key: 'term_structure', label_zh: '期限结构', label_en: 'Term Structure', features: [{ name: 'carry', label_zh: '展期', label_en: 'Carry', desc_zh: '', desc_en: '' }] },
  ],
  op_groups: [
    { key: 'trend', label_zh: '趋势', label_en: 'Trend', cs_only: false, ops: [{ name: 'ts_returns', label_zh: '收益', label_en: 'Ret', signature: 'ts_returns(x, w)', arg_types: ['panel', 'window'], min_window: 1, max_window: 252, cs_only: false, infix: null }] },
    { key: 'cross_section', label_zh: '截面', label_en: 'CS', cs_only: true, ops: [{ name: 'cs_rank', label_zh: '排序', label_en: 'Rank', signature: 'cs_rank(x)', arg_types: ['panel'], min_window: 2, max_window: 252, cs_only: true, infix: null }] },
    { key: 'math', label_zh: '算术', label_en: 'Math', cs_only: false, ops: [] },
  ],
  default_windows: [5, 10, 20],
  window_presets: { short: [3, 5, 10] },
  protected_keys: ['ewmac'],
}

const mockReport: MineReport = {
  mode: 'cs',
  method: 'hybrid',
  horizon: 5,
  rebalance_days: 5,
  preprocess: 'auto',
  cost_bps: 2,
  ts_threshold: 0,
  objective: 'icir',
  max_corr: 0.7,
  splits: {
    split_mode: 'holdout',
    embargo: 6,
    n_bars: 100,
    train_bars: 54,
    val_bars: 18,
    oos_bars: 16,
    train_start: '2024-01-02',
    train_end: '2024-03-20',
    val_start: '2024-03-28',
    val_end: '2024-04-22',
    oos_start: '2024-04-30',
    oos_end: '2024-05-24',
    folds: [],
  },
  summary: {
    candidates_count: 1,
    passed_count: 1,
    fdr_passed_count: 1,
    evaluated_unique: 42,
    cache_hit_rate: 66,
    elapsed_sec: 1.2,
    best_oos_icir: 0.55,
    pool_oos_sharpe: 1.4,
    avg_oos_retention: 0.82,
    early_stopped: false,
  },
  evolution: [
    { gen: 0, label: 'Templates', evaluated: 20, cache_hit_rate: 40, train_best: 0.6, val_best: 0.5, val_median: 0.25 },
    { gen: 1, label: 'Gen 1', evaluated: 42, cache_hit_rate: 66, train_best: 0.72, val_best: 0.61, val_median: 0.35 },
  ],
  candidates: [
    {
      id: 'c1',
      rank: 1,
      expr: 'cs_rank(ts_zscore(carry, 20))',
      direction: 1,
      source: 'gp',
      status: 'passed',
      explanation_zh: '对20日展期收益做截面排序',
      explanation_en: 'cross-sectional rank of 20d z-score of Carry',
      ast: { kind: 'op', op: 'cs_rank', args: [{ kind: 'feature', name: 'carry' }] },
      stats: { nodes: 3, depth: 3, max_lookback: 20, features: ['carry'], ops: ['cs_rank', 'ts_zscore'] },
      train: { rank_ic_mean: 0.08, rank_icir: 0.68, nw_tstat: 3.2, win_rate: 64, net_sharpe: 1.6, ann_return: 14, max_drawdown: 4, ann_turnover: 4, coverage_pct: 100 },
      val: { rank_ic_mean: 0.07, rank_icir: 0.61, nw_tstat: 2.8, win_rate: 61, net_sharpe: 1.4, ann_return: 12, max_drawdown: 4, ann_turnover: 4.1, coverage_pct: 100 },
      oos: { rank_ic_mean: 0.06, rank_icir: 0.55, nw_tstat: 2.5, win_rate: 59, net_sharpe: 1.3, ann_return: 11, max_drawdown: 3.5, ann_turnover: 4.2, coverage_pct: 100 },
      oos_retention: 0.81,
      fdr_q: 0.015,
      max_lib_corr: 0.32,
      max_lib_key: 'ewmac',
      most_similar_lib: [{ key: 'ewmac', label: 'EWMAC', category: 'momentum', signal_corr: 0.32, redundant: false }],
      equity: [1, 1.05, 1.1],
      by_year: [{ year: 2024, rank_ic_mean: 0.07, rank_icir: 0.6, ann_return: 12, sharpe_ratio: 1.4 }],
    },
  ],
  pool_composite: {
    n_factors: 1,
    dates: ['2024-01-02', '2024-03-28', '2024-04-30'],
    equity: [1, 1.05, 1.1],
    train: { net_sharpe: 1.6 },
    val: { net_sharpe: 1.4 },
    oos: { net_sharpe: 1.3 },
  },
  corr_matrices: {
    pool_keys: ['#1'],
    pool_corr: [[1]],
    library_keys: ['ewmac'],
    library_corr: [[0.32]],
  },
}

function OverlayProbe() {
  const { mineOverlay } = useWorkspace()
  return <div data-testid="overlay-probe">{mineOverlay ? mineOverlay.expr : 'none'}</div>
}

describe('MiningPanel', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.restoreAllMocks()
  })

  it('submits mining run with universe and opens results with temporary main-chart preview', async () => {
    localStorage.setItem('ft.universe', JSON.stringify(['SA', 'FG']))
    vi.spyOn(miningApi, 'meta').mockResolvedValue(mockMeta)
    const runSpy = vi.spyOn(miningApi, 'run').mockResolvedValue({ job_id: 'jm1', run_id: 'rm1' })
    const mockRun: RunDetail = {
      id: 'rm1',
      kind: 'mine',
      created_at: 1700000000,
      strategy: 'HYBRID (CS)',
      symbols: ['SA', 'FG'],
      start: '2024-01-02',
      end: '2024-05-24',
      cash: null,
      slippage: null,
      status: 'done',
      params: {},
      metrics: mockReport.summary,
      error: null,
      equity_records: [],
      trade_logs: [],
      deferred: {},
      symbols_with_price: [],
      mine_report: mockReport,
    }
    vi.spyOn(runsApi, 'get').mockResolvedValue(mockRun)

    renderWorkspace(
      <>
        <OverlayProbe />
        <MiningPanel />
      </>,
      { path: '/?tab=mining&mrun=rm1&symbol=SA' },
    )

    // Existing mining run renders candidate table & inspector
    await waitFor(() => {
      expect(screen.getAllByText(/cs_rank\(ts_zscore\(carry, 20\)\)/).length).toBeGreaterThan(0)
    })

    // Clicking Preview activates temporary mineOverlay on main chart
    expect(screen.getByTestId('overlay-probe').textContent).toBe('none')
    const previewBtns = screen.getAllByRole('button', { name: /Preview|主图预览/ })
    fireEvent.click(previewBtns[0])
    expect(screen.getByTestId('overlay-probe').textContent).toBe('cs_rank(ts_zscore(carry, 20))')

    // Submitting a new mining job sends expected payload
    const startBtn = screen.getByRole('button', { name: /Start Mining|开始挖掘/ })
    fireEvent.click(startBtn)
    await waitFor(() => {
      expect(runSpy).toHaveBeenCalledTimes(1)
    })
    expect(runSpy.mock.calls[0][0].symbols).toEqual(['SA', 'FG'])
    expect(runSpy.mock.calls[0][0].mode).toBe('cs')
  })

  it('blocks CS mining when fewer than 2 symbols are in the universe', async () => {
    localStorage.setItem('ft.universe', JSON.stringify(['SA']))
    vi.spyOn(miningApi, 'meta').mockResolvedValue(mockMeta)

    renderWorkspace(<MiningPanel />)
    await waitFor(() => {
      const startBtn = screen.getByRole('button', { name: /Start Mining|开始挖掘/ })
      expect(startBtn).toBeDisabled()
    })
  })
})
