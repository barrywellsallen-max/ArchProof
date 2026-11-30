// 画板 Ⓔ：审查结果页里点一项"房间类别拿不准"的需核对，在批注浮窗里给出结论、可记为核对口径。
// "这个房间是"取平面模型的类别（去掉疏散相关的四类：口径不能把房间定成它们，第 44 条 A）；默认选中与原推测相同的类别；
// 勾选"记为核对口径"（默认勾选）时显示只读的同类条件、范围与预览，主按钮"记为口径并重新检查"；不勾选时按钮是"确认并重新检查"（只确认这一处，走阶段 3 已有的确认路径）。
// 条件、位置、计数都取自预览接口，错误（422 / 409）显示后端的 detail 原文。
import { useState } from 'react'
import { ApiError, createCheckRule } from '../../../api'
import type { DrawingTask, LayoutRoom, RuleScope } from '../../../types'
import { EVAC_CATS } from '../confirm/draft'
import { useStale } from '../stale'
import { confirmRoomOnly } from './confirmOne'
import { RuleBox } from './RuleBox'
import { usePreviews } from './usePreviews'

/** 口径可以给的类别：平面模型的类别去掉疏散相关的四类 */
export const ruleCategories = (cats: string[]) => cats.filter(c => !EVAC_CATS.has(c))

export function GiveRule({ taskId, version, room, categories, initialCategory, inProject, onSaved, onUnauthorized }: {
  taskId: string; version?: number; room: LayoutRoom; categories: string[]
  /** 从评论提议打开时预填的类别（不在允许列表时退回原推测类别） */
  initialCategory?: string
  /** 任务详情给出的是否在项目里（项目或图纸已有口径时存在；预览返回的 in_project 优先） */
  inProject?: boolean
  onSaved: (t: DrawingTask) => void; onUnauthorized?: () => void
}) {
  const allowed = ruleCategories(categories)
  const initCat = (initialCategory && allowed.includes(initialCategory) ? initialCategory : '') || (room.category && allowed.includes(room.category) ? room.category : '')
  const [cat, setCat] = useState(initCat)
  const [remember, setRemember] = useState(true)
  const [scope, setScope] = useState<RuleScope | ''>('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const stale = useStale()
  const states = usePreviews(taskId, [{ id: room.object_id, objectId: room.object_id, category: cat, scope, enabled: remember && !!cat, version }], onUnauthorized)
  const st = states[room.object_id]

  const run = async (asRule: boolean) => {
    if (!cat || busy) return
    setBusy(true); setErr('')
    try {
      const inProj = st?.preview?.in_project ?? inProject
      const effScope = scope || st?.preview?.scope || (inProj != null ? (inProj ? 'project' : 'series') : undefined)
      const t = asRule
        ? await createCheckRule(taskId, { object_id: room.object_id, category: cat, ...(effScope ? { scope: effScope as RuleScope } : {}), ...(version != null ? { version } : {}), ...(stale.base != null ? { base_version: stale.base } : {}) })
        : await confirmRoomOnly(taskId, room.object_id, cat, stale.base)
      onSaved(t)
    } catch (e) {
      if (stale.report(e)) return
      if (e instanceof ApiError && e.status === 401) onUnauthorized?.()
      else setErr(e instanceof ApiError ? e.message : '网络异常，没有保存，请重试。')
    } finally { setBusy(false) }
  }

  return (
    <div className="rl-give" data-testid="rule-give">
      <label className="rl-line">这个房间是
        <select className="input" data-testid="rule-give-category" value={cat} aria-label="这个房间是" onChange={e => setCat(e.target.value)}>
          {!cat && <option value="">请选择类别</option>}
          {allowed.map(c => <option key={c} value={c}>{c}</option>)}
        </select>
      </label>
      <label className="rl-check"><input type="checkbox" data-testid="rule-give-remember" checked={remember} onChange={e => setRemember(e.target.checked)} />
        <span>记为核对口径：本项目里同类房间也按此判定</span></label>
      {remember && cat && <RuleBox state={st} scope={scope} onScope={setScope} inProject={inProject} testId="rule-give-box" />}
      {err && <div className="small a-error" role="alert" data-testid="rule-give-error">{err}</div>}
      <div className="rl-actions">
        {remember && <button type="button" className="btn btn-secondary" data-testid="rule-give-only" disabled={busy || !cat} onClick={() => void run(false)}>只改这一处</button>}
        <button type="button" className="btn pri" data-testid="rule-give-primary" disabled={busy || !cat || (remember && (!st?.preview || st.loading))} onClick={() => void run(remember)}>
          {busy ? '重新检查中……' : remember ? '记为口径并重新检查' : '确认并重新检查'}
        </button>
      </div>
    </div>
  )
}
