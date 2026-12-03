// 检查项卡片的"记为口径：此类不检查"操作（V0.10 第四节）：
// 同一组件共用于右侧问题清单卡片与画布批注弹出卡片；结构化提取规则与对象特征，不经模型；
// 原结论为"问题"时标红，点同类后再点确认才保存（第 75 条 B）。
import { useEffect, useMemo, useState } from 'react'
import { ApiError, createCheckRule, previewCheckRule } from '../../../api'
import type { DrawingItem, DrawingLayout, DrawingTask, RevisionRow, RulePreview, RuleScope } from '../../../types'
import { useStale } from '../stale'
import { ActionIcon, FeedbackBox, type SendFeedback } from '../annoShared'
import type { PreviewState } from './usePreviews'

const WAIVE_DOOR_RULES = new Set(['R4', 'R11', 'R15'])
const WAIVE_ROOM_RULES = new Set(['R8', 'R9', 'R14'])
const WAIVE_UNIT_RULES = new Set(['R10'])
const HIGH_STATES = new Set(['确定', '你已确认'])

const R10_BLOCK_REASONS: Record<string, string> = {
  line_mismatch: '户归组与套型面积线不一致，不能记为「此类不检查」口径',
  cross_floor: '户可能跨层，不能记为「此类不检查」口径',
  unreliable: '户归组不可靠，不能记为「此类不检查」口径',
  uncertain_room: '套内有类别不确定、推测或仅 AI 判断的房间，不能记为「此类不检查」口径',
  already_pass: '该户当前结论为未发现问题，无需记为「此类不检查」口径',
  area_only: '该户只因套内面积不足或无需核对，不属于可记不适用口径的情形',
}

export interface WaiveTargetCheck {
  ok: boolean
  reason?: string
  targetType?: 'door' | 'room' | 'unit'
  featureDesc?: string
}

const dispCat = (c: string | null | undefined) => (c === '起居室/客厅' ? '起居室' : (c || ''))

export function waiveTargetCheck(
  row: Pick<RevisionRow, 'rule_id' | 'object_id' | 'status' | 'object'>,
  resultItem: DrawingItem | undefined,
  layout: DrawingLayout | null,
  taskReadyError?: string,
): WaiveTargetCheck {
  if (taskReadyError) return { ok: false, reason: taskReadyError }
  const rid = (row.rule_id || '').toUpperCase()
  if (!WAIVE_DOOR_RULES.has(rid) && !WAIVE_ROOM_RULES.has(rid) && !WAIVE_UNIT_RULES.has(rid) && rid !== 'R16') {
    return { ok: false, reason: '该规则不是针对单个门或房间的检查，不能记为「此类不检查」口径' }
  }
  if (row.status === '未纳入检查' || row.status === '不检查') {
    return { ok: false, reason: '该项未纳入检查，不能记为「此类不检查」口径' }
  }
  if (resultItem?.check_rule_kind === 'waive') {
    return { ok: false, reason: '该项已按不适用口径判定' }
  }
  if (WAIVE_UNIT_RULES.has(rid)) {
    const rw = resultItem?.r10_waive
    if (!rw) {
      return { ok: false, reason: row.object_id === 'R10-unreliable' ? '户归组不可靠或非按户检查项，不能记为「此类不检查」口径' : '该户不属于缺项或无卧室原因，不能记为「此类不检查」口径' }
    }
    if (rw.eligible === true) {
      const featureDesc = rw.target_desc || ''
      if (!featureDesc) return { ok: false, reason: '无法提取户内对象特征，不能记为「此类不检查」口径' }
      return { ok: true, targetType: 'unit', featureDesc }
    }
    const block = rw.block_reason || ''
    if (block === 'area_only' && rw.reason_type === 'only_living') {
      return { ok: false, reason: '该户按兼起居最小套型面积仍不足或待核对，不能记为「此类不检查」口径' }
    }
    return { ok: false, reason: R10_BLOCK_REASONS[block] || '该户不符合记为「此类不检查」口径的条件' }
  }
  if (!layout) return { ok: false, reason: '没有可用的平面模型，无法提取对象特征' }

  const oid = row.object_id || ''
  const doorId = resultItem?.door_id || (rid === 'R4' ? oid : /^r(11|15|16)-/.test(oid) ? oid.slice(4) : '')
  if (WAIVE_DOOR_RULES.has(rid) || (rid === 'R16' && doorId && layout.doors.some(d => d.object_id === doorId))) {
    const ld = layout.doors.find(d => d.object_id === doorId)
    if (!ld) return { ok: false, reason: '没有找到对应的门对象，无法提取门两侧特征' }
    if (ld.uncertain || (ld.sides?.length ?? 0) < 2) {
      return { ok: false, reason: '该门至少一侧房间类别不确定或可信度不高，无法提取门两侧特征' }
    }
    const pairs: [string, string][] = []
    for (const s of ld.sides) {
      if (s.room === '室外' || s.room === '阳台/平台' || s.room === '柜体') {
        if (s.room === '柜体' && !ld.confirmed && !ld.check_rule) {
          return { ok: false, reason: '该门至少一侧可信度不高，无法提取门两侧特征' }
        }
        pairs.push([s.room, s.room])
      } else if (s.room) {
        const rm = layout.rooms.find(r => r.object_id === s.room)
        if (!rm || !HIGH_STATES.has(String(rm.state)) || !(rm.category || rm.name)) {
          return { ok: false, reason: '该门至少一侧房间类别不确定或可信度不高，无法提取门两侧特征' }
        }
        const cat = rm.category || rm.name || ''
        const orig = (rm.name || '').trim() || cat
        pairs.push([orig, cat])
      } else {
        return { ok: false, reason: '该门至少一侧未识别或不确定，无法提取门两侧特征' }
      }
    }
    const diff = pairs.some(([o, c]) => o !== c)
    const featureDesc = diff
      ? `${pairs[0][0]} ↔ ${pairs[1][0]}（按${pairs[0][1]} ↔ ${pairs[1][1]}归类）`
      : (() => { const sp = pairs.map(([, c]) => dispCat(c)).sort(); return `${sp[0]}↔${sp[1]}的门` })()
    return { ok: true, targetType: 'door', featureDesc }
  }

  if (rid === 'R16' && oid.startsWith('r16-')) {
    if (resultItem?.finding?.includes('类别不确定')) {
      return { ok: false, reason: '该房间类别未确定或可信度不高，无法提取房间特征' }
    }
    const roid16 = oid.slice(4)
    const rm16 = layout.rooms.find(r => r.object_id === roid16)
    const orig16 = (rm16?.name || '').trim()
    const cat16 = rm16?.category || '公共走道'
    const featureDesc = orig16 && cat16 && orig16 !== cat16 ? `${orig16}（按${cat16}归类）` : (row.object || '公共走道')
    return { ok: true, targetType: 'room', featureDesc }
  }

  const roid = rid === 'R14' && oid.startsWith('r14-') ? oid.slice(4) : oid
  const rm = layout.rooms.find(r => r.object_id === roid)
  if (!rm) return { ok: false, reason: '该检查项没有对应的单个房间，不能记为「此类不检查」口径' }
  if (!HIGH_STATES.has(String(rm.state)) || !(rm.category || rm.name)) {
    return { ok: false, reason: '该房间类别未确定或可信度不高，无法提取房间特征' }
  }
  const rOrig = (rm.name || '').trim()
  const rCat = rm.category || rOrig
  const rDesc = rOrig && rCat && rOrig !== rCat ? `${rOrig}（按${rCat}归类）` : dispCat(rCat || rOrig)
  return { ok: true, targetType: 'room', featureDesc: rDesc }
}

export function WaiveRule({ taskId, version, row, resultItem, layout, taskReadyError, onSaved, onUnauthorized, compact = false, onSend }: {
  onSend: SendFeedback
  taskId: string
  version?: number
  row: RevisionRow
  resultItem?: DrawingItem
  layout: DrawingLayout | null
  inProject?: boolean
  taskReadyError?: string
  onSaved: (t: DrawingTask) => void
  onUnauthorized?: () => void
  compact?: boolean
}) {
  const stale = useStale()
  const elig = useMemo(() => waiveTargetCheck(row, resultItem, layout, taskReadyError), [row, resultItem, layout, taskReadyError])
  const [open, setOpen] = useState(false)
  const [pendingNote, setPendingNote] = useState('')
  const [scope, setScope] = useState<RuleScope | ''>('')
  const [pvState, setPvState] = useState<PreviewState | undefined>(undefined)
  const [failConfirmed, setFailConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => { setOpen(false); setScope(''); setPvState(undefined); setFailConfirmed(false); setErr('') }, [taskId, version, row.rule_id, row.object_id])

  useEffect(() => {
    if (!open || !elig.ok) return
    let alive = true
    const key = `${row.rule_id}|${row.object_id}|${scope}|${version ?? ''}`
    setPvState({ key, loading: true, preview: null, error: '' })
    setFailConfirmed(false)
    previewCheckRule(taskId, {
      kind: 'waive',
      rule_id: row.rule_id,
      object_id: row.object_id,
      ...(scope ? { scope } : {}),
      ...(version != null ? { version } : {}),
    }).then(preview => {
      if (alive) setPvState({ key, loading: false, preview, error: '' })
    }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setPvState({ key, loading: false, preview: null, error: e instanceof ApiError ? e.message : '没有算到同类位置，请重试。' })
    })
    return () => { alive = false }
  }, [open, elig.ok, taskId, row.rule_id, row.object_id, scope, version, onUnauthorized])

  const pv: RulePreview | null = pvState?.preview ?? null
  const failCount = pv?.fail_count ?? (row.status === '问题' ? 1 : 0)
  const needFailConfirm = !!pv && failCount > 0

  const save = async () => {
    if (busy || !pv || (needFailConfirm && !failConfirmed)) return
    setBusy(true)
    setErr('')
    try {
      const t = await createCheckRule(taskId, {
        kind: 'waive',
        rule_id: row.rule_id,
        object_id: row.object_id,
        ...(scope ? { scope } : pv.scope ? { scope: pv.scope } : {}),
        ...(version != null ? { version } : {}),
        ...(needFailConfirm ? { confirm_fail: failConfirmed } : {}),
        ...(stale.base != null ? { base_version: stale.base } : {}),
      })
      setOpen(false)
      onSaved(t)
    } catch (e) {
      if (stale.report(e)) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setErr(e instanceof ApiError ? e.message : '网络异常，口径没有保存，请重试。')
    } finally { setBusy(false) }
  }

  return (
    <div className={'rl-waive' + (compact ? ' compact' : '')} data-testid="waive-rule" data-anno-keep>
      <FeedbackBox row={row} readOnly={false} onSend={async (r, v, n) => { await onSend(r, v, n); setOpen(false) }} compact={compact} onDisagree={elig.ok ? note => { setPendingNote(note); setOpen(true) } : undefined} />
      {open && <div className="rl-give rl-waive-panel" data-testid="waive-box">
        <div>同类以后也不检查？</div>
        <div className="small muted" data-testid="waive-feature">{elig.featureDesc}</div>
        {failCount > 0 && <div className="small a-error" data-testid="waive-fail-warn">原结论是问题，选「同类」后这些位置改为未发现问题</div>}
        {pvState?.loading && <div className="small muted" role="status">正在读取同类位置……</div>}
        {(err || pvState?.error) && <div role="alert" className="small a-error">{err || pvState?.error}</div>}
        <div className="rl-actions">
          <button className="btn btn-secondary btn-sm" data-testid="waive-submit" title="以后同类都不检查，可在查看口径撤销" disabled={busy || !pv} onClick={() => { if (needFailConfirm && !failConfirmed) setFailConfirmed(true); else void save() }}>{failConfirmed ? '确认改为未发现问题' : <><ActionIcon kind="same" />同类</>}</button>
          <button className="btn btn-ghost btn-sm" data-testid="waive-only" title="只标这一处为不认同" disabled={busy} onClick={async () => { setBusy(true); setErr(''); try { await onSend(row, 'disagree', pendingNote); setOpen(false) } catch (e) { setErr(e instanceof Error ? e.message : '反馈未保存，请重试') } finally { setBusy(false) } }}><ActionIcon kind="only" />仅此处</button>
        </div>
      </div>}
    </div>
  )
}
