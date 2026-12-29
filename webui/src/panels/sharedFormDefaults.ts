/**
 * Starting values for BacktestPanel's run-form fields, persisted under
 * `useStickyState` keys.
 *
 * The universe itself is not part of this: it lives on `WorkspaceContext` as
 * `universe`, one shared source the panel reads, rather than a sticky key a
 * form could drift from.
 */
export function localIsoToday(now: Date = new Date()): string {
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export const sharedFormDefaults = {
  strategy: '',
  start: '2018-01-01',
  end: localIsoToday(),
  cash: 100000,
  slippage: 0,
}
