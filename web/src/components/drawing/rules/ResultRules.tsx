// 画板 Ⓕ：按口径重新检查后的结果页——顶部提示条、画布上"按口径"房间的浮窗、问题清单"按你的核对口径"一组所需的数据。
// 文字（口径说明、原判定、来源、不符合条件的原因、撤销文案）一律取自接口 result.check_rules，前端不拼写、不改写规范结论。
import { useMemo, useState } from 'react'
import { ApiError, deleteCheckRule, excludeCheckRule, patchCheckRule } from '../../../api'
import { useViewer } from '../../../collab'
import type { AppliedRuleItem, Author, DrawingTask, ResultCheckRules, ResultRuleMeta } from '../../../types'
import { IconX } from '../../Icons'
import { SCOPE_TEXT } from './RuleBox'

/** 阶段 5：共享项目里结果摘要的每条口径 / 套用位置带结构化的 given_by（后端只在项目有其他成员时返回）。不是我给的 → 给出人的用户名；是我给的或没有 given_by → null（界面与阶段 5 之前相同，写"你"） */
export function giverName(g: Author | undefined | null, meUid?: string | null): string | null {
  return g && g.username && g.uid !== meUid ? g.username : null
}
/** 给出人 → "X " 或 "你"（后面接"确认"） */
export const giverText = (g: string | null) => (g ? `${g} ` : '你')
export function giverOf(check: ResultCheckRules, ruleId: string, meUid?: string | null): string | null {
  const r = check.rules.find(x => x.rule_id === ruleId)
  const g = giverName(r?.given_by, meUid)
  if (g) return g
  for (const it of check.applied_items ?? []) if (it.rule_id === ruleId) { const n = giverName(it.given_by, meUid); if (n) return n }
  return null
}

export const ruleKey = (it: { rule_id?: string; room_object_id: string }) => `${it.rule_id ?? ''}|${it.room_object_id}`

/** 你排除了口径的位置（按房间 object_id）：直接取自结果摘要 result.check_rules.excluded_items[] */
export interface ExcludedInfo { rule_id: string; text: string }

export function excludedMap(cr: ResultCheckRules | undefined, taskId: string): Map<string, ExcludedInfo> {
  const out = new Map<string, ExcludedInfo>()
  const textById = new Map((cr?.rules ?? []).map(r => [r.rule_id, r.text]))
  for (const ex of cr?.excluded_items ?? []) {
    if (ex.task_id && ex.task_id !== taskId) continue
    out.set(ex.room_object_id, { rule_id: ex.rule_id ?? '', text: textById.get(ex.rule_id ?? '') ?? '' })
  }
  return out
}

/** 这份图纸上的"需核对"位置里，因为不符合口径条件而没有套用的：房间 object_id → 原因 */
export const notAppliedMap = (cr: ResultCheckRules | undefined, taskId: string): Map<string, string> => {
  const m = new Map<string, string>()
  for (const it of cr?.not_applied_items ?? []) if (!it.task_id || it.task_id === taskId) m.set(it.room_object_id, it.reason ?? '')
  return m
}

const MAX_WORDING_LEN = 60

/** 查看口径标签内的汇总与始终展开的列表；撤销文案取接口 undo_text。 */
export function RuleBar({ check, readOnly, onRefresh, onUnauthorized }: {
  check: ResultCheckRules; readOnly: boolean; onRefresh: () => void; onUnauthorized?: () => void
}) {
  const viewer = useViewer()
  const [confirm, setConfirm] = useState<{ rule_id: string; text: string; undo: string } | null>(null)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [draftText, setDraftText] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const fail = (e: unknown, fallback: string) => {
    if (e instanceof ApiError && e.status === 401) onUnauthorized?.()
    else setErr(e instanceof ApiError ? e.message : fallback)
  }
  const ask = (r: ResultRuleMeta) => {
    setErr('')
    setConfirm({ rule_id: r.rule_id, text: r.text, undo: r.undo_text || '套用过的位置会恢复原判定，本项目的图纸会重新检查，不计次数。' })
  }
  const startEdit = (r: ResultRuleMeta) => {
    setErr('')
    setConfirm(null)
    setEditingId(r.rule_id)
    setDraftText(r.text)
  }
  const saveText = async (ruleId: string) => {
    const text = draftText.trim()
    if (!text || busy) return
    setBusy(true); setErr('')
    try {
      await patchCheckRule(ruleId, { text })
      setEditingId(null)
      onRefresh()
    } catch (e) { fail(e, '网络异常，没有保存，请重试。') } finally { setBusy(false) }
  }
  const revoke = async () => {
    if (!confirm) return
    setBusy(true); setErr('')
    try { await deleteCheckRule(confirm.rule_id); setConfirm(null); onRefresh() } catch (e) { fail(e, '网络异常，没有撤销，请重试。') } finally { setBusy(false) }
  }
  return (
    <>
      <p data-testid="rules-summary">本图纸套用 {check.applied_count} 处，{check.not_applied_count} 处不符合条件未套用。</p>
        <ul className="rl-rules" data-testid="rule-bar-list">
          {check.rules.map(r => {
            const isEdit = editingId === r.rule_id
            return (
              <li key={r.rule_id} data-testid="rule-bar-rule" data-rule={r.rule_id}>
                <span><strong>{r.text}</strong>　<span className="small muted">{r.category} · {SCOPE_TEXT[r.scope] ?? r.scope}</span></span>
                <span className="small muted">来源：{r.source_file ? `${r.source_file} · ` : ''}第 {r.source_revision} 版 · {r.source_loc}{r.source_date ? `（${r.source_date} ${giverText(giverOf(check, r.rule_id, viewer?.uid))}确认）` : ''}</span>
                <span className="small">本图纸套用 {r.applied_count} 处 · 不符合条件未套用 {r.not_applied_count} 处 · {giverOf(check, r.rule_id, viewer?.uid) ? '' : '你'}排除 {r.excluded_count} 处</span>
                {isEdit ? (
                  <div className="rl-edit-box" data-testid="rule-bar-edit-box">
                    <div className="rl-edit-row">
                      <input type="text" className="input rl-edit-input" maxLength={MAX_WORDING_LEN} autoFocus value={draftText} aria-label="口径措辞" data-testid="rule-bar-edit-input"
                        onChange={e => setDraftText(e.target.value)}
                        onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void saveText(r.rule_id); else if (e.key === 'Escape') { setEditingId(null); setErr('') } }} />
                      <span className="small muted num" data-testid="rule-bar-edit-len">{draftText.length} / {MAX_WORDING_LEN}</span>
                    </div>
                    <div className="rl-edit-foot">
                      <span className="small muted" data-testid="rule-bar-edit-note">措辞只用于显示，不改变套用条件</span>
                      <span className="rl-edit-actions">
                        <button type="button" className="btn btn-secondary rs-small-btn" data-testid="rule-bar-edit-cancel" disabled={busy} onClick={() => { setEditingId(null); setErr('') }}>取消</button>
                        <button type="button" className="btn btn-primary rs-small-btn" data-testid="rule-bar-edit-save" disabled={busy || !draftText.trim()} onClick={() => void saveText(r.rule_id)}>保存</button>
                      </span>
                    </div>
                  </div>
                ) : !readOnly && (
                  <div className="rl-bar-rule-btns">
                    <button type="button" className="btn btn-ghost rs-small-btn" data-testid="rule-bar-rule-edit" disabled={busy} onClick={() => startEdit(r)}>改措辞</button>
                    <button type="button" className="btn btn-ghost rl-danger" data-testid="rule-bar-rule-revoke" disabled={busy} onClick={() => ask(r)}>撤销</button>
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      {confirm && (
        <div className="mem-confirm" role="alertdialog" data-testid="rule-revoke-box">
          <span className="grow" data-testid="rule-revoke-text">撤销这条口径「{confirm.text}」？{confirm.undo}</span>
          <button type="button" className="btn btn-secondary" data-testid="rule-revoke-cancel" onClick={() => setConfirm(null)}>取消</button>
          <button type="button" className="btn mem-danger" data-testid="rule-revoke-confirm" disabled={busy} onClick={() => void revoke()}>撤销并重新检查</button>
        </div>
      )}
      {err && <div className="small a-error" role="alert" data-testid="rule-bar-error">{err}</div>}
    </>
  )
}

/** 画布上点按口径确定的房间 / 清单里点"按你的核对口径"一项的浮窗内容：原判定、口径来源、这处不适用 */
export function RulePopBody({ it, taskId, readOnly, onClose, onViewRules, onChanged, onUnauthorized }: {
  it: AppliedRuleItem; taskId: string; readOnly: boolean; onClose: () => void; onViewRules: () => void
  /** 排除成功：参数是这份图纸排除后的最新版本（接口没给时由外层重读） */
  onChanged: (t: DrawingTask | null) => void; onUnauthorized?: () => void
}) {
  const viewer = useViewer()
  const giver = giverName(it.given_by, viewer?.uid)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const exclude = async () => {
    setBusy(true); setErr('')
    try { const r = await excludeCheckRule(it.rule_id ?? '', { task_id: taskId, object_id: it.room_object_id }); onChanged(r.task) }
    catch (e) {
      if (e instanceof ApiError && e.status === 401) onUnauthorized?.()
      else setErr(e instanceof ApiError ? e.message : '网络异常，没有排除，请重试。')
    } finally { setBusy(false) }
  }
  return (
    <>
      <div className="pop-head">
        <span className="tag vtag v-pass" data-testid="rule-pop-after">{it.after_status}</span>
        <strong className="rl-pop-place" data-testid="rule-pop-place">{it.place}</strong>
        <button className="btn btn-ghost btn-sm pop-close" aria-label="关闭" data-testid="rule-pop-close" onClick={onClose}><IconX size={14} /></button>
      </div>
      <div className="rl-pop-note" data-testid="rule-pop-note">{giver ? `${it.note}：${it.rule_text}。` : `${it.kind === 'door' ? '门两侧' : ''}按你在「${it.source_loc}」的核对口径：${it.rule_text}。`}</div>
      <div className="muted" data-testid="rule-pop-before">{it.before_summary}</div>
      <div className="small muted" data-testid="rule-pop-source">口径来源：{it.source_file ? `${it.source_file} · ` : ''}第 {it.source_revision} 版{it.source_date ? ` · ${it.source_date} ${giverText(giver)}确认` : ''}</div>
      {err && <div className="small a-error" role="alert" data-testid="rule-pop-error">{err}</div>}
      <div className="rl-actions">
        {!readOnly && <button type="button" className="btn btn-secondary" data-testid="rule-exclude" disabled={busy} onClick={() => void exclude()}>{busy ? '重新检查中……' : '这处不适用'}</button>}
        <button type="button" className="btn btn-secondary" data-testid="rule-pop-view" onClick={onViewRules}>查看口径</button>
      </div>
    </>
  )
}

/** 问题清单里"需核对"一项的注明：不符合口径条件的原因 / 你排除了口径 */
export function RuleNote({ objectId, notApplied, excluded, onUnexclude, readOnly }: {
  objectId: string; notApplied: Map<string, string>; excluded: Map<string, ExcludedInfo>
  onUnexclude?: (info: ExcludedInfo, objectId: string) => void; readOnly: boolean
}) {
  const ex = excluded.get(objectId)
  const na = notApplied.get(objectId)
  const text = useMemo(() => (ex ? '你排除了口径，按原判定' : na !== undefined ? `不符合核对口径的条件，仍为需核对：${na}` : ''), [ex, na])
  if (!text) return null
  return (
    <span className="small rl-note" data-testid={ex ? 'rule-excluded-note' : 'rule-not-applied-note'}>
      {text}
      {ex && !readOnly && onUnexclude && <button type="button" className="clause-btn rl-unex" data-anno-keep data-testid="rule-unexclude" onClick={e => { e.stopPropagation(); onUnexclude(ex, objectId) }}>恢复套用</button>}
    </span>
  )
}
