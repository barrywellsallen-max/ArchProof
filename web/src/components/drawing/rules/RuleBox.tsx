// "记为核对口径"勾选后展开的一块（画板 Ⓔ 的"同类条件"框；确认页房间卡片同款）：
// 同类条件只读（后端按这处房间的特征生成，用户只能收窄范围）、范围三选一、"本项目符合条件的还有 k 处……"可展开列出位置与不套用原因。
// 条件文字、位置与原因、计数都取自预览接口，前端不推算、不改写。
import { useState } from 'react'
import { IconChevron } from '../../Icons'
import type { RulePreview, RuleScope } from '../../../types'
import type { PreviewState } from './usePreviews'

export const SCOPE_TEXT: Record<RuleScope, string> = { project: '本项目所有图纸（含以后的版本）', series: '只限这份图纸', view: '只限这张平面' }
const SCOPE_NOUN: Record<RuleScope, string> = { project: '本项目', series: '这份图纸', view: '这张平面' }

/** 范围下拉的选项：不在项目里的图纸窗口只有后两项（第 46 条 A） */
export const scopeOptions = (inProject: boolean): RuleScope[] => (inProject ? ['project', 'series', 'view'] : ['series', 'view'])

export function RuleBox({ state, scope, onScope, inProject, testId = 'rule-box', collapsed = false }: {
  collapsed?: boolean
  state: PreviewState | undefined
  /** 用户选的范围；空 = 还没选，显示后端按默认给出的范围 */
  scope: RuleScope | ''
  onScope: (s: RuleScope) => void
  /** 任务详情给出的是否在项目里（项目或图纸已有口径时存在）；预览返回的 in_project 优先，没有预览结果时才用它 */
  inProject?: boolean
  testId?: string
}) {
  const [open, setOpen] = useState(collapsed)
  const pv: RulePreview | null = state?.preview ?? null
  const knownInProject = pv?.in_project ?? inProject
  const cur: RuleScope | '' = scope || pv?.scope || (knownInProject != null ? (knownInProject ? 'project' : 'series') : '')
  const showOptions = !!pv || knownInProject != null
  const scopeRow = <label className="rl-scope">范围
    <select className="input" data-testid={`${testId}-scope`} value={cur} disabled={!pv} aria-label="口径范围" onChange={e => onScope(e.target.value as RuleScope)}>
      {!showOptions && <option value="">……</option>}
      {showOptions && scopeOptions(!!knownInProject).map(s => <option key={s} value={s}>{SCOPE_TEXT[s]}</option>)}
    </select>
  </label>
  if (!collapsed) return <div className="rl-box" data-testid={testId}>
    <strong className="rl-title">同类条件（按这处的特征生成）</strong>
    {state?.error && <div className="small a-error" role="alert" data-testid={`${testId}-error`}>{state.error}</div>}
    {pv && <ul className="rl-conds" data-testid={`${testId}-conds`}>{pv.condition_texts.map((t, i) => <li key={i} data-testid="rule-cond">{t}</li>)}</ul>}
    {!pv && !state?.error && <div className="small muted" role="status" data-testid={`${testId}-loading`}>正在算同类位置……</div>}
    {scopeRow}
    {pv && <MatchLine pv={pv} open={open} onToggle={() => setOpen(o => !o)} testId={testId} />}
  </div>
  return (
    <div data-testid={testId}><details className="rl-box">
      <summary data-testid={`${testId}-toggle`} style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', listStylePosition: 'inside' }} title={`同类条件 ${pv?.condition_texts.length ?? 0} 条 · 本项目还有 ${pv?.counts.other ?? 0} 处会按此判定`}>{`同类条件 ${pv?.condition_texts.length ?? 0} 条 · 本项目还有 ${pv?.counts.other ?? 0} 处会按此判定`}</summary>
      <strong className="rl-title">同类条件（按这处的特征生成）</strong>
      {state?.error && <div className="small a-error" role="alert" data-testid={`${testId}-error`}>{state.error}</div>}
      {pv && (
        <ul className="rl-conds" data-testid={`${testId}-conds`}>
          {pv.condition_texts.map((t, i) => <li key={i} data-testid="rule-cond">{t}</li>)}
        </ul>
      )}
      {!pv && !state?.error && <div className="small muted" role="status" data-testid={`${testId}-loading`}>正在算同类位置……</div>}
      {pv && <MatchLine pv={pv} open={open} onToggle={() => setOpen(o => !o)} testId={testId} />}
    </details>
      {scopeRow}
    </div>
  )
}

/** "本项目符合条件的还有 k 处，共 n 处会按此判定；m 处不套用 ▾"，点开列出每一处 */
export function MatchLine({ pv, open, onToggle, testId }: { pv: RulePreview; open: boolean; onToggle: () => void; testId: string }) {
  const c = pv.counts
  const noun = SCOPE_NOUN[pv.scope] ?? '本项目'
  const na = c.not_applied + c.conflict
  const text = `${noun}符合条件的还有 ${c.other} 处，共 ${c.total} 处会按此判定${na ? `；${na} 处不套用` : ''}`
  const hasList = pv.applied.length + pv.not_applied.length + pv.conflicts.length > 0
  return (
    <div className="rl-match" data-testid={`${testId}-match`}>
      <button type="button" className="clause-btn rl-match-btn" aria-expanded={open} data-testid={`${testId}-match-toggle`} disabled={!hasList} onClick={onToggle}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={12} /></span><span data-testid={`${testId}-match-text`}>{text}</span>
      </button>
      {open && (
        <ul className="rl-list" data-testid={`${testId}-places`}>
          {pv.applied.map((a, i) => <li key={`a${i}`} data-testid="rule-applied-place">{a.label || a.place}</li>)}
          {pv.not_applied.map((a, i) => <li key={`n${i}`} className="rl-na" data-testid="rule-not-applied-place">未套用 · {a.place}：{a.reason}</li>)}
          {pv.conflicts.map((a, i) => <li key={`c${i}`} className="rl-na" data-testid="rule-conflict-place">未套用 · {a.place}：{a.reason}</li>)}
        </ul>
      )}
    </div>
  )
}
