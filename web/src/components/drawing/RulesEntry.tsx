import { useVisibleEffect } from './Retained'
// 图纸审查规则入口（阶段 2 起无表头，入口放在图纸页自己的标题行）：按钮 + 规则弹层，规则列表来自 GET /api/drawing/rules。
import { useEffect, useState } from 'react'
import { getDrawingRules } from '../../api'
import type { DrawingRules } from '../../types'

export function RulesEntry() {
  const [rules, setRules] = useState<DrawingRules | null>(null)
  const [open, setOpen] = useState(false)
  useVisibleEffect(() => { getDrawingRules().then(setRules).catch(() => { /* 没读到就不显示入口 */ }) }, [])
  useEffect(() => {
    const close = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [])
  if (!rules) return null
  return (
    <>
      <button className="rules-entry" data-testid="open-drawing-rules" onClick={() => setOpen(true)}>图纸审查规则 {rules.rules.length} 条</button>
      {open && (
        <div className="backdrop" onClick={e => { if (e.target === e.currentTarget) setOpen(false) }}>
          <div className="dialog" role="dialog" aria-label="图纸审查规则" data-testid="rules-dialog">
            <div className="dh"><h3>图纸审查规则（{rules.rules.length} 条）</h3><button className="btn btn-secondary" onClick={() => setOpen(false)}>关闭</button></div>
            <div className="body">{rules.rules.map(r => <div className="rule-row" key={r.id} data-testid="rule-row"><span className="id">{r.id}</span><span>{r.name}<span className="small muted rule-desc">{r.description}</span></span></div>)}</div>
          </div>
        </div>
      )}
    </>
  )
}
