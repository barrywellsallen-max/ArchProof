// 画板 Ⓖ：项目记忆弹窗里的"核对口径"一类。数据来自口径接口（GET /api/projects/{id}/check-rules），不是记忆接口：
// 每条显示措辞、状态（生效中 / 已暂停）、只读的同类条件、来源与范围、套用统计；[查看套用位置] [暂停 / 恢复] [撤销]（先确认，文案取 stats.undo_text）。
// 条件、统计、撤销说明都取自接口；操作后一行提示（画板 msgText 的写法）。导出 / 导入不涉及口径（第 47 条 A）。
import { useEffect, useRef, useState } from 'react'
import { ApiError, deleteCheckRule, getCheckRulePlaces, patchCheckRule } from '../../../api'
import { useViewer } from '../../../collab'
import { getPanelCache, getPanelToken, invalidatePanelCache, panelKeys, putPanelCache, setPanelCache } from '../../../panelCache'
import { drawingHash, go } from '../../../route'
import type { CheckRule, RulePlace } from '../../../types'
import { RefreshButton } from '../../RefreshButton'

export const RULES_NOTE = '核对口径只改识别出的房间类别，不改限值；只在本项目内生效。撤销后，套用过的位置恢复原判定。'

/** 阶段 5：共享项目里后端给 given_by（给出人），不是我给的就写给出人的用户名；没有 given_by 时与原来相同（"你确认"） */
export const givenByText = (r: CheckRule, meUid?: string | null) => (r.given_by && r.given_by.uid !== meUid ? `${r.given_by.username} ` : '你')
const sourceText = (r: CheckRule, meUid?: string | null) => {
  const s = r.source
  return `${s.file_name ? `${s.file_name} · ` : ''}第 ${s.revision ?? 1} 版 · ${s.location_text ?? ''}${s.created_date ? `（${s.created_date} ${givenByText(r, meUid)}确认）` : ''}`
}

interface Places { applied: RulePlace[]; not_applied: RulePlace[]; excluded: RulePlace[]; conflicts: RulePlace[] }

const MAX_WORDING_LEN = 60

function RuleCard({ rule, onRule, onRemoved, onMsg, onUnauthorized, onClose }: {
  rule: CheckRule; onRule: (r: CheckRule) => void; onRemoved: (id: string) => void; onMsg: (s: string) => void; onUnauthorized: () => void; onClose: () => void
}) {
  const viewer = useViewer()
  const [confirm, setConfirm] = useState(false)
  const [editing, setEditing] = useState(false)
  const [draftText, setDraftText] = useState(rule.text)
  const placesKey = panelKeys.checkRulePlaces(rule.rule_id)
  const [open, setOpen] = useState(false)
  const [places, setPlaces] = useState<Places | null>(() => getPanelCache<Places>(placesKey) ?? null)
  const [placesRefreshing, setPlacesRefreshing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])
  const paused = rule.status === 'paused'
  const st = rule.stats
  const fail = (e: unknown, fb: string) => { if (e instanceof ApiError && e.status === 401) onUnauthorized(); else setErr(e instanceof Error ? e.message : fb) }

  const togglePlaces = async () => {
    if (open) { setOpen(false); return }
    setOpen(true); setErr('')
    const cached = getPanelCache<Places>(placesKey)
    const hadCache = !!cached
    if (hadCache) setPlaces(cached)
    const tok = getPanelToken(placesKey)
    try {
      const d = await getCheckRulePlaces(rule.rule_id)
      if (!aliveRef.current) return
      const next: Places = { applied: d.applied, not_applied: d.not_applied, excluded: d.excluded, conflicts: d.conflicts as RulePlace[] }
      const ch = putPanelCache(placesKey, next, tok)
      if (ch === null) return
      if (ch || !hadCache) setPlaces(next)
    } catch (e) {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (!hadCache) fail(e, '没有读取到套用位置，请重试')
    }
  }
  const refreshPlaces = async () => {
    if (placesRefreshing) return
    setPlacesRefreshing(true); setErr('')
    try {
      const d = await getCheckRulePlaces(rule.rule_id)
      if (!aliveRef.current) return
      const next: Places = { applied: d.applied, not_applied: d.not_applied, excluded: d.excluded, conflicts: d.conflicts as RulePlace[] }
      setPanelCache(placesKey, next)
      setPlaces(next)
    } catch (e) {
      if (!aliveRef.current) return
      fail(e, '刷新套用位置失败，请重试')
    } finally {
      if (aliveRef.current) setPlacesRefreshing(false)
    }
  }
  const togglePause = async () => {
    setBusy(true); setErr('')
    try {
      const d = await patchCheckRule(rule.rule_id, { status: paused ? 'active' : 'paused' })
      invalidatePanelCache(placesKey)
      onRule(d.rule); setPlaces(null); setOpen(false)
      onMsg(paused ? `已恢复「${rule.text}」，相关图纸已重新检查。` : `已暂停「${rule.text}」：暂不套用，相关位置按原判定。`)
    } catch (e) { fail(e, '没有保存成功，请重试') } finally { setBusy(false) }
  }
  const saveText = async () => {
    const text = draftText.trim()
    if (!text || busy) return
    setBusy(true); setErr('')
    try {
      const d = await patchCheckRule(rule.rule_id, { text })
      invalidatePanelCache(placesKey)
      onRule(d.rule); setEditing(false); setPlaces(null)
      onMsg(`已修改口径措辞为「${d.rule.text}」。`)
    } catch (e) { fail(e, '没有保存成功，请重试') } finally { setBusy(false) }
  }
  const revoke = async () => {
    setBusy(true); setErr('')
    try { await deleteCheckRule(rule.rule_id); invalidatePanelCache(placesKey); onRemoved(rule.rule_id); onMsg(`已撤销「${rule.text}」，套用过的位置已恢复原判定并重新检查。`) }
    catch (e) { fail(e, '没有撤销成功，请重试') } finally { setBusy(false) }
  }
  const openDrawing = (taskId: string) => { onClose(); go(drawingHash(taskId)) }
  const placeRow = (p: RulePlace, k: string, cls = '') => (
    <li key={k} className={cls} data-testid="mem-rule-place">
      <span>{p.place}{p.file_name ? ` · ${p.file_name}` : ''}{p.revision ? ` · 第 ${p.revision} 版` : ''}{p.reason ? `：${p.reason}` : ''}</span>
      {p.task_id && <button type="button" className="btn btn-ghost" data-testid="mem-rule-open" onClick={() => openDrawing(p.task_id!)}>打开图纸</button>}
    </li>
  )
  return (
    <li className={'mem-item mem-rule' + (paused ? ' paused' : '')} data-testid="mem-rule" data-id={rule.rule_id} data-status={rule.status}>
      <div className="mem-row">
        <span><span className="tag tag-grey mem-tag" data-testid="mem-cat">核对口径{rule.kind === 'waive' ? ' · 不适用' : ''}</span><span data-testid="mem-rule-text">{rule.text}</span></span>
        <span className={'tag ' + (paused ? 'tag-grey' : 'tag-ok')} data-testid="mem-rule-status">{paused ? '已暂停' : '生效中'}</span>
      </div>
      <span className="small muted" data-testid="mem-rule-conds">同类条件：{rule.condition_texts.join(' · ')}</span>
      {rule.kind === 'waive' && rule.source.target_desc && !(rule.source.location_text || '').includes(rule.source.target_desc) && (
        <span className="small muted" data-testid="mem-rule-target">对象特征：{rule.source.target_desc}</span>
      )}
      <span className="small muted" data-testid="mem-rule-source">来源：{sourceText(rule, viewer?.uid)} · 范围：{rule.scope_label}</span>
      {st && <span className="small" data-testid="mem-rule-usage">{st.usage_text}</span>}
      {err && <div className="pd-err" role="alert" data-testid="mem-rule-error">{err}</div>}
      {open && (
        <div className="rl-places" data-testid="mem-rule-places">
          <div className="mem-places-head">
            <span className="small muted">套用位置</span>
            <RefreshButton testId="mem-rule-places-refresh" spinning={placesRefreshing} onClick={() => void refreshPlaces()} />
          </div>
          {!places && <span className="small muted" role="status" data-testid="mem-rule-places-loading">正在读取……</span>}
          {places && (
            <ul>
              {places.applied.map((p, i) => placeRow(p, `a${i}`))}
              {places.not_applied.map((p, i) => placeRow(p, `n${i}`, 'rl-na'))}
              {places.excluded.map((p, i) => placeRow({ ...p, reason: p.reason || '你排除了这处' }, `x${i}`, 'rl-na'))}
              {places.conflicts.map((p, i) => placeRow(p, `c${i}`, 'rl-na'))}
              {!places.applied.length && !places.not_applied.length && !places.excluded.length && !places.conflicts.length && <li className="muted">现在没有套用位置。</li>}
            </ul>
          )}
        </div>
      )}
      {editing && (
        <div className="rl-edit-box" data-testid="mem-rule-edit-box">
          <div className="rl-edit-row">
            <input type="text" className="input rl-edit-input" maxLength={MAX_WORDING_LEN} autoFocus value={draftText} aria-label="口径措辞" data-testid="mem-rule-edit-input"
              onChange={e => setDraftText(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) void saveText(); else if (e.key === 'Escape') { setEditing(false); setErr('') } }} />
            <span className="small muted num" data-testid="mem-rule-edit-len">{draftText.length} / {MAX_WORDING_LEN}</span>
          </div>
          <div className="rl-edit-foot">
            <span className="small muted" data-testid="mem-rule-edit-note">措辞只用于显示，不改变套用条件</span>
            <span className="rl-edit-actions">
              <button type="button" className="btn btn-secondary" data-testid="mem-rule-edit-cancel" disabled={busy} onClick={() => { setEditing(false); setErr('') }}>取消</button>
              <button type="button" className="btn btn-primary" data-testid="mem-rule-edit-save" disabled={busy || !draftText.trim()} onClick={() => void saveText()}>保存</button>
            </span>
          </div>
        </div>
      )}
      {confirm && (
        <div className="mem-confirm" data-testid="mem-rule-revoke-box">
          <span className="grow" data-testid="mem-rule-revoke-text">撤销这条口径？{st?.undo_text ?? '套用过的位置会恢复原判定，图纸会重新检查，不计次数。'}</span>
          <button type="button" className="btn btn-secondary" data-testid="mem-rule-revoke-cancel" onClick={() => setConfirm(false)}>取消</button>
          <button type="button" className="btn mem-danger" data-testid="mem-rule-revoke-confirm" disabled={busy} onClick={() => void revoke()}>撤销并重新检查</button>
        </div>
      )}
      {!confirm && !editing && (
        <div className="mem-row-btns rl-card-btns">
          <button type="button" className="btn btn-ghost" data-testid="mem-rule-places-btn" aria-expanded={open} onClick={() => void togglePlaces()}>查看套用位置</button>
          <button type="button" className="btn btn-ghost" data-testid="mem-rule-edit" disabled={busy} onClick={() => { setEditing(true); setDraftText(rule.text); setConfirm(false); setErr('') }}>改措辞</button>
          <button type="button" className="btn btn-ghost" data-testid="mem-rule-pause" disabled={busy} onClick={() => void togglePause()}>{paused ? '恢复' : '暂停'}</button>
          <button type="button" className="btn btn-ghost mem-danger" data-testid="mem-rule-revoke" onClick={() => { setConfirm(true); setErr('') }}>撤销</button>
        </div>
      )}
    </li>
  )
}

export function RuleCards({ rules, onChange, onMsg, onUnauthorized, onClose }: {
  rules: CheckRule[]; onChange: (list: CheckRule[]) => void; onMsg: (s: string) => void; onUnauthorized: () => void; onClose: () => void
}) {
  return (
    <>
      {rules.map(r => (
        <RuleCard key={r.rule_id} rule={r} onMsg={onMsg} onUnauthorized={onUnauthorized} onClose={onClose}
          onRule={u => onChange(rules.map(x => (x.rule_id === u.rule_id ? u : x)))} onRemoved={id => onChange(rules.filter(x => x.rule_id !== id))} />
      ))}
    </>
  )
}
