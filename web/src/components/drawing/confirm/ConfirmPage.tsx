import { useWindowWork } from '../../../keepAlive'
// 确认功能格局页（阶段 3 任务 ②，画板 Ⓑ）：整套图一块画布（图名下拉"跳到这张平面"，不按图名分标签、没有"同上"），
// 点房间 / 门打开卡片逐个确认，右上"确认进度"卡片按图名分组列出待确认项；改动先存在前端，点"确认，开始审查"时一次提交完整确认集合。
// 房间状态、识别依据、类别清单、不可编辑原因、候选房间、依赖的规则都取自接口 /layout，前端不推算。
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiError, confirmDrawing, getDrawingCanvas, getDrawingLayout, getDrawingTask, getDrawingWalls, skipDrawingConfirm, staleOf } from '../../../api'
import { StaleDialog, useViewer } from '../../../collab'
import type { BoundaryError, CanvasInfo, ConfirmBody as ConfirmReq, DrawingLayout, DrawingTask, DroppedEdit, LayoutDoor, LayoutRoom, PolygonAdd, Ring } from '../../../types'
import { FloatCard, FloatSection } from '../../FloatCard'
import { FileName } from '../FileName'
import { PlanCanvas, type CanvasTool, type CvEmptyView, type PlanCanvasHandle } from '../canvas/PlanCanvas'
import { ToolAddRoom, ToolDoor, ToolEdit, ToolMerge, ToolPan, ToolSelect, ToolSplit } from '../canvas/toolIcons'
import { ViewSelect } from '../canvas/ViewSelect'
import { bboxOf } from '../canvas/viewport'
import { BoundaryLayer, type LiveEdit, type SplitPending } from './BoundaryLayer'
import { AddRoomLayer, OverlapHatch, blockedOverlap, insideBox, overlapText } from './AddRoomLayer'
import { adjustChanges, effectiveRooms, geomBlockedWhy, mergeChanges, originalOf, originalOutline, overlapsFor, restoreChanges, splitChanges } from './boundary'
import { usePreviews, type PreviewSpec } from '../rules/usePreviews'
import { CardAction, DoorCard, RoomCard } from './Cards'
import {
  additions, applyAction, geomKey, canGiveDoorRule, canGiveRule, cvDoor, cvRoom, doorShow, draftEquals, draftFromLayout, entryEquals, EVAC_CATS, isGenerated, isPendingDoor, isPendingRoom, rebaseDraft, roomOption, roomShow, submittedAddIds, toBody, willRebuild, withRules,
  type Action, type Change, type Draft, type GeomOp, type DoorEntry, type RoomEntry, type RuleDrafts, type RuleMark,
} from './draft'
import { ADJACENT_MM, areaM2, connected, pointInRing, shortSideM, splitRing, type Pt, type SnapSource } from './geom'

/** 确认页的工具栏（边界三件工具：任务 ⑤b），文案取画板 Ⓑ、Ⓒ */
const TOOLS: CanvasTool[] = [
  { key: 'select', label: '选择工具', icon: <ToolSelect /> },
  { key: 'pan', label: '拖动画布', icon: <ToolPan /> },
  { key: 'edit', label: '调整边界（右键可增删端点，按住 Shift 锁定水平或垂直）', icon: <ToolEdit /> },
  { key: 'split', label: '切分（按住 Shift 锁定水平或垂直）', icon: <ToolSplit /> },
  { key: 'merge', label: '合并房间', icon: <ToolMerge /> },
  { key: 'add', label: '新增房间', icon: <ToolAddRoom /> },
  { key: 'door', label: '门的两侧', icon: <ToolDoor /> },
]
type RuleError = { kind: 'room' | 'door'; object_id: string; view_id?: string; label?: string; message: string }

function Legend() {
  return (
    <>
      <span className="lg"><span className="sw sw-sure" />确定</span>
      <span className="lg"><span className="sw sw-guess" />推测</span>
      <span className="lg"><span className="sw sw-ai" />AI 推测</span>
      <span className="lg"><span className="sw sw-unknown" />未识别</span>
      <span className="lg"><span className="sw sw-confirmed" />你已确认</span>
      <span className="lg"><span className="dotdoor" />门的两侧不确定</span>
    </>
  )
}

type Sel = { kind: 'room' | 'door'; id: string } | null
type Load = { kind: 'loading' } | { kind: 'error'; message: string } | { kind: 'ready'; canvas: CanvasInfo; layout: DrawingLayout }

export function DrawingConfirmPage({ task, windowName, backLabel, mode = 'first', onBack, onSubmitted, onSkipped, onTaskRefreshed, onUnauthorized }: {
  task: DrawingTask
  windowName?: string
  /** first：识别完成后第一次确认（可"跳过确认"）；again：结果页"回到功能格局修改"（已有判定版本，没有"跳过确认"） */
  mode?: 'first' | 'again'
  /** "‹ 返回项目" / "‹ 返回首页" */
  backLabel: string
  onBack: () => void
  /** 提交成功：参数是接口返回的新版本任务 */
  onSubmitted: (t: DrawingTask) => void
  onSkipped: () => void
  /** 阶段 5：冲突后"刷新查看对方的修改"重读了这份图纸：参数是最新一版的任务（外层据此更新页面所用的任务详情） */
  onTaskRefreshed?: (t: DrawingTask) => void
  onUnauthorized: () => void
}) {
  const taskId = task.task_id
  const [load, setLoad] = useState<Load>({ kind: 'loading' })
  useEffect(() => {
    let alive = true
    Promise.all([getDrawingCanvas(taskId), getDrawingLayout(taskId)]).then(([canvas, layout]) => {
      if (alive) setLoad({ kind: 'ready', canvas, layout })
    }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setLoad({ kind: 'error', message: e instanceof ApiError ? e.message : '读取识别结果失败，请稍后重试' })
    })
    return () => { alive = false }
  }, [taskId, onUnauthorized])

  if (load.kind === 'loading') return <div className="page-body"><div className="page-inner"><div className="muted small" role="status" data-testid="confirm-loading">正在读取识别结果……</div></div></div>
  if (load.kind === 'error') {
    return (
      <div className="page-body" data-testid="confirm-error-page"><div className="page-inner" style={{ maxWidth: 760 }}>
        <div className="box" role="alert"><h4>没有读到识别结果</h4><div data-testid="confirm-load-error">{load.message}</div>
          <button type="button" className="btn btn-secondary" style={{ alignSelf: 'flex-start' }} onClick={onBack}>{backLabel}</button></div>
      </div></div>
    )
  }
  return <ConfirmBody key={taskId} task={task} windowName={windowName} canvas={load.canvas} layout0={load.layout} backLabel={backLabel} mode={mode} onBack={onBack} onSubmitted={onSubmitted} onSkipped={onSkipped} onTaskRefreshed={onTaskRefreshed} onUnauthorized={onUnauthorized} />
}

function ConfirmBody({ task, windowName, canvas, layout0, backLabel, mode, onBack, onSubmitted, onSkipped, onTaskRefreshed, onUnauthorized }: {
  task: DrawingTask; windowName?: string; canvas: CanvasInfo; layout0: DrawingLayout; backLabel: string; mode: 'first' | 'again'
  onBack: () => void; onSubmitted: (t: DrawingTask) => void; onSkipped: () => void; onTaskRefreshed?: (t: DrawingTask) => void; onUnauthorized: () => void
}) {
  const taskId = task.task_id
  // 阶段 5：识别结果（/layout）放在状态里，冲突后"刷新查看对方的修改"时换成最新的，用户还没提交的修改套到新版本上（rebaseDraft）
  const [layout, setLayout] = useState(layout0)
  const [baseVersion, setBaseVersion] = useState<number | undefined>(task.latest_version)
  const [stale, setStale] = useState<{ by: string; message: string } | null>(null)
  const [staleBusy, setStaleBusy] = useState(false)
  const [refreshNote, setRefreshNote] = useState('')
  const initial = useMemo(() => draftFromLayout(layout), [layout])
  const [draft, setDraft] = useState<Draft>(initial)
  const [hist, setHist] = useState<Record<string, { undo: Action[]; redo: Action[] }>>({})
  const [addView, setAddView] = useState('')
  const [tool, setTool] = useState('select')
  const [note, setNote] = useState('')
  const [live, setLive] = useState<LiveEdit | null>(null)
  const [splitP, setSplitP] = useState<SplitPending | null>(null)
  const [mergeIds, setMergeIds] = useState<string[]>([])
  const [mergeCat, setMergeCat] = useState('')
  const [bErrors, setBErrors] = useState<BoundaryError[]>([])
  const [walls, setWalls] = useState<Record<string, SnapSource | null>>({})
  const [sel, setSel] = useState<Sel>(null)
  const [panelOpen, setPanelOpen] = useState(true)
  const [busy, setBusy] = useState<'' | 'submit' | 'skip'>('')
  useWindowWork('drawing:' + taskId, !!busy)
  const [error, setError] = useState('')
  const [flash, setFlash] = useState<Set<string>>(new Set())
  const [centerView, setCenterView] = useState('')
  const cv = useRef<PlanCanvasHandle>(null)
  // 阶段 4（第 48 条 B）：勾选了"记为核对口径"的房间 / 门（默认不勾选；提交确认时才保存）与取消的口径预填
  const [ruleDrafts, setRuleDrafts] = useState<RuleDrafts>({})
  const [ruleCancelled, setRuleCancelled] = useState<Set<string>>(new Set())
  const [doorRuleDrafts, setDoorRuleDrafts] = useState<RuleDrafts>({})
  const [doorRuleCancelled, setDoorRuleCancelled] = useState<Set<string>>(new Set())
  const [roomInputs, setRoomInputs] = useState<Record<string, string>>({})
  const [doorInputs, setDoorInputs] = useState<Record<string, { sides: [string, string]; open: string }>>({})
  const [ruleErrors, setRuleErrors] = useState<RuleError[]>([])
  const viewer = useViewer()
  const storagePrefix = `confirm-draft:${viewer?.uid ?? 'local'}:${taskId}:`
  const storageKey = `${storagePrefix}${baseVersion ?? 0}:${task.confirm?.status}`
  const [restored, setRestored] = useState(false)
  const savedDone = useRef(false)
  const clearSaved = () => {
    try { for (const k of Object.keys(localStorage)) if (k.startsWith(storagePrefix)) localStorage.removeItem(k) } catch { /* 本地存储不可用时仍允许切换 */ }
  }
  useEffect(() => {
    try {
      const raw = localStorage.getItem(storageKey)
      if (raw) {
        const s = JSON.parse(raw)
        if (s.draft?.rooms && s.draft?.doors && s.draft?.geom) {
          setDraft(s.draft); setHist(s.hist ?? {}); setRuleDrafts(s.ruleDrafts ?? {}); setDoorRuleDrafts(s.doorRuleDrafts ?? {})
          setRuleCancelled(new Set(s.ruleCancelled ?? [])); setDoorRuleCancelled(new Set(s.doorRuleCancelled ?? []))
          setRoomInputs(s.roomInputs ?? {}); setDoorInputs(s.doorInputs ?? {})
          setRefreshNote('已恢复你上次未提交的确认改动'); setRestored(true)
        }
      } else if (Object.keys(localStorage).some(k => k.startsWith(storagePrefix))) {
        clearSaved(); setRefreshNote('这张图纸已被更新，你上次未提交的改动没有恢复')
      }
    } catch { /* 忽略不可用或损坏的草稿 */ }
    // 每次挂载只恢复一次，避免写入覆盖正在编辑的草稿。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const cancelRuleError = (kind: 'room' | 'door', id: string) => {
    const setter = kind === 'room' ? setRuleDrafts : setDoorRuleDrafts
    setter(m => { const n = { ...m }; delete n[id]; return n })
    setRuleErrors(es => es.filter(e => e.object_id !== id || e.kind !== kind))
    if (ruleErrors.length === 1) setError('')
    setFlash(ids => { const next = new Set(ids); next.delete(id); return next })
  }

  // 勾选了的口径：类别随这间房 / 这扇门在草稿里的确认值；预览同结果页的同一个接口
  const deletedIds = useMemo(() => new Set(Object.values(draft.geom).filter(op => op.t === 'delete').map(op => op.oid)), [draft.geom])
  const doorEntries = useMemo(() => Object.fromEntries(Object.entries(draft.doors).filter(([, e]) =>
    ![...e.sides, e.opens_to ?? ''].some(id => deletedIds.has(id))
  )), [draft.doors, deletedIds])
  const validRules = Object.keys(ruleDrafts).filter(id => { const e = draft.rooms[id]; return !deletedIds.has(id) && !!e && !EVAC_CATS.has(e.category) })
  const validDoorRules = Object.keys(doorRuleDrafts).filter(id => !!doorEntries[id])
  const draftRoomsForDoor = useMemo(() => Object.entries(draft.rooms).map(([object_id, x]) => ({ object_id, category: x.category })), [draft.rooms])
  const specs: PreviewSpec[] = [
    ...validRules.map(id => ({ id, objectId: id, category: draft.rooms[id].category, scope: ruleDrafts[id].scope, enabled: true })),
    ...validDoorRules.map(id => ({
      id,
      kind: 'door' as const,
      objectId: id,
      category: 'door',
      sides: draft.doors[id].sides,
      rooms: draftRoomsForDoor,
      scope: doorRuleDrafts[id].scope,
      enabled: true,
    })),
  ]
  const previews = usePreviews(taskId, specs, onUnauthorized)
  const roomCleanupReady = useRef(false)
  const doorCleanupReady = useRef(false)
  // 房间 / 门不再有确认（取消确认 / 撤销）时，勾选一并去掉
  useEffect(() => {
    if (!roomCleanupReady.current) { roomCleanupReady.current = true; return }
    setRuleDrafts(m => { const bad = Object.keys(m).filter(id => !draft.rooms[id]); if (!bad.length) return m; const n = { ...m }; for (const id of bad) delete n[id]; return n })
  }, [draft.rooms])
  useEffect(() => {
    if (!doorCleanupReady.current) { doorCleanupReady.current = true; return }
    setDoorRuleDrafts(m => { const bad = Object.keys(m).filter(id => !draft.doors[id]); if (!bad.length) return m; const n = { ...m }; for (const id of bad) delete n[id]; return n })
  }, [draft.doors])

  const rooms = useMemo(() => effectiveRooms(layout, draft, initial), [layout, draft, initial])
  // 按核对口径显示的房间：项目里已有生效口径的预填（/layout 的 check_rule，可取消）+ 勾选后预览命中的这份图纸里的其他房间（还没保存）；用户逐个改过的不再标
  const ruleMarks = useMemo(() => {
    const m = new Map<string, RuleMark>()
    for (const r of rooms) {
      if (draft.rooms[r.object_id] || isGenerated(r)) continue
      if (r.check_rule && !ruleCancelled.has(r.object_id)) m.set(r.object_id, { name: r.check_rule.name, category: r.check_rule.category || r.category || '', text: r.check_rule.text, why: r.why, saved: true, ruleId: r.check_rule.rule_id })
    }
    for (const [src, st] of Object.entries(previews)) {
      const pv = st.preview
      if (!pv || pv.kind === 'door') continue
      for (const a of pv.applied) {
        if (a.is_source || a.room_object_id === src || (a.task_id && a.task_id !== taskId) || m.has(a.room_object_id) || draft.rooms[a.room_object_id]) continue
        m.set(a.room_object_id, { name: draft.rooms[src]?.name, category: pv.category, text: pv.text, why: `按你的核对口径：${pv.text}（提交确认时保存）`, saved: false })
      }
    }
    return m
  }, [rooms, draft, ruleCancelled, previews, taskId])
  const deletedRooms = useMemo(() => [...deletedIds].flatMap(id => {
    const room = originalOf(layout, id)
    return room ? [room] : []
  }), [layout, deletedIds])
  const affectedDoors = useMemo(() => new Set(layout.doors.filter(d =>
    [...(d.recognized_sides ?? []), ...d.sides.map(s => s.room)].some(id => id && deletedIds.has(id))
  ).map(d => d.object_id)), [layout.doors, deletedIds])
  const shownDoors = useMemo(() => layout.doors.map(d => {
    if (!affectedDoors.has(d.object_id)) return d
    if (doorEntries[d.object_id]) return d
    const recognized = d.recognized_sides ?? d.sides.map(s => s.room)
    return { ...d, editable: true, uncertain: true, confirmed: false, carried: false, opens_to: undefined, check_rule: undefined,
      recognized_sides: undefined, recognized_opens_to: undefined,
      side_candidates: [...new Set([...(d.side_candidates ?? []), ...rooms.filter(r => r.view_id === d.view_id).map(r => r.object_id)])].filter(id => !deletedIds.has(id)),
      sides: d.sides.map((s, i) => (deletedIds.has(s.room ?? '') || deletedIds.has(recognized[i] ?? '')) ? { room: null, category: null } : s) }
  }), [layout.doors, affectedDoors, deletedIds, rooms, doorEntries])
  const doorRuleMarks = useMemo(() => {
    const m = new Map<string, RuleMark>()
    for (const d of shownDoors) {
      if (affectedDoors.has(d.object_id)) continue
      if (draft.doors[d.object_id]) continue
      if (d.check_rule && !doorRuleCancelled.has(d.object_id)) {
        m.set(d.object_id, {
          category: d.check_rule.category,
          text: d.check_rule.text,
          why: d.check_rule.why || `门两侧按你的核对口径：${d.check_rule.text}`,
          saved: true,
          ruleId: d.check_rule.rule_id,
          sides: d.sides.map(s => s.room),
        })
      }
    }
    for (const [src, st] of Object.entries(previews)) {
      const pv = st.preview
      if (!pv || pv.kind !== 'door') continue
      for (const a of pv.applied) {
        const oid = a.door_object_id ?? a.room_object_id
        if (a.is_source || oid === src || (a.task_id && a.task_id !== taskId) || m.has(oid) || draft.doors[oid]) continue
        m.set(oid, { name: draft.rooms[src]?.name, category: pv.category, text: pv.text, why: `门两侧按你的核对口径：${pv.text}（提交确认时保存）`, saved: false })
      }
    }
    return m
  }, [shownDoors, affectedDoors, draft.doors, doorRuleCancelled, previews, taskId])
  const roomById = useMemo(() => new Map([...(layout.origin_rooms ?? []), ...rooms, ...deletedRooms].map(r => [r.object_id, r])), [layout, rooms, deletedRooms])
  const doorById = useMemo(() => new Map(shownDoors.map(d => [d.object_id, d])), [shownDoors])
  const viewTitle = useMemo(() => new Map(layout.views.map(v => [v.view_id, v.title])), [layout])
  const dirty = !draftEquals(draft, initial) || Object.keys(ruleDrafts).length > 0 || ruleCancelled.size > 0 || Object.keys(doorRuleDrafts).length > 0 || doorRuleCancelled.size > 0

  useEffect(() => {
    if (savedDone.current) return
    try {
      if (dirty || Object.keys(roomInputs).length || Object.keys(doorInputs).length) localStorage.setItem(storageKey, JSON.stringify({ draft, hist, roomInputs, doorInputs, ruleDrafts, doorRuleDrafts, ruleCancelled: [...ruleCancelled], doorRuleCancelled: [...doorRuleCancelled] }))
      else localStorage.removeItem(storageKey)
    } catch { /* 存储失败不阻断操作 */ }
  }, [draft, hist, roomInputs, doorInputs, ruleDrafts, doorRuleDrafts, ruleCancelled, doorRuleCancelled, dirty, storageKey])

  const selViewId = sel ? (sel.kind === 'room' ? roomById.get(sel.id)?.view_id : doorById.get(sel.id)?.view_id) : undefined
  const curView = selViewId || centerView || layout.views[0]?.view_id || ''
  const onViewport = useCallback((info: { center: [number, number] }) => {
    const [x, y] = info.center
    let best = '', bestD = Infinity
    for (const v of canvas.views) {
      const b = v.box
      if (x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3]) { best = v.view_id; break }
      const d = Math.hypot((b[0] + b[2]) / 2 - x, (b[1] + b[3]) / 2 - y)
      if (d < bestD) { bestD = d; best = v.view_id }
    }
    setCenterView(prev => (prev === best ? prev : best))
  }, [canvas.views])

  const commitMany = (viewId: string, changes: Change[]) => {
    const real = changes.filter(c => !entryEquals(c.before, c.after))
    if (!real.length) return
    const a: Action = { viewId, changes: real }
    setDraft(d => applyAction(d, a, 'after'))
    setHist(h => ({ ...h, [viewId]: { undo: [...(h[viewId]?.undo ?? []), a], redo: [] } }))
    setError('')
    setBErrors([])
    setFlash(new Set())
  }
  const commit = (kind: 'room' | 'door', id: string, viewId: string, after: RoomEntry | DoorEntry | null) => {
    const before = (kind === 'room' ? draft.rooms[id] : draft.doors[id]) ?? null
    commitMany(viewId, [{ kind, id, before, after } as Change])
  }
  const undo = () => {
    setNote('')
    const a = hist[curView]?.undo.at(-1)
    if (!a) return
    setDraft(d => applyAction(d, a, 'before'))
    setHist(h => ({ ...h, [curView]: { undo: h[curView].undo.slice(0, -1), redo: [...h[curView].redo, a] } }))
    setSplitP(null); setMergeIds([])
  }
  const redo = () => {
    setNote('')
    const a = hist[curView]?.redo.at(-1)
    if (!a) return
    setDraft(d => applyAction(d, a, 'after'))
    setHist(h => ({ ...h, [curView]: { undo: [...h[curView].undo, a], redo: h[curView].redo.slice(0, -1) } }))
  }

  // 边界编辑：选中房间所在这张平面的墙线与门点（吸附用），按视图取一次
  const selRoomView = tool === 'add' ? addView : tool === 'edit' && sel?.kind === 'room' ? roomById.get(sel.id)?.view_id : undefined
  useEffect(() => {
    if (!selRoomView || selRoomView in walls) return
    let alive = true
    getDrawingWalls(taskId, selRoomView).then(w => { if (alive) setWalls(m => ({ ...m, [selRoomView]: { walls: w.walls, doors: w.doors } })) })
      .catch(() => { if (alive) setWalls(m => ({ ...m, [selRoomView]: null })) })      // 取不到墙线时不吸附，照用户画的算
    return () => { alive = false }
  }, [selRoomView, taskId, walls])
  const resetTool = (t: string) => {
    if (t === 'add') { setAddView(centerView || curView); setSel(null) }
    setTool(t); setNote(''); setLive(null); setSplitP(null); setMergeIds([]); setMergeCat('') }
  const setGeom = (view: string, op: GeomOp) => {
    const id = geomKey(op)
    commitMany(view, [{ kind: 'geom', id, before: draft.geom[id] ?? null, after: op }])
  }
  const addRoom = (value: PolygonAdd) => {
    const order = Math.max(0, ...additions(draft.geom).filter(op => op.value.view_id === value.view_id).map(op => op.order)) + 1
    const oid = `${value.view_id}-a${order}`
    setGeom(value.view_id, { t: 'add', oid, order, value })
    resetTool('select'); setSel({ kind: 'room', id: oid })
  }
  const deleteRoom = (r: LayoutRoom) => {
    const oid = r.object_id
    const id = `del:${oid}`
    const changes: Change[] = [{ kind: 'geom', id, before: null, after: { t: 'delete', oid } }]
    setDoorInputs(inputs => Object.fromEntries(Object.entries(inputs).filter(([, value]) => !value.sides.includes(oid) && value.open !== oid)))
    commitMany(r.view_id, changes)
  }
  const onAdjust = (oid: string, outline: Ring, neighbors: { oid: string; outline: Ring }[]) => {
    const r = roomById.get(oid)
    if (!r) return
    const op = draft.geom[`new:${oid}`]
    if (op?.t === 'add') {
      const box = layout.views.find(v => v.view_id === r.view_id)?.box ?? canvas.views.find(v => v.view_id === r.view_id)?.box
      if (!box || !outline.every(p => insideBox(p, box))) { setNote('房间要画在一张平面图里'); return }
      if (areaM2(outline) < 1) { setNote('房间面积至少 1 m²'); return }
      if (blockedOverlap(overlapsFor(outline, rooms, r.view_id, oid))) { setNote('不能与已修改边界或另一个新增房间重叠超过 0.5 m²'); return }
      setNote('')
      setGeom(r.view_id, { ...op, value: { view_id: r.view_id, outline, category: op.value.category, name: op.value.name } })
      return
    }
    const edits = [{ oid, outline }, ...neighbors]
    if (edits.some(edit => overlapsFor(edit.outline, rooms.filter(r => r.boundary_edit?.kind === 'add'), r.view_id).some(hit => hit.area > 0.5))) {
      setNote('不能与新增房间重叠超过 0.5 m²'); return
    }
    setNote('')
    commitMany(r.view_id, [oid, ...neighbors.map(n => n.oid)].flatMap(id => {
      const o = id === oid ? outline : neighbors.find(n => n.oid === id)!.outline
      return adjustChanges(draft, id, o, originalOutline(layout, id))
    }))
  }
  const onSplitLine = (a: Pt, b: Pt) => {
    const mid: Pt = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
    const room = rooms.find(r => (r.outlines ?? [r.outline]).some(o => pointInRing(mid, o)))
    if (!room) { setNote('切线要画在一个房间里（线的中点要落在房间内）'); return }
    if (isGenerated(room) || room.outlines) { setNote(geomBlockedWhy(room)); return }
    if (overlapsFor(room.outline, rooms.filter(r => r.boundary_edit?.kind === 'add'), room.view_id).some(hit => hit.area > 0.5)) {
      setNote('请先处理与新增房间重叠的部分，再切分'); return
    }
    const parts = splitRing(room.outline, a, b)
    if (!parts) { setNote('切线要从房间的一侧穿到另一侧（正好穿过边界两次），请重画'); return }
    setNote('')
    setSel({ kind: 'room', id: room.object_id })
    setSplitP({ roomId: room.object_id, line: [a, b], parts, cats: ['', ''] })
  }
  const confirmSplit = () => {
    if (!splitP || !splitP.cats[0] || !splitP.cats[1]) return
    const r = roomById.get(splitP.roomId)
    if (!r) return
    commitMany(r.view_id, splitChanges(draft, r.object_id, splitP.parts.map((o, i) => ({ outline: o, category: splitP.cats[i] }))))
    setSplitP(null); setSel(null)
  }
  const mergeRooms = mergeIds.map(id => roomById.get(id)).filter((r): r is LayoutRoom => !!r)
  const mergeOk = mergeRooms.length >= 2 && connected(mergeRooms.map(r => r.outlines ?? [r.outline]), ADJACENT_MM)
  const confirmMerge = () => {
    if (mergeRooms.some(r => overlapsFor(r.outline, rooms.filter(x => x.boundary_edit?.kind === 'add'), r.view_id).some(hit => hit.area > 0.5))) {
      setNote('请先处理与新增房间重叠的部分，再合并'); return
    }
    if (!mergeOk || !mergeCat) return
    commitMany(mergeRooms[0].view_id, mergeChanges(draft, mergeIds, mergeCat, mergeRooms.map(r => r.outline), mergeIds.map(id => originalOutline(layout, id))))
    setMergeIds([]); setMergeCat(''); setSel(null)
  }
  const restore = (r: LayoutRoom) => { setNote(''); commitMany(r.view_id, restoreChanges(draft, r.object_id, r.boundary_edit?.from)); setSel(null) }

  // 画布数据
  const cvRooms = useMemo(() => rooms.map(r => cvRoom(r, draft.rooms[r.object_id], flash.has(r.object_id), ruleMarks.get(r.object_id))), [rooms, draft, flash, ruleMarks])
  const cvDoors = useMemo(() => shownDoors.map(d => cvDoor(d, doorEntries[d.object_id], flash.has(d.object_id), doorRuleMarks.get(d.object_id))), [shownDoors, doorEntries, flash, doorRuleMarks])
  const emptyViews: CvEmptyView[] = useMemo(() => layout.views.filter(v => v.plan_status !== '可处理' && v.box).map(v => ({
    view_id: v.view_id, title: v.title, box: v.box!, text: `这张平面没有建出平面模型${v.plan_reason ? `（${v.plan_reason}）` : ''}`,
  })), [layout])

  // 确认进度：待确认项按图名分组；整套图统计
  const pending = useMemo(() => {
    const out: { kind: 'room' | 'door'; id: string; viewId: string; text: string; tag: string; tagCls: string }[] = []
    for (const r of rooms) {
      if (!isPendingRoom(r, draft.rooms[r.object_id], ruleMarks.get(r.object_id))) continue
      const s = roomShow(r, draft.rooms[r.object_id], ruleMarks.get(r.object_id))
      const nm = s.name || (s.state === '未识别' ? '无名称房间' : s.category || '无名称房间')
      out.push({ kind: 'room', id: r.object_id, viewId: r.view_id, text: `${r.unit ? r.unit + ' · ' : ''}${nm}${s.state !== '未识别' && s.category && s.name ? `（${s.category}）` : ''}`, tag: s.state, tagCls: s.state === '推测' ? 'guess' : s.state === 'AI 推测' ? 'ai' : 'unknown' })
    }
    for (const d of shownDoors) {
      if (!isPendingDoor(d, doorEntries[d.object_id], doorRuleMarks.get(d.object_id))) continue
      out.push({ kind: 'door', id: d.object_id, viewId: d.view_id, text: affectedDoors.has(d.object_id) ? '这扇门连着你删除的房间，请确认这一侧是什么' : '这扇门连接哪两个房间', tag: '门的两侧', tagCls: 'door' })
    }
    return out
  }, [shownDoors, rooms, draft, doorEntries, ruleMarks, doorRuleMarks, affectedDoors])
  const groups = layout.views.map(v => ({ view: v, items: pending.filter(p => p.viewId === v.view_id) })).filter(g => g.items.length > 0)
  const confirmedN = Object.keys(draft.rooms).filter(id => !deletedIds.has(id)).length + Object.keys(doorEntries).length + additions(draft.geom).length
  const sureN = rooms.filter(r => roomShow(r, draft.rooms[r.object_id], ruleMarks.get(r.object_id)).state === '确定').length

  const jumpTo = (kind: 'room' | 'door', id: string) => {
    setSel({ kind, id })
    if (kind === 'room') {
      const r = roomById.get(id)
      if (r) { const b = bboxOf(r.outline); const w = b[2] - b[0], h = b[3] - b[1]; cv.current?.focusBox([b[0] - w, b[1] - h, b[2] + w, b[3] + h]) }
    } else {
      const d = doorById.get(id)
      if (d) cv.current?.focusPoint(d.x, d.y, 4000)
    }
  }

  const labelOf = (id: string | null) => {
    if (!id) return '未识别'
    if (id === '室外' || id === '柜体') return id
    if (id === '阳台/平台') return '阳台 / 平台'
    const r = roomById.get(id)
    return r ? roomOption(r, draft.rooms[id]) : id
  }
  const ruleErrorLabel = (e: RuleError) => {
    if (e.label) return e.label
    const room = roomById.get(e.object_id)
    const door = doorById.get(e.object_id)
    const title = viewTitle.get(e.view_id || room?.view_id || door?.view_id || '') || '这张平面'
    if (e.kind === 'door') {
      const show = door && doorShow(door, draft.doors[e.object_id], doorRuleMarks.get(e.object_id))
      const side = (id: string | null | undefined) => !id ? '未识别' : roomById.has(id) || ['室外', '阳台/平台', '柜体'].includes(id) ? labelOf(id) : '未识别房间'
      return `${title} · ${side(show?.sides[0])} ↔ ${side(show?.sides[1])} 的门`
    }
    const show = room && roomShow(room, draft.rooms[e.object_id], ruleMarks.get(e.object_id))
    return `${title} · ${room?.unit ? room.unit + ' · ' : ''}${show?.name || show?.category || '未识别房间'}`
  }

  // 提交 / 跳过
  const fail = (e: unknown) => {
    if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
    if (e instanceof ApiError && e.code === 'invalid_boundary') {
      // 边界修改不合规（422）：按 errors[] 高亮对象并显示原因，草稿保留
      const errors = (Array.isArray(e.extra.errors) ? e.extra.errors : []) as BoundaryError[]
      const displayIds = new Map([...submittedAddIds(draft.geom)].map(([local, submitted]) => [submitted, local]))
      const errs = errors.map(x => ({
        ...x, object_id: x.object_id && (displayIds.get(x.object_id) ?? x.object_id),
        message: x.code === 'outside_view' ? '房间要画在一张平面图里' : x.code === 'add_category' ? '新增的房间要选类别' : x.message,
      }))
      setBErrors(errs)
      setError('边界修改不能提交，请按下面的提示改：')
      const ids = new Set<string>()
      for (const x of errs) {
        if (x.object_id) {
          ids.add(x.object_id)
          for (const r of rooms) {
            const f = r.boundary_edit?.from
            if (f === x.object_id || (Array.isArray(f) && f.includes(x.object_id))) ids.add(r.object_id)
          }
        }
        if (x.other) ids.add(x.other)
        if (x.door) ids.add(x.door)
      }
      setFlash(ids)
      const pt = errs.find(x => x.point && x.point[0] != null)?.point
      const first = [...ids].find(id => roomById.has(id))
      if (pt) cv.current?.focusPoint(pt[0], pt[1], 4000)
      else if (first) jumpTo('room', first)
    } else if (e instanceof ApiError && e.code === 'invalid_rule' && Array.isArray(e.extra.errors)) {
      const es = (e.extra.errors as RuleError[]).map(x => ({ ...x, message: x.message.split(x.object_id).join('此处') }))
      setRuleErrors(es); setError(`有 ${es.length} 处核对口径不能保存`); setFlash(new Set(es.map(x => x.object_id)))
    } else if (e instanceof ApiError) {
      setError(e.message)
      const errs = Array.isArray(e.extra.errors) ? (e.extra.errors as unknown[]).map(String) : [e.message]
      const ids = [...rooms.map(r => r.object_id), ...layout.doors.map(d => d.object_id)].filter(id => errs.some(t => t.includes(id)))
      setFlash(new Set(ids))
      const first = ids[0]
      if (first && roomById.has(first)) jumpTo('room', first)
      else if (first && doorById.has(first)) jumpTo('door', first)
    } else setError('提交失败，请稍后重试')
  }
  /** 提交体：完整确认集合 + 勾选的核对口径（rules）与取消的口径预填（exclude_rules）；没有口径时与原来逐字节相同 */
  const requestBody = (): ConfirmReq => withRules(toBody(draft),
    [
      ...validRules.map(id => { const sc = ruleDrafts[id].scope || previews[id]?.preview?.scope; return { object_id: id, category: draft.rooms[id].category, ...(draft.rooms[id].name ? { name: draft.rooms[id].name } : {}), ...(sc ? { scope: sc } : {}) } }),
      ...validDoorRules.map(id => { const sc = doorRuleDrafts[id].scope || previews[id]?.preview?.scope; return { kind: 'door' as const, object_id: id, ...(sc ? { scope: sc } : {}) } }),
    ],
    [
      ...[...ruleCancelled].filter(id => !deletedIds.has(id)).map(id => ({ rule_id: layout.rooms.find(r => r.object_id === id)?.check_rule?.rule_id, object_id: id })).map(x => (x.rule_id ? x : { object_id: x.object_id })),
      ...[...doorRuleCancelled].filter(id => !affectedDoors.has(id)).map(id => ({ rule_id: layout.doors.find(d => d.object_id === id)?.check_rule?.rule_id, object_id: id })).map(x => (x.rule_id ? x : { object_id: x.object_id })),
    ])
  const submit = async () => {
    setBusy('submit'); setError('')
    try { const t = await confirmDrawing(taskId, requestBody(), baseVersion); savedDone.current = true; clearSaved(); onSubmitted(t) } catch (e) {
      const st = staleOf(e)
      if (st) setStale(st)         // 已被别人改过：不写库，弹冲突对话框（草稿保留）
      else fail(e)
    } finally { setBusy('') }
  }
  /** 冲突对话框"刷新查看对方的修改"：重读任务与识别结果；你还没提交的修改里对象还在的保留，不在的丢弃并提示 */
  const refreshStale = async () => {
    if (!stale) return
    setStaleBusy(true)
    try {
      const [nt, nl] = await Promise.all([getDrawingTask(taskId), getDrawingLayout(taskId)])
      const r = rebaseDraft(draft, initial, nl)
      const keptRules = Object.keys(ruleDrafts).filter(id => !!r.draft.rooms[id]).length + ruleCancelled.size
        + Object.keys(doorRuleDrafts).filter(id => !!r.draft.doors[id]).length + doorRuleCancelled.size
      setLayout(nl); setDraft(r.draft); setHist({}); setBErrors([]); setError(''); setFlash(new Set()); setSplitP(null); setMergeIds([])
      setBaseVersion(nt.latest_version)
      const n = r.kept + keptRules
      setRefreshNote(`已刷新为 ${stale.by} 的最新版本${n ? `；你的 ${n} 处修改仍在编辑中，可以再提交` : ''}。${r.dropped ? `有 ${r.dropped} 处修改对应的对象已变化，请重新确认。` : ''}`)
      setStale(null)
      onTaskRefreshed?.(nt)
    } catch (e) {
      setStale(null)
      if (e instanceof ApiError && e.status === 401) onUnauthorized()
      else setError(e instanceof ApiError ? e.message : '刷新失败，请稍后重试')
    } finally { setStaleBusy(false) }
  }
  const skip = async () => {
    setBusy('skip'); setError('')
    try { await skipDrawingConfirm(taskId); savedDone.current = true; clearSaved(); onSkipped() } catch (e) { fail(e) } finally { setBusy('') }
  }
  const back = () => { onBack() }

  const selRoom: LayoutRoom | undefined = sel?.kind === 'room' ? roomById.get(sel.id) : undefined
  const selDoor: LayoutDoor | undefined = sel?.kind === 'door' ? doorById.get(sel.id) : undefined
  const pendingN = pending.length

  const rebuildSubmit = willRebuild(layout, draft)
  const submitLabel = busy === 'submit' ? (rebuildSubmit ? '正在按你的修改重新识别，约需十几秒' : '提交中……') : '确认，开始审查'

  const panel = (
    <>
      <FloatCard label="确认进度" open={panelOpen} onOpen={() => setPanelOpen(true)} onClose={() => setPanelOpen(false)} collapsedLabel={<>待确认 <span className="num cf-n">{pendingN}</span></>}
        testId="confirm-panel" openTestId="confirm-panel-open" closeTestId="confirm-panel-close" className="cf-panel">
        <div data-nopan="1">
          <DroppedNotice items={layout.polygons_dropped ?? []} from={task.confirm?.carried?.from_revision ?? Math.max(1, (task.revision ?? 2) - 1)} />
          <PendingSection groups={groups} pendingN={pendingN} onPick={jumpTo} selId={sel?.id ?? ''} />
          <section className="fsec" data-testid="confirm-stats-sec">
            <div className="fsec-head"><span className="fhead">整套图</span></div>
            <p className="small muted num cf-stats" data-testid="confirm-stats">你已确认 {confirmedN} 处 · 识别确定 {sureN} 个房间 · 待确认 {pendingN} 处</p>
            {(validRules.length + validDoorRules.length) > 0 && <p className="small cf-rules-note" data-testid="confirm-rules-note">这次会保存 {validRules.length + validDoorRules.length} 条核对口径</p>}
          </section>
          <div className="cf-foot">
            <button type="button" className="btn pri cf-go" data-testid="confirm-submit" disabled={!!busy} onClick={() => void submit()}>{submitLabel}</button>
            {busy === 'submit' && rebuildSubmit && <p className="small muted" data-testid="confirm-rebuilding">正在按你的修改重新识别，约需十几秒</p>}
            {mode === 'first' && <button type="button" className="btn btn-secondary cf-skip" data-testid="confirm-skip" disabled={!!busy} onClick={() => void skip()}>跳过确认，直接检查</button>}
          </div>
        </div>
      </FloatCard>
      {!panelOpen && (
        <button type="button" className="btn pri cf-go-float" data-nopan="1" data-testid="confirm-submit-float" disabled={!!busy} onClick={() => void submit()}>
          {submitLabel}<span className="small num cf-n2">待确认 {pendingN}</span>
        </button>
      )}
    </>
  )

  return (
    <div className="cf-page" data-testid="confirm-page">
      <header className="cf-top">
        <button type="button" className="btn btn-secondary cf-back" data-testid="confirm-back" onClick={back}>{backLabel}</button>
        <span className="cf-title">
          <strong data-testid="confirm-heading">{mode === 'again' ? '修改功能格局' : '确认功能格局'}</strong>
          <span className="small muted" data-testid="confirm-file" title={windowName ? `原文件：${task.file_name}` : undefined}>
            {windowName ? windowName : <FileName name={task.file_name} />} · 第 {task.revision ?? 1} 版
          </span>
        </span>
      </header>
      {refreshNote && <div className="cf-refreshed" role="status" data-testid="confirm-refreshed">{refreshNote}{restored && <button type="button" className="btn btn-ghost btn-sm" data-testid="confirm-discard" onClick={() => { clearSaved(); setSel(null); setRoomInputs({}); setDoorInputs({}); setDraft(initial); setHist({}); setRuleDrafts({}); setDoorRuleDrafts({}); setRuleCancelled(new Set()); setDoorRuleCancelled(new Set()); setRestored(false); setRefreshNote('') }}>放弃这些改动</button>}<button type="button" className="btn btn-ghost btn-sm" aria-label="关闭提示" onClick={() => setRefreshNote('')}>×</button></div>}
      {stale && <StaleDialog kind="drawing" by={stale.by} message={stale.message} busy={staleBusy} onCancel={() => setStale(null)} onRefresh={() => void refreshStale()} />}
      {error && (
        <div className="cf-error" role="alert" data-testid="confirm-error">
          {ruleErrors.length ? `有 ${ruleErrors.length} 处核对口径不能保存` : error}
          {ruleErrors.map((e, i) => <button type="button" className="btn" key={i} data-testid="confirm-rule-error" data-object-id={e.object_id} data-kind={e.kind} onClick={() => jumpTo(e.kind, e.object_id)}>{ruleErrorLabel(e)}：{e.message.split(e.object_id).join('此处')}</button>)}
          {bErrors.length > 0 && (
            <ul className="cf-berr" data-testid="confirm-boundary-errors">
              {bErrors.map((x, i) => <li key={i} data-testid="confirm-boundary-error" data-code={x.code} data-id={x.object_id ?? ''}>{['outside_view', 'add_category', 'clip_split'].includes(x.code) && (x.point || x.object_id)
                ? <button className="btn btn-ghost btn-sm" type="button" onClick={() => {
                  if (x.point) cv.current?.focusPoint(...x.point, 4000)
                  else if (x.object_id && roomById.has(x.object_id)) jumpTo('room', x.object_id)
                }}>{x.message}</button> : x.message}</li>)}
            </ul>
          )}
        </div>
      )}
      <PlanCanvas ref={cv} taskId={taskId} canvas={canvas} rooms={[...cvRooms, ...deletedRooms.map(r => ({ ...cvRoom(r, undefined, flash.has(r.object_id)), deleted: true, name: '已删除', area: '', tag: '', aria: `已删除 ${r.name ?? ''}` }))]} doors={cvDoors} emptyViews={emptyViews}
        tools={TOOLS} tool={tool} onTool={resetTool} selected={sel} drawMode={(tool === 'split' && !splitP) || tool === 'add'}
        onPick={(kind, id) => {
          if (tool === 'pan' || tool === 'add') return
          if (kind === 'room' && deletedIds.has(id)) { resetTool('select'); setSel({ kind, id }); return }
          if (tool === 'merge' && kind === 'room') {
            const r = roomById.get(id)
            if (r && isGenerated(r)) { setNote(geomBlockedWhy(r)); return }
            setNote('')
            setMergeIds(ids => (ids.includes(id) ? ids.filter(x => x !== id) : [...ids, id]))
            return
          }
          if (tool === 'split') return
          setNote(''); setSel({ kind, id })
        }} onBackground={() => { setNote(''); if (tool !== 'edit') setSel(null) }}
        canUndo={!!hist[curView]?.undo.length} canRedo={!!hist[curView]?.redo.length} onUndo={undo} onRedo={redo}
        header={<><ViewSelect views={canvas.views} onJump={id => { if (tool === 'add') setAddView(id); cv.current?.jumpToView(id) }} /><Legend /></>}
        onViewport={onViewport} floating={panel}>
        {api => (
          <>
            {tool === 'add' && <AddRoomLayer key={addView} api={api} viewId={addView}
              box={layout.views.find(v => v.view_id === addView)?.box ?? canvas.views.find(v => v.view_id === addView)?.box ?? null}
              walls={walls[addView] ?? null} rooms={rooms} categories={layout.categories}
              onSave={addRoom} onCancel={() => resetTool('select')} />}
            {selRoom?.boundary_edit?.kind === 'add' && tool !== 'add' && <OverlapHatch api={api}
              hits={overlapsFor(selRoom.outline, rooms, selRoom.view_id, selRoom.object_id).filter(hit => !hit.room.boundary_edit || hit.room.boundary_edit.kind === 'clipped')} />}
            {(tool === 'edit' || tool === 'split' || tool === 'merge') && (
              <>
                <BoundaryLayer api={api} tool={tool} rooms={rooms} selId={sel?.kind === 'room' ? sel.id : null} mergeIds={mergeIds}
                  walls={selRoom ? (walls[selRoom.view_id] ?? null) : null} split={splitP} onAdjust={onAdjust} onLive={setLive} onInvalid={setNote} onSplitLine={onSplitLine} />
                <GeomPanel note={note} tool={tool} room={tool === 'edit' ? selRoom : undefined} live={live} categories={layout.categories} split={splitP} mergeRooms={mergeRooms} mergeOk={mergeOk}
                  mergeCat={mergeCat} canUndo={!!hist[curView]?.undo.length}
                  onUndo={undo} onDone={() => { if (selRoom?.boundary_edit?.kind === 'add') resetTool('select'); else setSel(null) }} onRestore={restore} onSplitCat={(i, c) => setSplitP(p => (p ? { ...p, cats: i === 0 ? [c, p.cats[1]] : [p.cats[0], c] } : p))}
                  onSplitCancel={() => { setSplitP(null); setSel(null) }} onSplitConfirm={confirmSplit}
                  onMergeCat={setMergeCat} onMergeCancel={() => { setMergeIds([]); setMergeCat('') }} onMergeConfirm={confirmMerge} />
              </>
            )}
            {selRoom && tool !== 'add' && tool !== 'edit' && tool !== 'split' && tool !== 'merge' && (() => {
              const e = draft.rooms[selRoom.object_id]
              const show = roomShow(selRoom, e, ruleMarks.get(selRoom.object_id))
              const b = bboxOf(selRoom.outline)
              const checked = selRoom.object_id in ruleDrafts
              const give = (canGiveRule(selRoom, e) || checked) ? {
                checked, scope: ruleDrafts[selRoom.object_id]?.scope ?? '', state: previews[selRoom.object_id], inProject: task.in_project,
                error: ruleErrors.find(x => x.kind === 'room' && x.object_id === selRoom.object_id)?.message, onFix: () => cancelRuleError('room', selRoom.object_id),
                onToggle: (v: boolean) => setRuleDrafts(m => { const n = { ...m }; if (v) n[selRoom.object_id] = { scope: '' }; else delete n[selRoom.object_id]; return n }),
                onScope: (sc: import('../../../types').RuleScope) => setRuleDrafts(m => ({ ...m, [selRoom.object_id]: { scope: sc } })),
              } : null
              return (
                <RoomCard key={selRoom.object_id} room={selRoom} show={show} categories={layout.categories} anchor={api.toScreen(b[2], b[3])} size={api.size} give={give}
                  clipSources={selRoom.boundary_edit?.by?.map(id => {
                    const source = roomById.get(id)
                    return source?.name || source?.category || id
                  }).join('、')}
                  roomActions={(() => {
                    const oid = selRoom.object_id
                    const del = draft.geom[`del:${oid}`]
                    if (del?.t === 'delete') return <>
                      {del.carriedFrom != null && <p className="small cf-carried">沿用第 {del.carriedFrom} 版</p>}
                      <CardAction kind="undo" label="撤销删除" testId="room-card-undo-delete" onClick={() => restore(selRoom)} />
                    </>
                    if (selRoom.boundary_edit?.kind === 'add') return <>
                      {overlapsFor(selRoom.outline, rooms, selRoom.view_id, oid).filter(hit => !hit.room.boundary_edit || hit.room.boundary_edit.kind === 'clipped')
                        .map(({ room }) => <p key={room.object_id} className="small">{overlapText(room)}</p>)}
                      {selRoom.boundary_edit.carried_from != null && <p className="small cf-carried">沿用第 {selRoom.boundary_edit.carried_from} 版</p>}
                      <CardAction kind="edit" label="编辑轮廓" testId="room-card-edit-added" onClick={() => resetTool('edit')} />
                      <CardAction kind="undo" label={selRoom.boundary_edit.carried_from != null ? '取消沿用' : '撤销新增'}
                        testId="room-card-undo-add" onClick={() => restore(selRoom)} />
                    </>
                    if (isGenerated(selRoom) || selRoom.boundary_edit?.kind === 'adjust') return null
                    return <CardAction kind="trash" label="删除这个房间" testId="room-card-delete" onClick={() => deleteRoom(selRoom)} />
                  })()}
                  deleted={deletedIds.has(selRoom.object_id)}
                  inputName={roomInputs[selRoom.object_id]} onInputName={name => setRoomInputs(m => ({ ...m, [selRoom.object_id]: name }))}
                  onCancelRule={() => setRuleCancelled(c => new Set(c).add(selRoom.object_id))}
                  flash={flash.has(selRoom.object_id)} onClose={() => setSel(null)}
                  onCategory={(category, name) => commit('room', selRoom.object_id, selRoom.view_id, name.trim() ? { category, name: name.trim() } : { category })}
                  onName={name => { const category = e?.category || show.category; if (category) commit('room', selRoom.object_id, selRoom.view_id, name.trim() ? { category, name: name.trim() } : { category }) }}
                  onToggle={name => {
                    if (e) commit('room', selRoom.object_id, selRoom.view_id, null)
                    else if (show.category) commit('room', selRoom.object_id, selRoom.view_id, name.trim() ? { category: show.category, name: name.trim() } : { category: show.category })
                  }}
                  onUncarry={() => commit('room', selRoom.object_id, selRoom.view_id, null)} onRestore={() => restore(selRoom)} />
              )
            })()}
            {selDoor && (() => {
              const e = doorEntries[selDoor.object_id]
              const show = doorShow(selDoor, e, doorRuleMarks.get(selDoor.object_id))
              const checked = selDoor.object_id in doorRuleDrafts
              const eligible = !affectedDoors.has(selDoor.object_id) && canGiveDoorRule(selDoor, rooms)
              const doorGive = (eligible || checked) ? {
                error: ruleErrors.find(x => x.kind === 'door' && x.object_id === selDoor.object_id)?.message, onFix: () => cancelRuleError('door', selDoor.object_id),
                eligible: true,
                checked,
                scope: doorRuleDrafts[selDoor.object_id]?.scope ?? '',
                state: previews[selDoor.object_id],
                inProject: task.in_project,
                onToggle: (v: boolean, sides?: [string, string], opens?: string) => {
                  if (v && !e && sides) commit('door', selDoor.object_id, selDoor.view_id, opens ? { sides, opens_to: opens } : { sides })
                  setDoorRuleDrafts(m => { const n = { ...m }; if (v) n[selDoor.object_id] = { scope: '' }; else delete n[selDoor.object_id]; return n })
                },
                onScope: (sc: import('../../../types').RuleScope) => setDoorRuleDrafts(m => ({ ...m, [selDoor.object_id]: { scope: sc } })),
              } : null
              return (
                <DoorCard key={selDoor.object_id} door={selDoor} show={show} viewTitle={viewTitle.get(selDoor.view_id) ?? ''} labelOf={labelOf}
                  input={doorInputs[selDoor.object_id]} onInput={value => setDoorInputs(m => ({ ...m, [selDoor.object_id]: value }))}
                  anchor={api.toScreen(selDoor.x, selDoor.y)} size={api.size} flash={flash.has(selDoor.object_id)} give={doorGive}
                  onCancelRule={() => setDoorRuleCancelled(c => new Set(c).add(selDoor.object_id))}
                  onClose={() => setSel(null)}
                  onCommit={(sides, opens) => commit('door', selDoor.object_id, selDoor.view_id, opens ? { sides, opens_to: opens } : { sides })}
                  onCancel={() => commit('door', selDoor.object_id, selDoor.view_id, null)} />
              )
            })()}
          </>
        )}
      </PlanCanvas>
    </div>
  )
}

/** 边界编辑面板（画板 Ⓒ 的"res"条）：调整边界显示面积变化与"结论将注明依据你修改的边界"，切分选两块的类别，合并选类别 */
function GeomPanel({ note, tool, room, live, categories, split, mergeRooms, mergeOk, mergeCat, canUndo, onUndo, onDone, onRestore, onSplitCat, onSplitCancel, onSplitConfirm, onMergeCat, onMergeCancel, onMergeConfirm }: {
  note: string; tool: string; room?: LayoutRoom; live: LiveEdit | null; categories: string[]; split: SplitPending | null; mergeRooms: LayoutRoom[]; mergeOk: boolean; mergeCat: string; canUndo: boolean
  onUndo: () => void; onDone: () => void; onRestore: (r: LayoutRoom) => void
  onSplitCat: (i: number, c: string) => void; onSplitCancel: () => void; onSplitConfirm: () => void
  onMergeCat: (c: string) => void; onMergeCancel: () => void; onMergeConfirm: () => void
}) {
  let body: ReactNode = null
  if (tool === 'edit') {
    if (!room) body = null
    else if (isGenerated(room) && room.boundary_edit?.kind !== 'add') {
      body = (
        <>
          <span className="small" data-testid="geom-blocked">{geomBlockedWhy(room)}</span>
          <span className="bd-btns"><button type="button" className="btn" data-testid="geom-restore" onClick={() => onRestore(room)}>还原边界</button></span>
        </>
      )
    } else {
      const orig = room.boundary_edit?.orig_area_m2 ?? room.area_m2 ?? 0
      const liveOn = !!live && live.oid === room.object_id
      const cur = liveOn ? Number(areaM2(live!.outline).toFixed(2)) : room.area_m2 ?? orig
      const s0 = shortSideM(room.recognized_outline ?? room.outline), s1 = shortSideM(liveOn ? live!.outline : room.outline)
      body = (
        <>
          <span><strong data-testid="geom-name">{room.unit ? `${room.unit} · ` : ''}{room.name || room.category || '房间'}</strong>{' '}
            <span className="num" data-testid="geom-area">{orig.toFixed(2)} → {cur.toFixed(2)} m²</span>
            {' '}<span className="small muted num" data-testid="geom-short">短边 {s0.toFixed(2)} → {s1.toFixed(2)} m</span></span>
          <span className="small" style={{ color: 'var(--c-pass)' }}>{room.boundary_edit?.kind === 'add' ? '结论将注明「依据你新增的房间」' : '结论将注明「依据你修改的边界」'}{room.boundary_edit?.carried_from != null && `（沿用第 ${room.boundary_edit.carried_from} 版）`}</span>
          {room.boundary_edit?.carried_from != null && <span className="small cf-carried" data-testid="geom-carried">沿用第 {room.boundary_edit.carried_from} 版你的修改，可取消沿用或继续拖动控制点改。</span>}
          <span className="bd-btns">
            <button type="button" className="btn" data-testid="geom-undo" disabled={!canUndo} onClick={onUndo}>撤销</button>
            {room.boundary_edit && room.boundary_edit.kind !== 'clipped' && (room.boundary_edit.carried_from != null
              ? <button type="button" className="btn" data-testid="geom-uncarry" onClick={() => onRestore(room)}>取消沿用</button>
              : <button type="button" className="btn" data-testid="geom-restore" onClick={() => onRestore(room)}>还原边界</button>)}
            <button type="button" className="btn pri" data-testid="geom-done" onClick={onDone}>完成</button>
          </span>
        </>
      )
    }
  } else if (tool === 'split') {
    if (split) {
      body = (
        <>
          <span className="bd-cats">
            {[0, 1].map(i => (
              <span key={i}>新房间 {i + 1}{' '}
                <select className="input" data-testid={`geom-split-cat-${i + 1}`} value={split.cats[i]} onChange={e => onSplitCat(i, e.target.value)}>
                  <option value="">请选择类别</option>
                  {categories.map(c => <option key={c} value={c}>{c}</option>)}
                </select></span>
            ))}
          </span>
          {(!split.cats[0] || !split.cats[1]) && <span className="small muted" data-testid="geom-split-need">两个新房间都选了类别才能确认切分。</span>}
          <span className="bd-btns">
            <button type="button" className="btn" data-testid="geom-split-cancel" onClick={onSplitCancel}>取消</button>
            <button type="button" className="btn pri" data-testid="geom-split-confirm" disabled={!split.cats[0] || !split.cats[1]} onClick={onSplitConfirm}>确认切分</button>
          </span>
        </>
      )
    }
  } else if (tool === 'merge') {
    if (mergeRooms.length === 0) body = null
    else {
      const sum = mergeRooms.reduce((a, r) => a + (r.area_m2 ?? 0), 0)
      body = (
        <>
          <span data-testid="geom-merge-n">已选 {mergeRooms.length} 个房间：{mergeRooms.map(r => r.name || r.category || '房间').join('、')}</span>
          {mergeRooms.length >= 2 && !mergeOk && <span className="small" style={{ color: 'var(--c-fail)' }} data-testid="geom-merge-far">这几个房间不相邻（相距超过 {ADJACENT_MM / 1000} m），不能合并。</span>}
          {mergeOk && (
            <span data-testid="geom-merge-area">合并后：<strong className="num">{sum.toFixed(2)} m²</strong>（隔着墙的两块只算两块之和，不计隔墙），类别{' '}
              <select className="input" data-testid="geom-merge-cat" value={mergeCat} onChange={e => onMergeCat(e.target.value)}>
                <option value="">请选择类别</option>
                {categories.map(c => <option key={c} value={c}>{c}</option>)}
              </select></span>
          )}
          <span className="bd-btns">
            <button type="button" className="btn" data-testid="geom-merge-cancel" onClick={onMergeCancel}>取消</button>
            <button type="button" className="btn pri" data-testid="geom-merge-confirm" disabled={!mergeOk || !mergeCat} onClick={onMergeConfirm}>确认合并</button>
          </span>
        </>
      )
    }
  }
  if (!body && !note) return null
  return <div className="bd-panel" data-nopan="1" data-testid="geom-panel" data-tool={tool}>{note && <span role="status" className="bd-status" data-testid="geom-status">{note}</span>}{body}</div>
}

/** 第 N−1 版有几处边界修改在这一版对不上、没有沿用：一行提示，点开列出原因；不阻断提交 */
function DroppedNotice({ items, from }: { items: DroppedEdit[]; from: number }) {
  if (!items.length) return null
  return (
    <details className="cf-dropped" data-testid="confirm-dropped">
      <summary className="small" data-testid="confirm-dropped-line">第 {from} 版有 {items.length} 处边界修改在这一版对不上，没有沿用</summary>
      <ul className="small cf-dropped-list">
        {items.map((d, i) => <li key={i} data-testid="confirm-dropped-item"><strong>{KIND_TEXT[d.kind]}{d.label ? `「${d.label}」` : ''}</strong>：{d.reason}</li>)}
      </ul>
    </details>
  )
}
const KIND_TEXT: Record<DroppedEdit['kind'], string> = { adjust: '调整边界', split: '切分', merge: '合并', add: '新增房间', delete: '删除房间' }

function PendingSection({ groups, pendingN, onPick, selId }: {
  groups: { view: { view_id: string; title: string }; items: { kind: 'room' | 'door'; id: string; text: string; tag: string; tagCls: string }[] }[]
  pendingN: number; onPick: (kind: 'room' | 'door', id: string) => void; selId: string
}) {
  const [open, setOpen] = useState(true)
  return (
    <FloatSection title={<>待确认 <span className="num cf-n" data-testid="confirm-pending-n">{pendingN}</span></>} open={open} onToggle={() => setOpen(o => !o)} testId="confirm-pending">
      {pendingN === 0
        ? <div className="cf-alldone" data-testid="confirm-alldone">整套图已全部确认。</div>
        : groups.map(g => (
          <div className="cf-group" key={g.view.view_id} data-testid="confirm-group" data-view={g.view.view_id}>
            <div className="cf-group-h" data-testid="confirm-group-title">{g.view.title} <span className="small muted num">{g.items.length}</span></div>
            <ul className="cf-list">
              {g.items.map(p => (
                <li key={`${p.kind}-${p.id}`}>
                  <button type="button" className={'cf-pend' + (selId === p.id ? ' on' : '')} data-testid="confirm-pending-item" data-id={p.id} data-kind={p.kind} onClick={() => onPick(p.kind, p.id)}>
                    <span className={`cf-mk ${p.tagCls}`} aria-hidden="true" />
                    <span className="cf-pend-t">{p.text}</span>
                    <span className={`small cf-tg ${p.tagCls}`}>{p.tag}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ))}
    </FloatSection>
  )
}
