import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { runsApi, strategiesApi } from '../api/endpoints'
import type { RunSummary } from '../api/types'
import { renderWorkspace, STRATEGIES } from '../test/utils'
import { HistoryPanel } from './HistoryPanel'

vi.mock('../api/endpoints', () => ({
  strategiesApi: { list: vi.fn() },
  runsApi: {
    list: vi.fn(),
    remove: vi.fn(),
    removeBatch: vi.fn(),
  },
}))

const BACKTEST_RUNS: RunSummary[] = [
  {
    id: 'bt-1',
    kind: 'backtest',
    created_at: 1_700_000_100,
    strategy: 'DoubleMaStrategy',
    symbols: ['SA', 'CF'],
    start: '2024-01-01',
    end: '2024-06-01',
    cash: 200_000,
    slippage: 0,
    status: 'done',
    params: {},
    metrics: { total_return: 42.5, max_drawdown: 12.34, sharpe_ratio: 1.85, blown_up: false },
    error: null,
  },
  {
    id: 'bt-2',
    kind: 'backtest',
    created_at: 1_700_000_200,
    strategy: 'DonchianStrategy',
    symbols: ['AG'],
    start: '2024-01-01',
    end: '2024-06-01',
    cash: 200_000,
    slippage: 0,
    status: 'done',
    params: {},
    metrics: { total_return: -5.2, max_drawdown: 18.1, sharpe_ratio: -0.35, blown_up: false },
    error: null,
  },
  {
    id: 'bt-running',
    kind: 'backtest',
    created_at: 1_700_000_300,
    strategy: 'RunningStrategy',
    symbols: ['SA'],
    start: '2024-01-01',
    end: '2024-06-01',
    cash: 200_000,
    slippage: 0,
    status: 'running',
    params: {},
    metrics: null,
    error: null,
  },
]

const FACTOR_RUNS: RunSummary[] = [
  {
    id: 'fac-1',
    kind: 'factor',
    created_at: 1_700_000_400,
    strategy: 'basis_momentum',
    symbols: ['SA', 'FG', 'CF'],
    start: '2024-01-01',
    end: '2024-06-01',
    cash: null,
    slippage: null,
    status: 'done',
    params: { factors: [{ key: 'basis_momentum', weight: 1, params: {} }] },
    metrics: { rank_ic_mean: 0.0456, rank_icir: 0.512, ls_sharpe: 1.234 },
    error: null,
  },
]

const MINE_RUNS: RunSummary[] = [
  {
    id: 'mine-1',
    kind: 'mine',
    created_at: 1_700_000_500,
    strategy: 'HYBRID (CS)',
    symbols: ['SA', 'FG', 'CF'],
    start: '2024-01-01',
    end: '2024-06-01',
    cash: null,
    slippage: null,
    status: 'done',
    params: { method: 'hybrid', mode: 'cs' },
    metrics: { passed_count: 4, candidates_count: 10, best_oos_icir: 0.428, pool_oos_sharpe: 1.56 },
    error: null,
  },
]

beforeEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
  vi.mocked(strategiesApi.list).mockResolvedValue(STRATEGIES)
  vi.mocked(runsApi.list).mockImplementation(async (kind?: string) => {
    if (kind === 'factor') return FACTOR_RUNS
    if (kind === 'mine') return MINE_RUNS
    return BACKTEST_RUNS
  })
  vi.mocked(runsApi.remove).mockResolvedValue({ deleted: 'bt-1' })
  vi.mocked(runsApi.removeBatch).mockImplementation(async (ids: string[]) => ({
    deleted: ids,
    skipped_running: [],
    not_found: [],
  }))
})

describe('HistoryPanel', () => {
  it('omits the All tab and Type column, queries each kind separately, and displays named core metric columns', async () => {
    const user = userEvent.setup()
    renderWorkspace(<HistoryPanel />)

    // Only Backtest / Factor / Mining tabs exist; no All tab.
    const tabGroup = screen.getByRole('group', { name: 'Switch history category' })
    const tabButtons = within(tabGroup).getAllByRole('button')
    expect(tabButtons.map((b) => b.textContent)).toEqual(['Backtest', 'Factor', 'Mining'])
    expect(within(tabGroup).queryByRole('button', { name: 'All' })).toBeNull()

    // Backtest tab shows named backtest metrics and no Type / Key Metric / Actions header or checkboxes by default.
    await screen.findByText('DoubleMaStrategy')
    expect(runsApi.list).toHaveBeenCalledWith('backtest')
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
    expect(screen.queryByRole('button', { name: /Delete/ })).toBeNull()
    expect(screen.getByRole('button', { name: 'Select' })).toBeInTheDocument()
    const backtestHeaders = screen.getAllByRole('columnheader').map((th) => th.textContent)
    expect(backtestHeaders).not.toContain('Type')
    expect(backtestHeaders).not.toContain('Key Metric')
    expect(backtestHeaders).not.toContain('Actions')
    expect(backtestHeaders).toContain('Strategy')
    expect(backtestHeaders).toContain('Total Return')
    expect(backtestHeaders).toContain('Max Drawdown')
    expect(backtestHeaders).toContain('Sharpe')
    expect(screen.getByText('42.50%')).toBeInTheDocument()
    expect(screen.getByText('12.34%')).toBeInTheDocument()
    expect(screen.getByText('1.85')).toBeInTheDocument()

    // Switch to Factor tab -> separate query and named factor metric columns.
    await user.click(within(tabGroup).getByRole('button', { name: 'Factor' }))
    await screen.findByText('basis_momentum')
    expect(runsApi.list).toHaveBeenCalledWith('factor')
    const factorHeaders = screen.getAllByRole('columnheader').map((th) => th.textContent)
    expect(factorHeaders).not.toContain('Type')
    expect(factorHeaders).toContain('Factor')
    expect(factorHeaders).toContain('RankIC Mean')
    expect(factorHeaders).toContain('RankIC IR')
    expect(factorHeaders).toContain('Net Sharpe')
    expect(screen.getByText('0.0456')).toBeInTheDocument()
    expect(screen.getByText('0.512')).toBeInTheDocument()
    expect(screen.getByText('1.234')).toBeInTheDocument()

    // Switch to Mining tab -> separate query and named mining metric columns.
    await user.click(within(tabGroup).getByRole('button', { name: 'Mining' }))
    await screen.findByText('HYBRID (CS)')
    expect(runsApi.list).toHaveBeenCalledWith('mine')
    const mineHeaders = screen.getAllByRole('columnheader').map((th) => th.textContent)
    expect(mineHeaders).not.toContain('Type')
    expect(mineHeaders).toContain('Method')
    expect(mineHeaders).toContain('OOS Passed')
    expect(mineHeaders).toContain('Best OOS ICIR')
    expect(mineHeaders).toContain('Pool OOS Sharpe')
    expect(screen.getByText('4 / 10')).toBeInTheDocument()
    expect(screen.getByText('0.428')).toBeInTheDocument()
    expect(screen.getByText('1.56')).toBeInTheDocument()
  })

  it('hides checkboxes and delete actions until Select is clicked, then supports multi-select delete and clean exit', async () => {
    const user = userEvent.setup()
    renderWorkspace(<HistoryPanel />)

    await screen.findByText('DoubleMaStrategy')
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
    expect(screen.queryByRole('button', { name: /Delete/ })).toBeNull()

    // Click "Select" to enter selection mode.
    await user.click(screen.getByRole('button', { name: 'Select' }))
    expect(screen.getByText('0 selected')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled()

    // Running row checkbox is disabled.
    const runningCb = screen.getByRole('checkbox', { name: 'Select RunningStrategy' })
    expect(runningCb).toBeDisabled()

    // Select All picks only the 2 finished runs, skipping the running row.
    const selectAllCb = screen.getByRole('checkbox', { name: 'Select all runs in this list' })
    await user.click(selectAllCb)
    expect(screen.getByText('2 selected')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Select DoubleMaStrategy' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Select DonchianStrategy' })).toBeChecked()
    expect(runningCb).not.toBeChecked()

    // Switching tabs exits selection mode and clears selection.
    const tabGroup = screen.getByRole('group', { name: 'Switch history category' })
    await user.click(within(tabGroup).getByRole('button', { name: 'Factor' }))
    await screen.findByText('basis_momentum')
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0)
    expect(screen.queryByText('2 selected')).toBeNull()

    // Switch back to Backtest, enter Select mode, click rows to toggle selection, and confirm batch delete.
    await user.click(within(tabGroup).getByRole('button', { name: 'Backtest' }))
    await screen.findByText('DoubleMaStrategy')
    await user.click(screen.getByRole('button', { name: 'Select' }))
    await user.click(screen.getByText('DoubleMaStrategy'))
    await user.click(screen.getByText('DonchianStrategy'))

    await user.click(screen.getByRole('button', { name: 'Delete (2)' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete selected runs' })
    await user.click(within(dialog).getByRole('button', { name: 'Delete (2)' }))

    await waitFor(() => expect(runsApi.removeBatch).toHaveBeenCalledWith(['bt-1', 'bt-2']))
    // Exits selection mode cleanly after delete completes.
    await waitFor(() => expect(screen.queryAllByRole('checkbox')).toHaveLength(0))
  })
})
