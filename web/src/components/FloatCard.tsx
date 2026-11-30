// 右上角悬浮卡片（画板 Project.dc.html "项目概览"、Chat.dc.html "参考"）：整卡可收起，卡内按段折叠。
// 项目首页与规范检索窗口共用：外观与折叠交互在这里，内容由各页面传入。
import type { ReactNode } from 'react'
import { IconCollapse, IconExpand } from './Icons'

/** 卡内一段：标题行（▾/▸ + 标题，右侧可放入口，如"管理"）+ 内容；折叠时不渲染内容 */
export function FloatSection({ title, open, onToggle, right, testId, children }: {
  title: ReactNode; open: boolean; onToggle: () => void; right?: ReactNode; testId?: string; children: ReactNode
}) {
  return (
    <section className="fsec" data-testid={testId}>
      <div className="fsec-head">
        <button type="button" className="fhead" aria-expanded={open} data-testid={testId ? `${testId}-toggle` : undefined} onClick={onToggle}>
          <span className="fchev muted" aria-hidden="true">{open ? '▾' : '▸'}</span>{title}
        </button>
        {right}
      </div>
      {open && <div className="fsec-body">{children}</div>}
    </section>
  )
}

/** 展开时是整张卡片（标题 + 收起按钮 + 各段），收起时是一个小按钮 */
export function FloatCard({ label, open, onOpen, onClose, collapsedLabel, headExtra, testId, openTestId, closeTestId, className, children }: {
  /** 卡片的名称（"项目概览" / "参考"） */
  label: string
  open: boolean
  onOpen: () => void
  onClose: () => void
  /** 收起后按钮上的文字（如"参考 · 引用原文 3"）；默认同 label */
  collapsedLabel?: ReactNode
  /** 标题行右侧、收起按钮之前的入口（阶段 5：项目概览的"操作记录"） */
  headExtra?: ReactNode
  testId: string; openTestId: string; closeTestId: string
  className?: string
  children: ReactNode
}) {
  if (!open) {
    return (
      <button type="button" className="float-open" aria-label={`展开${label}`} title={label} data-testid={openTestId} onClick={onOpen}>
        <IconExpand />{collapsedLabel ?? label}
      </button>
    )
  }
  return (
    <aside className={'float-card' + (className ? ' ' + className : '')} aria-label={label} data-testid={testId}>
      <div className="float-head">
        <strong>{label}</strong>
        {headExtra && <span className="grow float-head-extra">{headExtra}</span>}
        <button type="button" className="float-x" aria-label={`收起${label}`} title="收起" data-testid={closeTestId} onClick={onClose}><IconCollapse /></button>
      </div>
      {children}
    </aside>
  )
}
