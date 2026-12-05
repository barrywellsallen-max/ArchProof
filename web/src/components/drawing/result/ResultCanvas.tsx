import { useVisibleEffect } from '../Retained'
// 结果页的整套图画布（阶段 3 任务 ③，画板 Ⓓ）：复用任务 ② 的 PlanCanvas（分块底图、拖动缩放、底部工具栏、图名下拉），
// 在上面按"审图批注 / 功能格局"两层显示结果：
// - 审图批注层：每一页批注放到它的世界坐标范围上（page_payload 的 box / scale），直线矩形框、编号标签避让、合成批注、虚线修改建议；点框或标签弹出可拖动的浮窗；
// - 功能格局层：/layout 的房间按类别着色、名称与面积、"你已确认"加 ✓、推测的虚线；从右上"功能分区"表点一类时高亮这一类、淡化其余。
// 评论标注、画笔标注（任务 ④，result/Comments.tsx）：工具栏的两个按钮是真的——在画布上点一处写评论 / 按住拖动圈出一块再写一句，Agent 在这条评论下回复；
// 评论图钉与画笔线条在"审图批注 / 功能格局"两个图层上都显示，图钉让开批注编号；撤销 / 重做作用于还没发送的画笔线条。
import { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { AnnotationMark, AnnotationMember, AppliedRuleItem, CanvasInfo, DrawingAnnotations, DrawingLayout, DrawingTask, Me, Quota, RecheckVerdict, RevisionRow, RuleProposal } from '../../../types'
import { IconX } from '../../Icons'
import { isRowHandled, rowLabel, type SendFeedback } from '../annoShared'
import { boxOf } from '../labelLayout'
import { PlanCanvas, type CanvasApi, type CanvasTool, type CvDoor, type CvEmptyView, type CvRoom, type PlanCanvasHandle } from '../canvas/PlanCanvas'
import { ToolComment, ToolPan, ToolPen, ToolSelect } from '../canvas/toolIcons'
import { CommentLayer, type CommentActions, type Draft } from './Comments'
import { pinPoint, type Rect } from './commentsModel'
import { findMark, MarkLayer, PopBody, type MyRulePopMeta } from './MarkLayer'
import { useViewer } from '../../../collab'
import { locate, markWorldBox, placedPages, resultRoom, type PlacedPage } from './model'
import type { useComments, Thread } from './useComments'
import { GiveRule } from '../rules/GiveRule'
import { RulePopBody, ruleKey } from '../rules/ResultRules'
import { bboxOf } from '../canvas/viewport'

export type Layer = 'anno' | 'plan'

const TOOLS: CanvasTool[] = [
  { key: 'select', label: '选择工具', icon: <ToolSelect /> },
  { key: 'pan', label: '拖动画布', icon: <ToolPan /> },
  { key: 'comment', label: '评论标注', icon: <ToolComment /> },
  { key: 'pen', label: '画笔标注', icon: <ToolPen /> },
]
const NO_ME: Me = { uid: '', username: null, daily_limit: null, used_today: 0, remaining: null, reset_at: null }
const noop = () => undefined

export interface ResultCanvasHandle {
  /** 列表定位评论，画笔评论取线末端并展开评论串。 */
  openComment(t: Thread): void
  /** 从问题清单定位：画布移到这条批注（合成批注中的某一处也行）并选中；返回是否找到 */
  focusCode(code: string): boolean
  jumpToView(viewId: string): void
  /** 把世界坐标点移到画布中间 */
  focusPoint(x: number, y: number): void
  focusDeletedRoom(outline: [number, number][]): void
  /** 阶段 4：把画布移到一个房间（按 /layout 的 object_id），找不到返回 false */
  focusRoom(objectId: string): boolean
}

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi))
const POP_GAP = 8
const round1 = (v: number) => Math.round(v * 10) / 10

/** 过滤画布批注：跳过已处理条目；合成框只算未处理成员（剩 1 处退为单框，剩 0 处不画），无处理项时原样返回。 */
function filterPageMarks(marks: AnnotationMark[], handled: Set<string>, shown: Record<string, boolean>, rowByCode: Map<string, RevisionRow>): AnnotationMark[] {
  const out: AnnotationMark[] = []
  for (const m of marks) {
    if (!shown[m.status]) continue
    if (!m.members?.length) {
      if (handled.has(m.code)) continue
      out.push(m)
      continue
    }
    const remaining = m.members.filter(x => !handled.has(x.code))
    if (!remaining.length) continue
    if (remaining.length === m.members.length) {
      out.push(m)
      continue
    }
    if (remaining.length === 1) {
      const x = remaining[0]
      const r = rowByCode.get(x.code)
      out.push({
        ...m,
        code: x.code,
        d: x.d,
        x: x.x,
        y: x.y,
        cx: x.cx,
        cy: x.cy,
        line1: x.line1,
        line1_parts: x.line1_parts,
        brief: x.brief ?? r?.brief ?? m.brief,
        notes: x.notes ?? r?.notes ?? m.notes,
        label: x.code,
        count: undefined,
        members: undefined,
        entities: r?.has_suggestion ? m.entities : [],
      })
      continue
    }
    const boxes = remaining.map(boxOf)
    const l = Math.min(...boxes.map(b => b.l))
    const r = Math.max(...boxes.map(b => b.r))
    const t = Math.min(...boxes.map(b => b.t))
    const b = Math.max(...boxes.map(b => b.b))
    const d = `M${l.toFixed(1)} ${b.toFixed(1)}L${l.toFixed(1)} ${t.toFixed(1)}L${r.toFixed(1)} ${t.toFixed(1)}L${r.toFixed(1)} ${b.toFixed(1)}Z`
    const prefix = m.code.endsWith('-group') ? remaining[0].code : m.code
    out.push({
      ...m,
      d,
      x: round1(r),
      y: round1(t),
      cx: round1((l + r) / 2),
      cy: round1((t + b) / 2),
      count: remaining.length,
      label: `${prefix} 共 ${remaining.length} 处`,
      members: remaining,
    })
  }
  return out
}

/** 批注浮窗：默认在批注框右侧、上沿对齐；右边放不下换到左边，下边放不下改为向上；不超出画布；按住空白处可拖动 */
function AnnoPop({ anchor, size, code, label, children, bottomPad = 0, tidy = false }: {
  anchor: { l: number; r: number; t: number; b: number }; size: { w: number; h: number }; code: string; label: string; children: ReactNode
  /** 底部留出的高度（px）：带操作按钮的浮窗（给出核对口径）不被底部工具栏盖住 */
  bottomPad?: number
  tidy?: boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [auto, setAuto] = useState<{ left: number; top: number; h: string; v: string } | null>(null)
  const [manual, setManual] = useState<{ left: number; top: number } | null>(null)
  const [, remeasure] = useState(0)
  const drag = useRef<{ id: number; sx: number; sy: number; ol: number; ot: number } | null>(null)
  useEffect(() => { setManual(null) }, [code])
  useVisibleEffect(() => {
    if (!tidy || !ref.current) return
    // 子组件展开询问、备注或详细说明时，父浮窗也要按实际高度重新避让工具栏。
    const observer = new ResizeObserver(() => remeasure(n => n + 1))
    observer.observe(ref.current)
    return () => observer.disconnect()
  }, [tidy])

  useLayoutEffect(() => {
    const el = ref.current
    if (!el || size.w <= 0) return
    el.style.maxHeight = `${Math.max(160, size.h - 8 - bottomPad)}px`
    const w = el.offsetWidth, h = el.offsetHeight
    let left: number, hdir: string
    if (anchor.r + POP_GAP + w <= size.w - 4) { left = anchor.r + POP_GAP; hdir = 'right' }
    else if (anchor.l - POP_GAP - w >= 4) { left = anchor.l - POP_GAP - w; hdir = 'left' }
    else { left = clamp(anchor.l, 4, size.w - w - 4); hdir = 'inside' }
    let top = anchor.t, vdir = 'down'
    if (top + h > size.h - 4 - bottomPad) { top = anchor.b - h; vdir = 'up' }
    top = clamp(top, 4, size.h - h - 4 - bottomPad)
    left = clamp(left, 4, size.w - w - 4)
    setAuto(a => (a && a.left === left && a.top === top && a.h === hdir && a.v === vdir ? a : { left, top, h: hdir, v: vdir }))
  })

  const onDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    const t = e.target as HTMLElement
    if (t.closest('button, select, input, textarea, a, label, summary')) return
    const el = ref.current
    if (!el) return
    e.preventDefault()
    drag.current = { id: e.pointerId, sx: e.clientX, sy: e.clientY, ol: el.offsetLeft, ot: el.offsetTop }
    el.setPointerCapture?.(e.pointerId)
  }
  const onMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current
    const el = ref.current
    if (!d || d.id !== e.pointerId || !el) return
    setManual({ left: clamp(d.ol + e.clientX - d.sx, 4, size.w - el.offsetWidth - 4), top: clamp(d.ot + e.clientY - d.sy, 4, size.h - el.offsetHeight - 4) })
  }
  const onUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (drag.current?.id === e.pointerId) { drag.current = null; try { ref.current?.releasePointerCapture(e.pointerId) } catch { /* 已释放 */ } }
  }
  const pos = manual ?? auto
  return (
    <div ref={ref} className={'anno-pop rs-pop' + (tidy ? ' tidy-pop' : '')} role="dialog" aria-label={label} title="按住卡片空白处可拖动" data-nopan="1" data-testid="anno-pop" data-code={code}
      data-h={auto?.h} data-v={auto?.v} data-dragged={manual ? '1' : undefined}
      style={{ left: pos?.left ?? 0, top: pos?.top ?? 0, visibility: pos ? 'visible' : 'hidden' }}
      onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}>
      {children}
    </div>
  )
}

function PlanLegend() {
  return (
    <span className="rs-legend" data-testid="plan-legend" role="group" aria-label="图例">
      <span className="lg"><span className="sw sw-guess" />推测</span>
      <span className="lg"><span className="sw sw-ai" />AI 推测</span>
      <span className="lg"><span className="sw sw-unknown" />未识别</span>
      <span className="lg"><span className="sw sw-confirmed" />你已确认</span>
    </span>
  )
}

export interface BaseImage { id: string; box: [number, number, number, number]; url: string }

interface Props {
  deletedRoomId?: string
  taskId: string
  canvas: CanvasInfo
  /** 没有分块底图接口时：底图用每页的原图 SVG 按世界坐标范围摆放 */
  baseImages?: BaseImage[]
  anno: DrawingAnnotations | null
  layout: DrawingLayout | null
  layer: Layer
  shown: Record<string, boolean>
  showSuggest: boolean
  selected: string
  /** 仅从清单"已处理"分组点击定位时为 true，图上临时画灰色虚线框 */
  tempLocate?: boolean
  onSelect: (code: string) => void
  hiCat: { viewId: string; category: string } | null
  labels?: Record<string, RecheckVerdict>
  readOnly: boolean
  noteOf: (row: RevisionRow | undefined) => string
  onSend: SendFeedback
  onShowInList?: (code: string) => void
  /** 画布上方一行：返回 [图名下拉之前的内容, 之后的内容]；jump 是"跳到这张平面" */
  header: (jump: (viewId: string) => void) => ReactNode
  floating: ReactNode
  /** 评论标注与画笔标注（任务 ④）：用户页传入；管理后台只读查看不传 */
  comments?: { me: Me; onQuota: (q: Quota) => void; onUnauthorized: () => void; onSessionsChanged: () => void; onRechecked: () => void; onOpenProposal?: (p: RuleProposal) => void; shared?: boolean; projectOwner?: boolean; reloadKey?: number; onProposalDone?: () => void; onDeleted?: () => void }
  /** 评论列表与画布共用同一个状态实例。 */
  commentState: ReturnType<typeof useComments>
  commentsHidden: boolean
  onShowComments: () => void
  /** 评论与画笔不能用时的原因（工具置灰并说明） */
  commentsOff?: string
  /** 阶段 4（画板 Ⓔ）：这一条批注的浮窗里要不要加"给出核对口径"的表单（只有房间类别拿不准的需核对返回内容） */
  giveFor?: (row: RevisionRow | undefined, member?: AnnotationMember) => ReactNode
  /** 阶段 4 任务 ③：从评论提议直接按房间打开 Ⓔ 浮窗（不一定有对应的需核对批注） */
  giveRoom?: {
    objectId: string; category: string; version?: number; inProject?: boolean
    onSaved: (t: DrawingTask) => void; onClose: () => void; onUnauthorized?: () => void
  }
  /** 阶段 4（画板 Ⓕ）：按口径确定的房间在图上用"已确认"同色实线框并标"按口径"；点一处弹出浮窗（原判定、口径来源、这处不适用） */
  rules?: {
    applied: AppliedRuleItem[]; selected: string; onSelect: (key: string) => void; readOnly: boolean; taskId: string
    onViewRules: () => void; onChanged: (t: import('../../../types').DrawingTask | null) => void; onUnauthorized?: () => void
  }
  /** 阶段 7：我的规则批注的元信息（按 mark.code 查；没有时不传） */
  myRuleMetaFor?: (code: string) => MyRulePopMeta | undefined
}

export const ResultCanvas = forwardRef<ResultCanvasHandle, Props>(function ResultCanvas(p, ref) {
  const cv = useRef<PlanCanvasHandle>(null)
  const [tool, setTool] = useState('select')
  const cm = p.comments
  const viewer = useViewer()
  const commentsOn = !!cm && !p.commentsOff
  const comments = p.commentState
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [draft, setDraftState] = useState<Draft | null>(null)
  const [redoDraft, setRedoDraft] = useState<Draft | null>(null)
  const setDraft = useCallback((d: Draft | null) => { if (d) p.onShowComments(); setDraftState(d); setRedoDraft(null) }, [p.onShowComments])
  const undo = () => { if (draft?.kind === 'stroke') { setRedoDraft(draft); setDraftState(null) } }
  const redo = () => { if (redoDraft && !draft) { setDraftState(redoDraft); setRedoDraft(null) } }
  const labelRects = useRef(new Map<string, Rect[]>())
  const onLabelRects = useCallback((pageId: string, rects: Rect[]) => { if (rects.length) labelRects.current.set(pageId, rects); else labelRects.current.delete(pageId) }, [])
  const tools = useMemo(() => TOOLS.map(t => ((t.key === 'comment' || t.key === 'pen') && p.commentsOff ? { ...t, disabledWhy: p.commentsOff } : t)), [p.commentsOff])
  useEffect(() => { if (p.commentsOff && (tool === 'comment' || tool === 'pen')) setTool('select') }, [p.commentsOff, tool])
  useEffect(() => { setOpenKey(null); setDraft(null) }, [p.taskId, setDraft])
  const actions: CommentActions = {
    send: comments.send, begin: comments.begin, stop: comments.stop,
    remove: async key => { await comments.remove(key); setOpenKey(cur => (cur === key ? null : cur)) },
    undoChange: comments.undoChange,
    setFb: comments.setFb, busy: comments.busy, noQuota: comments.noQuota,
    me: cm?.me ?? NO_ME, onUnauthorized: cm?.onUnauthorized ?? noop, shared: comments.shared, projectOwner: cm?.projectOwner,
    onOpenProposal: cm?.onOpenProposal ? (prop: RuleProposal) => { setOpenKey(null); cm.onOpenProposal!(prop) } : undefined,
    taskId: p.taskId,
  }
  const [vpk, setVpk] = useState(0)
  const pages = useMemo(() => placedPages(p.anno), [p.anno])
  const rows = p.anno?.rows
  const rowByCode = useMemo(() => new Map((rows ?? []).map(r => [r.code, r])), [rows])
  const handledCodes = useMemo(() => new Set((rows ?? []).filter(isRowHandled).map(r => r.code)), [rows])
  const fresh = useMemo(() => new Set((rows ?? []).filter(r => rowLabel(p.labels, r) === '本次新增').map(r => r.code)), [rows, p.labels])
  const visible = useMemo(() => pages.map(pg => ({ pg, marks: filterPageMarks(pg.marks, handledCodes, p.shown, rowByCode) })), [pages, handledCodes, p.shown, rowByCode])
  const found = useMemo((): { pg: PlacedPage; mark: AnnotationMark; member?: AnnotationMember; temporary?: boolean } | null => {
    for (const { pg, marks } of visible) { const f = findMark(marks, p.selected); if (f.mark) return { pg, mark: f.mark, member: f.member } }
    if (p.selected && handledCodes.has(p.selected)) {
      const loc = locate(pages, p.selected)
      if (loc && p.shown[loc.mark.status]) {
        const tempMark: AnnotationMark = loc.member
          ? {
              ...loc.mark,
              code: loc.member.code,
              d: loc.member.d,
              x: loc.member.x,
              y: loc.member.y,
              cx: loc.member.cx,
              cy: loc.member.cy,
              line1: loc.member.line1,
              line1_parts: loc.member.line1_parts,
              brief: loc.member.brief ?? loc.mark.brief,
              notes: loc.member.notes ?? loc.mark.notes,
              label: loc.member.code,
              count: undefined,
              members: undefined,
              entities: [],
            }
          : loc.mark
        return { pg: loc.page, mark: tempMark, temporary: true }
      }
    }
    return null
  }, [visible, pages, p.selected, handledCodes, p.shown])

  // 选中的批注被档位筛选隐藏：关闭浮窗；Esc 关闭
  const { selected, onSelect } = p
  useEffect(() => { if (selected && p.layer === 'anno' && !found && locate(pages, selected)) onSelect('') }, [selected, found, pages, p.layer, onSelect])
  useVisibleEffect(() => {
    if (!selected) return
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') onSelect('') }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [selected, onSelect])
  const closeGive = p.giveRoom?.onClose
  useVisibleEffect(() => {
    if (!p.giveRoom) return
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') closeGive?.() }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [p.giveRoom, closeGive])

  useImperativeHandle(ref, () => ({
    openComment: t => { cv.current?.focusPoint(...pinPoint(t.anchor), 4000); setDraft(null); setOpenKey(t.key) },
    focusCode: code => {
      const loc = locate(pages, code)
      if (!loc || !cv.current) return false
      const b = markWorldBox(loc.page, loc.member ?? loc.mark)
      const cx = (b[0] + b[2]) / 2, cy = (b[1] + b[3]) / 2
      // 当前比例已经放得够大（可见宽度不超过约 30 m）就只平移；否则放到可见约 12 m
      if (vpk >= 0.04) cv.current.focusPoint(cx, cy)
      else cv.current.focusPoint(cx, cy, 6000)
      return true
    },
    jumpToView: id => cv.current?.jumpToView(id),
    focusDeletedRoom: outline => {
      const [x0, y0, x1, y1] = bboxOf(outline)
      cv.current?.focusPoint((x0 + x1) / 2, (y0 + y1) / 2, Math.max(x1 - x0, y1 - y0) * 2)
    },
    focusPoint: (x, y) => cv.current?.focusPoint(x, y, 4000),
    focusRoom: id => {
      const lr = p.layout?.rooms.find(r => r.object_id === id)
      if (!lr || !cv.current) return false
      const b = bboxOf(lr.outline)
      cv.current.focusPoint((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, 6000)
      return true
    },
  }), [pages, vpk, p.layout])

  const onViewport = useCallback((info: { k: number }) => setVpk(info.k), [])

  const ruleApplied = p.rules?.applied
  const ruleRooms = useMemo((): CvRoom[] => {
    if (p.layer !== 'anno' || !p.layout || !ruleApplied?.length) return []
    const out: CvRoom[] = []
    const seen = new Set<string>()
    for (const it of ruleApplied) {
      if (it.kind === 'door' || it.door_object_id) continue
      const oid = it.target_room_object_id ?? it.room_object_id
      if (seen.has(oid)) continue
      const lr = p.layout.rooms.find(r => r.object_id === oid)
      if (!lr) continue
      seen.add(oid)
      out.push({ id: lr.object_id, outline: lr.outline, ...(lr.outlines ? { outlines: lr.outlines } : {}), state: 'confirmed', name: it.kind === 'waive' ? (lr.name || lr.category || it.rule_text) : it.category, area: lr.area_m2 == null ? '' : lr.area_m2.toFixed(2),
        tag: '按口径', aria: `按核对口径：${it.place ?? it.category}` })
    }
    return out
  }, [p.layer, p.layout, ruleApplied])
  const ruleDoors = useMemo((): CvDoor[] => {
    if (p.layer !== 'anno' || !p.layout || !ruleApplied?.length) return []
    const out: CvDoor[] = []
    const seen = new Set<string>()
    for (const it of ruleApplied) {
      if (it.kind !== 'door' && !it.door_object_id) continue
      const oid = it.door_object_id ?? it.room_object_id
      if (seen.has(oid)) continue
      const ld = p.layout.doors.find(d => d.object_id === oid)
      if (!ld) continue
      seen.add(oid)
      out.push({ id: ld.object_id, x: ld.x, y: ld.y, kind: 'confirmed', aria: `按核对口径：${it.place ?? it.category}` })
    }
    return out
  }, [p.layer, p.layout, ruleApplied])
  const ruleByRoom = useMemo(() => new Map((ruleApplied ?? []).filter(it => it.kind !== 'door' && !it.door_object_id).map(it => [it.target_room_object_id ?? it.room_object_id, it])), [ruleApplied])
  const ruleByDoor = useMemo(() => new Map((ruleApplied ?? []).filter(it => it.kind === 'door' || !!it.door_object_id).map(it => [it.door_object_id ?? it.room_object_id, it])), [ruleApplied])
  const rooms = useMemo(() => {
    if (p.layer === 'plan' && p.layout) return p.layout.rooms.map(r => resultRoom(r, p.hiCat, viewer?.username))
    if (p.layer !== 'anno' || !p.layout) return []
    const out = [...ruleRooms]
    if (p.giveRoom && !ruleByRoom.has(p.giveRoom.objectId)) {
      const lr = p.layout.rooms.find(r => r.object_id === p.giveRoom!.objectId)
      if (lr) {
        const st = lr.state === '确定' ? 'sure' : lr.state === 'AI 推测' ? 'ai' : lr.state === '未识别' ? 'unknown' : lr.state === '你已确认' ? 'confirmed' : 'guess'
        out.push({ id: lr.object_id, outline: lr.outline, ...(lr.outlines ? { outlines: lr.outlines } : {}), state: st,
          name: lr.name || lr.category || '未识别房间', area: lr.area_m2 == null ? '' : lr.area_m2.toFixed(2),
          tag: '', aria: `给出核对口径：${lr.name || lr.category || '未识别房间'}` })
      }
    }
    return out
  }, [p.layer, p.layout, p.hiCat, ruleRooms, p.giveRoom, ruleByRoom, viewer?.username])
  const ruleSel = p.rules?.selected ?? ''
  const doors: CvDoor[] = p.layer === 'plan' && p.layout ? p.layout.doors.map(d => ({
    id: d.object_id, x: d.x, y: d.y, kind: d.confirmed || d.carried ? 'confirmed' : d.uncertain ? 'uncertain' : 'plain',
    aria: '门', sidePts: d.side_pts,
  })) : []
  const ruleSelItem = ruleSel ? (ruleApplied ?? []).find(it => ruleKey(it) === ruleSel) : undefined
  const emptyViews: CvEmptyView[] = useMemo(() => (p.layer === 'plan' && p.layout
    ? p.layout.views.filter(v => v.plan_status !== '可处理' && v.box).map(v => ({ view_id: v.view_id, title: v.title, box: v.box!, text: `这张平面没有建出平面模型${v.plan_reason ? `（${v.plan_reason}）` : ''}` }))
    : []), [p.layer, p.layout])

  const pick = (code: string) => { p.rules?.onSelect(''); p.onSelect(p.selected === code || found?.mark.code === code ? '' : code) }
  const pickMember = (code: string) => {
    p.onSelect(code)
    const l = locate(pages, code)
    if (l && cv.current) { const b = markWorldBox(l.page, l.member ?? l.mark); cv.current.focusPoint((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) }
  }

  const rulePopFor = (api: CanvasApi) => {
    if (!ruleSelItem || p.layer !== 'anno' || !p.rules || !p.layout) return null
    let anchor: { l: number; r: number; t: number; b: number }
    if (ruleSelItem.kind === 'door' || ruleSelItem.door_object_id) {
      const ld = p.layout.doors.find(d => d.object_id === (ruleSelItem.door_object_id ?? ruleSelItem.room_object_id))
      if (!ld) return null
      const [px, py] = api.toScreen(ld.x, ld.y)
      anchor = { l: px - 14, r: px + 14, t: py - 14, b: py + 14 }
    } else {
      const lr = p.layout.rooms.find(r => r.object_id === (ruleSelItem.target_room_object_id ?? ruleSelItem.room_object_id))
      if (!lr) return null
      const b = bboxOf(lr.outline)
      const [l, t] = api.toScreen(b[0], b[3])
      const [r, bt] = api.toScreen(b[2], b[1])
      anchor = { l, r, t, b: bt }
    }
    return (
      <AnnoPop anchor={anchor} size={api.size} code={ruleSel} label="按口径判定">
        <RulePopBody it={ruleSelItem} taskId={p.rules.taskId} readOnly={p.rules.readOnly} onClose={() => p.rules!.onSelect('')} onViewRules={p.rules.onViewRules}
          onChanged={p.rules.onChanged} onUnauthorized={p.rules.onUnauthorized} />
      </AnnoPop>
    )
  }
  const givePopFor = (api: CanvasApi) => {
    if (!p.giveRoom || p.layer !== 'anno' || !p.layout) return null
    const lr = p.layout.rooms.find(r => r.object_id === p.giveRoom!.objectId)
    if (!lr) return null
    const b = bboxOf(lr.outline)
    const [l, t] = api.toScreen(b[0], b[3])
    const [r, bt] = api.toScreen(b[2], b[1])
    const title = `${lr.unit ? `${lr.unit} · ` : ''}${lr.name || lr.category || '未识别房间'}`
    return (
      <AnnoPop anchor={{ l, r, t, b: bt }} size={api.size} code={`give-${lr.object_id}-${p.giveRoom.category}`} label="给出核对口径" bottomPad={72}>
        <div className="pop-head" data-testid="rule-give-head">
          <strong className="rl-pop-place">{title}</strong>
          <button type="button" className="btn btn-ghost btn-sm pop-close" aria-label="关闭" data-testid="pop-close" onClick={p.giveRoom.onClose}><IconX size={14} /></button>
        </div>
        <GiveRule key={`${lr.object_id}|${p.giveRoom.category}`} taskId={p.taskId} version={p.giveRoom.version} room={lr}
          categories={p.layout.categories} initialCategory={p.giveRoom.category} inProject={p.giveRoom.inProject}
          onSaved={t => { p.giveRoom!.onClose(); p.giveRoom!.onSaved(t) }} onUnauthorized={p.giveRoom.onUnauthorized} />
      </AnnoPop>
    )
  }
  const popFor = (api: CanvasApi) => {
    if (!found || p.layer !== 'anno') return null
    const { pg, mark, member } = found
    const b = markWorldBox(pg, member ?? mark)
    const [l, t] = api.toScreen(b[0], b[3])
    const [r, bt] = api.toScreen(b[2], b[1])
    const row = rowByCode.get(p.selected) ?? (mark.members ? rowByCode.get(mark.members[0].code) : undefined)
    const label = row ? rowLabel(p.labels, row) : undefined
    const give = !mark.members?.length || member ? p.giveFor?.(row, member) : undefined
    const myRuleMeta = p.myRuleMetaFor?.(member?.code ?? mark.members?.[0]?.code ?? mark.code)
    return (
      <AnnoPop tidy anchor={{ l, r, t, b: bt }} size={api.size} code={member?.code ?? mark.code} label={`批注 ${!member && mark.members?.length ? mark.label ?? mark.code : myRuleMeta?.displayCode ?? mark.label ?? mark.code}`} bottomPad={row ? 72 : 0}>
        <PopBody row={row} rows={rowByCode} mark={mark} member={member} label={label} note={p.noteOf(row)} readOnly={p.readOnly} onSend={p.onSend} onClose={() => p.onSelect('')} onPickMember={pickMember}
          onShowInList={p.onShowInList ? () => p.onShowInList!(member?.code ?? (mark.members ? mark.members[0].code : mark.code)) : undefined}
          give={myRuleMeta ? undefined : give} myRuleMeta={myRuleMeta} />
      </AnnoPop>
    )
  }

  const panTool = tool === 'pan'
  const capturing = commentsOn && (tool === 'comment' || tool === 'pen')
  /** 批注编号标签的屏幕矩形（评论图钉让开它们） */
  const avoidOf = (api: CanvasApi): Rect[] => {
    if (p.layer !== 'anno') return []
    const out: Rect[] = []
    for (const { pg } of visible) {
      const rects = labelRects.current.get(pg.page_id)
      if (!rects?.length) continue
      const [x0, y0] = api.toScreen(pg.box[0], pg.box[3])
      const [x1] = api.toScreen(pg.box[2], pg.box[1])
      const k = (x1 - x0) / pg.width
      for (const r of rects) out.push({ x: x0 + r.x * k, y: y0 + r.y * k, w: r.w * k, h: r.h * k })
    }
    return out
  }
  return (
    <PlanCanvas ref={cv} taskId={p.taskId} canvas={p.canvas} baseImages={p.baseImages} admin={p.readOnly} rooms={p.deletedRoomId ? [...rooms, ...(p.layout?.origin_rooms ?? []).filter(r => r.object_id === p.deletedRoomId).map(r => ({
      id: r.object_id, outline: r.outline, state: 'sure' as const, name: '已删除', area: '', tag: '', aria: '已删除', deleted: true,
    }))] : rooms} doors={p.layer === 'plan' ? doors : ruleDoors} emptyViews={emptyViews} inert={p.layer !== 'anno' || (!ruleRooms.length && !ruleDoors.length && !p.giveRoom)}
      tools={tools} tool={tool} onTool={setTool} selected={ruleSelItem ? { kind: (ruleSelItem.kind === 'door' || ruleSelItem.door_object_id) ? 'door' : 'room', id: (ruleSelItem.kind === 'door' || ruleSelItem.door_object_id) ? (ruleSelItem.door_object_id ?? ruleSelItem.room_object_id) : (ruleSelItem.target_room_object_id ?? ruleSelItem.room_object_id) } : p.giveRoom ? { kind: 'room', id: p.giveRoom.objectId } : null}
      onPick={(kind, id) => { const it = kind === 'door' ? ruleByDoor.get(id) : kind === 'room' ? ruleByRoom.get(id) : undefined; if (it && p.rules) { p.onSelect(''); p.giveRoom?.onClose(); p.rules.onSelect(p.rules.selected === ruleKey(it) ? '' : ruleKey(it)) } }}
      onBackground={() => { p.onSelect(''); p.rules?.onSelect(''); p.giveRoom?.onClose(); setOpenKey(null) }}
      canUndo={draft?.kind === 'stroke'} canRedo={!!redoDraft && !draft} onUndo={undo} onRedo={redo}
      header={<>
        {p.header(id => cv.current?.jumpToView(id))}
        {p.layer === 'plan' && <PlanLegend />}
      </>}
      onViewport={onViewport} floating={p.floating}>
      {api => (
        <>
          {p.layer === 'anno' && visible.map(({ pg, marks }) => <PageLayer key={pg.page_id} pg={pg} marks={marks} tempMark={p.tempLocate && found?.temporary && found.pg.page_id === pg.page_id ? found.mark : null} api={api} selected={p.selected} fresh={fresh} showSuggest={p.showSuggest} inert={panTool || capturing} onPick={pick} onLabelRects={onLabelRects} displayCodeOf={p.myRuleMetaFor ? code => p.myRuleMetaFor!(code)?.displayCode : undefined} />)}
          {popFor(api)}
          {rulePopFor(api)}
          {givePopFor(api)}
          {commentsOn && <CommentLayer api={api} tool={tool} views={p.canvas.views} threads={p.commentsHidden ? [] : comments.threads} openKey={p.commentsHidden ? null : openKey} onOpen={setOpenKey} draft={draft} onDraft={setDraft} avoid={() => avoidOf(api)} act={actions} />}
        </>
      )}
    </PlanCanvas>
  )
})

/** 一页批注：放在这一页世界坐标范围对应的屏幕矩形上（看不到的页不画） */
function PageLayer({ pg, marks, tempMark, api, selected, fresh, showSuggest, inert, onPick, onLabelRects, displayCodeOf }: {
  pg: PlacedPage; marks: AnnotationMark[]; tempMark?: AnnotationMark | null; api: CanvasApi; selected: string; fresh: Set<string>; showSuggest: boolean; inert: boolean; onPick: (c: string) => void
  onLabelRects: (pageId: string, rects: Rect[]) => void
  displayCodeOf?: (code: string) => string | undefined
}) {
  const [x0, y0] = api.toScreen(pg.box[0], pg.box[3])
  const [x1, y1] = api.toScreen(pg.box[2], pg.box[1])
  if (x1 < -20 || x0 > api.size.w + 20 || y1 < -20 || y0 > api.size.h + 20 || x1 - x0 < 2 || (!marks.length && !tempMark)) return null
  const k = (x1 - x0) / pg.width
  return (
    <div className={'rs-page' + (inert ? ' no-hit' : '')} data-testid="anno-page" data-page={pg.page_id} data-title={pg.title} style={{ left: x0, top: y0, width: x1 - x0, height: y1 - y0 }}>
      <MarkLayer page={pg} marks={marks} tempMark={tempMark} selected={selected} onPick={onPick} showSuggest={showSuggest} fresh={fresh} k={k} onLabelRects={onLabelRects} displayCodeOf={displayCodeOf} />
    </div>
  )
}

