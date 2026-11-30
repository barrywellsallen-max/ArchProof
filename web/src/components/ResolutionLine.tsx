import type { Resolution } from '../types'

export const RESOLUTION_OPTIONS: { value: Resolution; label: string }[] = [
  { value: 'resolved', label: '已解决' },
  { value: 'partial', label: '部分解决' },
  { value: 'unresolved', label: '未解决' },
  { value: 'skipped', label: '跳过' },
]

/** 对话底部的一行轻提示：这次的问题解决了吗？选择后保留在对话底部，可随时修改。 */
export function ResolutionLine({ value, error, busy, onPick }: {
  value: Resolution | null; error?: string; busy?: boolean; onPick: (v: Resolution) => void
}) {
  return (
    <div className="res-line" role="group" aria-label="问题解决确认" data-testid="resolution-line" data-value={value ?? ''}>
      <span className="res-q">这次的问题解决了吗？</span>
      <span className="res-opts">
        {RESOLUTION_OPTIONS.map(o => (
          <button key={o.value} type="button" className={'res-opt' + (value === o.value ? ' on' : '')} aria-pressed={value === o.value}
            disabled={busy} data-testid={`res-${o.value}`} onClick={() => onPick(o.value)}>{o.label}</button>
        ))}
      </span>
      {error && <span className="small" style={{ color: 'var(--a800)' }}>{error}</span>}
    </div>
  )
}
