// 各面板统一的手动刷新图标按钮（约 28×28，只读刷新，不修改数据、不扣次数）
import { IconRefresh } from './Icons'

export function RefreshButton({ testId, spinning, disabled, onClick, className = '' }: {
  testId: string
  spinning: boolean
  disabled?: boolean
  onClick: () => void
  className?: string
}) {
  return (
    <button
      type="button"
      className={`btn btn-ghost refresh-btn${spinning ? ' is-spinning' : ''}${className ? ` ${className}` : ''}`}
      title="刷新"
      aria-label="刷新"
      data-testid={testId}
      disabled={spinning || disabled}
      onClick={onClick}
    >
      <IconRefresh size={14} />
    </button>
  )
}
