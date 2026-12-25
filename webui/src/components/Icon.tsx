/**
 * The panel's whole icon set, inline.
 *
 * It replaces the glyphs the shell used to draw with text (`☰`, `▾`, `✎`,
 * `✕`, `+`): those render in whatever the user's emoji or CJK font decides,
 * at a size and weight nothing here controls, and several of them are
 * genuinely different shapes across platforms. These are 16px stroked paths
 * on one grid, drawn in `currentColor` -- so an icon inside a button follows
 * that button through every variant, hover and disabled state without a
 * single colour rule of its own.
 *
 * Deliberately not a dependency: a full icon package is far more than the
 * dozen shapes this app needs, and paying a runtime import for it would be
 * the only npm dependency here that renders nothing on its own.
 */
export type IconName =
  | 'search'
  | 'close'
  | 'plus'
  | 'pencil'
  | 'chevron-down'
  | 'panel'
  | 'sun'
  | 'moon'
  | 'auto'
  | 'check'
  | 'trash'
  | 'alert'
  | 'success'
  | 'info'
  | 'keyboard'
  | 'candles'
  | 'download'
  | 'layers'
  | 'inbox'
  | 'line-chart'
  | 'lock'
  | 'unlock'
  | 'refresh'
  | 'copy'
  | 'bell'
  | 'bell-off'
  | 'send'
  | 'clock'
  | 'maximize'
  | 'minimize'
  | 'target'
  | 'arrow-up-right'
  | 'sparkles'
  | 'code'
  | 'eye'

/** Path data only -- every icon shares the viewBox, stroke and cap settings
 * set on the <svg> below, which is what keeps the set looking like a set. */
const PATHS: Record<IconName, string> = {
  search: 'M7 2.6a4.4 4.4 0 1 0 0 8.8 4.4 4.4 0 0 0 0-8.8M10.4 10.4 13.8 13.8',
  close: 'M4 4 12 12M12 4 4 12',
  plus: 'M8 3.2V12.8M3.2 8H12.8',
  pencil: 'M2.8 13.2l.7-2.8 7-7 2.1 2.1-7 7-2.8.7M9.6 3.8l2.1 2.1',
  'chevron-down': 'M4 6.2 8 10.2 12 6.2',
  panel: 'M2.4 3.4h11.2v9.2H2.4zM10 3.4v9.2',
  sun: 'M8 5.3a2.7 2.7 0 1 0 0 5.4 2.7 2.7 0 0 0 0-5.4M8 1.4v1.3M8 13.3v1.3M1.4 8h1.3M13.3 8h1.3M3.3 3.3l.9.9M11.8 11.8l.9.9M12.7 3.3l-.9.9M4.2 11.8l-.9.9',
  moon: 'M13.2 9.6A5.6 5.6 0 0 1 6.4 2.8a5.6 5.6 0 1 0 6.8 6.8',
  auto: 'M2.4 3.4h11.2v7.2H2.4zM6 13.4h4M8 10.6v2.8',
  check: 'M3.4 8.4 6.4 11.4 12.6 4.6',
  trash: 'M2.8 4.4h10.4M6.2 4.4V2.8h3.6v1.6M4.4 4.4l.6 8.8h6l.6-8.8M6.6 6.8v4.4M9.4 6.8v4.4',
  alert: 'M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2M8 4.9v3.6M8 10.7v.1',
  success: 'M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2M5.3 8.2 7.2 10.1 10.7 6',
  info: 'M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2M8 7.3v3.9M8 4.9v.1',
  keyboard: 'M1.6 4h12.8v8H1.6zM4.2 6.4h.1M6.6 6.4h.1M9 6.4h.1M11.4 6.4h.1M4.2 9.6h7.6',
  candles: 'M5 2.4v11.2M5 4.6h.01M3.4 4.6h3.2v6.4H3.4zM11 2.4v11.2M9.4 6.2h3.2v4.8H9.4z',
  download: 'M8 2.6v6.8M5.2 6.8 8 9.6l2.8-2.8M2.8 12.8h10.4',
  layers: 'M8 2.4 14 5.6 8 8.8 2 5.6zM2 10.4 8 13.6 14 10.4',
  inbox: 'M2.2 9.2h3.4l1 2h2.8l1-2h3.4M3.9 3.4h8.2l1.6 5.8v3.4H2.3V9.2z',
  'line-chart': 'M2.2 12.4 6.2 7.8 9 10.2 13.8 4',
  lock: 'M5.2 7.2V5.4a2.8 2.8 0 0 1 5.6 0v1.8M3.6 7.2h8.8v6.4H3.6z',
  unlock: 'M5.2 7.2V5.4a2.8 2.8 0 0 1 5.2-1.4M3.6 7.2h8.8v6.4H3.6z',
  refresh: 'M13.2 5.2a5.6 5.6 0 1 0 .4 5.2M13.2 2.4v3.2H10',
  copy: 'M5.6 5.6V2.4h8v8h-3.2M2.4 5.6h8v8h-8z',
  bell: 'M12 10.6V7a4 4 0 0 0-8 0v3.6L2.6 12h10.8L12 10.6M6.6 13.4a1.6 1.6 0 0 0 2.8 0',
  'bell-off': 'M2.2 2.2 13.8 13.8M5.2 4.6A4 4 0 0 1 12 7v2.4M4 7.4v3.2L2.6 12h7.6M6.6 13.4a1.6 1.6 0 0 0 2.8 0',
  send: 'M14 2 7.2 8.8M14 2 9.6 14 7.2 8.8 2 6.4 14 2',
  clock: 'M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2M8 4.8V8l2.4 1.6',
  maximize: 'M2.8 6.4V2.8h3.6M13.2 6.4V2.8H9.6M2.8 9.6v3.6h3.6M13.2 9.6v3.6H9.6',
  minimize: 'M6.4 2.8v3.6H2.8M9.6 2.8v3.6h3.6M6.4 13.2V9.6H2.8M9.6 13.2V9.6h3.6',
  target: 'M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2M8 5.4a2.6 2.6 0 1 0 0 5.2 2.6 2.6 0 0 0 0-5.2M8 1v2M8 13v2M1 8h2M13 8h2',
  'arrow-up-right': 'M4.5 11.5 11.5 4.5M6 4.5h5.5V10',
  sparkles: 'M8 2.2 9.2 5.8 12.8 7 9.2 8.2 8 11.8 6.8 8.2 3.2 7 6.8 5.8zM12.6 10.6l.5 1.4 1.4.5-1.4.5-.5 1.4-.5-1.4-1.4-.5 1.4-.5z',
  code: 'M5.4 4.8 2.2 8l3.2 3.2M10.6 4.8 13.8 8l-3.2 3.2M9.2 3.4 6.8 12.6',
  eye: 'M1.8 8s2.4-4 6.2-4 6.2 4 6.2 4-2.4 4-6.2 4-6.2-4-6.2-4zM8 6.2a1.8 1.8 0 1 0 0 3.6 1.8 1.8 0 0 0 0-3.6',
}

export function Icon({
  name,
  size = 16,
  className,
}: {
  name: IconName
  size?: number
  className?: string
}) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.4"
      strokeLinecap="round"
      strokeLinejoin="round"
      // Every icon here sits next to a label or inside a control that already
      // carries its own accessible name, so none of them should be announced
      // a second time.
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[name]} />
    </svg>
  )
}
