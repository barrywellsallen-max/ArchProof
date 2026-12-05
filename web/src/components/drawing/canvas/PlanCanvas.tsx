import { useVisibleEffect } from '../Retained'
// 整套图画布（阶段 3 任务 ②，画板 Ⓑ；任务 ③ 的结果页 Ⓓ 复用）。
// 结构：底图（分块矢量 SVG，按视口与缩放级别只请求看得到的块）+ 矢量交互层（房间多边形、门，世界坐标 → 屏幕坐标用同一套变换）+
// 房间名称与面积标签（屏幕字号固定，放大后显示更多）+ 底部工具栏（工具列表由使用方传入）+ 使用方的浮动内容（卡片、右上悬浮卡片）。
// 画布不认识"确认"：房间、门的显示状态与点击含义都由使用方给出（CvRoom / CvDoor / onPick），不在这里推算类别、面积或结论。
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type ReactNode } from 'react'
import { tileUrl } from '../../../api'
import type { Box4, CanvasInfo } from '../../../types'
import { ToolFit, ToolRedo, ToolUndo, ToolZoomIn, ToolZoomOut } from './toolIcons'
import { bboxOf, fitBox, kToSlider, scaleRange, sliderToK, tileLevel, toScreen, toWorld, visibleTiles, zoomAt, type Viewport } from './viewport'

/** disabledWhy：置灰时的原因（悬停提示与无障碍说明；阶段 3 任务 ④ 的评论 / 画笔在读不到整套图或只读查看时置灰） */
export interface CanvasTool { key: string; label: string; icon: ReactNode; disabledWhy?: string }
/** 房间的显示状态：sure 确定 / guess 推测 / ai AI 推测 / unknown 未识别 / confirmed 你已确认 */
export type CvState = 'sure' | 'guess' | 'ai' | 'unknown' | 'confirmed'
export interface CvRoom {
  id: string; outline: [number, number][]; /** 跨墙合并的房间有几块轮廓（outline 是其中较大的一块） */ outlines?: [number, number][][]; state: CvState; name: string; area: string; tag: string; aria: string; muted?: boolean; flash?: boolean
  /** 结果页功能格局层（任务 ③）：类别底色的键（styles.css 的 .catc-*）、高亮（功能分区表点了这一类）与淡化（其余） */
  deleted?: boolean; catKey?: string; hi?: boolean; dim?: boolean
}
/** 门的显示：uncertain 两侧不确定（橙色圆点）/ confirmed 已确认 / plain 普通门 */
export interface CvDoor { id: string; x: number; y: number; kind: 'uncertain' | 'confirmed' | 'plain'; aria: string; flash?: boolean; sidePts?: [number, number][] }
export interface CvEmptyView { view_id: string; title: string; box: Box4; text: string }

export interface PlanCanvasHandle {
  fit(): void
  jumpToView(viewId: string): void
  focusBox(box: Box4): void
  /** 把世界坐标点移到视口中间（half：视口大致覆盖的世界宽度的一半，mm；默认保持当前比例） */
  focusPoint(x: number, y: number, half?: number): void
  center(): [number, number] | null
}

export interface CanvasApi { toScreen: (x: number, y: number) => [number, number]; /** 画布内的屏幕坐标（相对画布左上角）→ 世界坐标 */ toWorld: (sx: number, sy: number) => [number, number]; size: { w: number; h: number } }

interface Props {
  taskId: string
  canvas: CanvasInfo
  rooms: CvRoom[]
  doors: CvDoor[]
  emptyViews?: CvEmptyView[]
  tools: CanvasTool[]
  tool: string
  onTool: (key: string) => void
  selected: { kind: 'room' | 'door'; id: string } | null
  onPick: (kind: 'room' | 'door', id: string) => void
  onBackground?: () => void
  /** 房间与门不响应点击（结果页的功能格局层只显示，不弹卡片） */
  inert?: boolean
  /** 画线模式（任务 ⑤b 的切分）：背景上按下不拖动画布，指针交给画布里的画线层（data-drawlayer）；滚轮缩放照常 */
  drawMode?: boolean
  /** 没有分块底图接口时：底图改为按世界坐标范围摆放的整张 SVG（每页原图） */
  baseImages?: { id: string; box: Box4; url: string }[]
  /** 管理后台只读查看：分块底图改走 /api/admin/drawing/check/... */
  admin?: boolean
  canUndo?: boolean
  canRedo?: boolean
  onUndo?: () => void
  onRedo?: () => void
  /** 画布上方一行（图例等）；缩放比例只在底部工具栏显示 */
  header?: ReactNode
  /** 底部提示条（边界三件工具本任务只显示提示） */
  hint?: string
  /** 在画布内、高于交互层的内容：卡片等，按屏幕坐标定位 */
  children?: (api: CanvasApi) => ReactNode
  /** 右上悬浮卡片、右下按钮等 */
  floating?: ReactNode
  /** 视口变化时通知（使用方据此判断"当前在看哪张视图"） */
  onViewport?: (info: { center: [number, number]; k: number }) => void
}

const STATE_CLASS: Record<CvState, string> = { sure: 'st-sure', guess: 'st-guess', ai: 'st-ai', unknown: 'st-unknown', confirmed: 'st-confirmed' }

interface Label { id: string; x: number; y: number; w: number; name: string; area: string; tag: string; state: CvState; showArea: boolean; showTag: boolean }

/** 房间标签避让：先放大房间；屏幕字号固定，放不下的先省标签、放大后显示更多 */
function layoutLabels(rooms: CvRoom[], vp: Viewport, box: Box4, w: number, h: number, selectedId: string | null): Label[] {
  const items = rooms.map(r => {
    const bb = bboxOf((r.outlines ?? [r.outline]).flat() as [number, number][])
    const [sx0, sy1] = toScreen(vp, box, bb[0], bb[1])
    const [sx1, sy0] = toScreen(vp, box, bb[2], bb[3])
    return { r, sx0, sy0, sx1, sy1, rw: sx1 - sx0, rh: sy1 - sy0 }
  }).filter(i => i.sx1 > 0 && i.sx0 < w && i.sy1 > 0 && i.sy0 < h)
  items.sort((a, b) => b.rw * b.rh - a.rw * a.rh)
  const placed: { x0: number; y0: number; x1: number; y1: number }[] = []
  const out: Label[] = []
  for (const it of items) {
    const name = it.r.name
    const nameW = Math.max(18, name.length * 13 + 6)
    const showArea = it.rh >= 40 && it.rw >= 64
    const showTag = !!it.r.tag && it.rh >= 58 && it.rw >= 70
    const forced = it.r.id === selectedId
    if (!forced && (it.rw < nameW + 6 || it.rh < 20)) continue
    const lines = 1 + (showArea ? 1 : 0) + (showTag ? 1 : 0)
    const lw = Math.max(nameW, showArea ? 70 : 0, showTag ? 60 : 0)
    const lh = lines * 15
    const cx = (Math.max(it.sx0, 0) + Math.min(it.sx1, w)) / 2
    const cy = (Math.max(it.sy0, 0) + Math.min(it.sy1, h)) / 2
    const rect = { x0: cx - lw / 2, y0: cy - lh / 2, x1: cx + lw / 2, y1: cy + lh / 2 }
    if (!forced && placed.some(p => rect.x0 < p.x1 && rect.x1 > p.x0 && rect.y0 < p.y1 && rect.y1 > p.y0)) continue
    placed.push(rect)
    out.push({ id: it.r.id, x: cx, y: cy, w: lw, name, area: it.r.area, tag: it.r.tag, state: it.r.state, showArea, showTag })
  }
  return out
}

/** 画布上这些元素里按下不拖动画布（工具栏、卡片、悬浮卡片、表单控件；房间 / 门是 data-shape，另算） */
const NO_PAN = '[data-nopan], aside, select, input, button:not([data-shape])'
/** 按下时另外不拖动画布的元素：画线层 */
const NO_DOWN = `${NO_PAN}, [data-drawlayer]`

const isTyping = (t: EventTarget | null) => t instanceof HTMLElement && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)

export const PlanCanvas = forwardRef<PlanCanvasHandle, Props>(function PlanCanvas(p, ref) {
  const { canvas, taskId } = p
  const box = canvas.canvas_box
  const stageRef = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState({ w: 0, h: 0 })
  const [vp, setVp] = useState<Viewport | null>(null)
  const vpRef = useRef<Viewport | null>(null)
  vpRef.current = vp
  const sizeRef = useRef(size)
  sizeRef.current = size
  const space = useRef(false)
  const [spaceDown, setSpaceDown] = useState(false)
  const drag = useRef<{ id: number; sx: number; sy: number; ox: number; oy: number; moved: boolean; bg: boolean } | null>(null)
  const [panning, setPanning] = useState(false)

  const range = useMemo(() => (size.w > 0 && size.h > 0 ? scaleRange(box, size.w, size.h, canvas.max_zoom, canvas.tile_px) : null), [box, size, canvas.max_zoom, canvas.tile_px])
  const rangeRef = useRef(range)
  rangeRef.current = range

  // 容器尺寸：Activity 隐藏/恢复瞬间容器可能尚未重新挂入文档（宽高为 0），忽略 0×0 避免底图瓦片闪退重挂
  useVisibleEffect(() => {
    const el = stageRef.current
    if (!el) return
    const measure = () => {
      const w = el.clientWidth, h = el.clientHeight
      if (w > 0 && h > 0) setSize(prev => (prev.w === w && prev.h === h ? prev : { w, h }))
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // 首次量到尺寸时"适合窗口"；画布范围变化（换了一份图纸）时重来
  const fittedFor = useRef('')
  useEffect(() => {
    if (size.w <= 0 || size.h <= 0) return
    const key = `${taskId}|${box.join(',')}`
    if (fittedFor.current === key) return
    fittedFor.current = key
    setVp(fitBox(box, box, size.w, size.h))
  }, [size, box, taskId])

  const setView = useCallback((v: Viewport) => setVp(v), [])

  useImperativeHandle(ref, () => ({
    fit: () => { const s = sizeRef.current; if (s.w > 0) setView(fitBox(box, box, s.w, s.h)) },
    jumpToView: id => {
      const v = canvas.views.find(x => x.view_id === id)
      const s = sizeRef.current
      if (v && s.w > 0) setView(fitBox(box, v.box, s.w, s.h, 40))
    },
    focusBox: b => { const s = sizeRef.current; if (s.w > 0) setView(fitBox(box, b, s.w, s.h, 80)) },
    focusPoint: (x, y, half) => {
      const s = sizeRef.current
      const cur = vpRef.current
      if (s.w <= 0 || !cur) return
      const k = half ? Math.min(rangeRef.current?.kMax ?? cur.k, Math.max(rangeRef.current?.kMin ?? cur.k, s.w / 2 / half)) : cur.k
      setView({ k, ox: s.w / 2 - (x - box[0]) * k, oy: s.h / 2 - (box[3] - y) * k })
    },
    center: () => {
      const cur = vpRef.current
      const s = sizeRef.current
      if (!cur || s.w <= 0) return null
      return [box[0] + (s.w / 2 - cur.ox) / cur.k, box[3] - (s.h / 2 - cur.oy) / cur.k]
    },
  }), [box, canvas.views, setView])

  const onViewport = p.onViewport
  useEffect(() => {
    if (!vp || size.w <= 0 || !onViewport) return
    onViewport({ center: [box[0] + (size.w / 2 - vp.ox) / vp.k, box[3] - (size.h / 2 - vp.oy) / vp.k], k: vp.k })
  }, [vp, size, box, onViewport])

  // 滚轮缩放（以鼠标为中心）：需要非被动监听才能阻止页面滚动
  useVisibleEffect(() => {
    const el = stageRef.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      const t = e.target as HTMLElement
      if (t.closest(NO_PAN)) return
      const r = rangeRef.current
      const cur = vpRef.current
      if (!r || !cur) return
      e.preventDefault()
      const rect = el.getBoundingClientRect()
      const f = Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015))
      setView(zoomAt(cur, f, e.clientX - rect.left, e.clientY - rect.top, r.kMin, r.kMax))
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [setView])

  // 按住空格拖动
  useVisibleEffect(() => {
    const dn = (e: KeyboardEvent) => { if (e.code === 'Space' && !isTyping(e.target)) { if (!space.current) { space.current = true; setSpaceDown(true) } e.preventDefault() } }
    const up = (e: KeyboardEvent) => { if (e.code === 'Space') { space.current = false; setSpaceDown(false) } }
    window.addEventListener('keydown', dn)
    window.addEventListener('keyup', up)
    return () => { window.removeEventListener('keydown', dn); window.removeEventListener('keyup', up) }
  }, [])

  const panTool = p.tool === 'pan'
  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button === 2 || !vpRef.current) return
    const t = e.target as HTMLElement
    if (t.closest(NO_DOWN)) return
    const onShape = !!t.closest('[data-shape]')
    const can = e.button === 1 || space.current || panTool || (!onShape && !p.drawMode)
    if (!can) return
    if (e.button === 1) e.preventDefault()
    drag.current = { id: e.pointerId, sx: e.clientX, sy: e.clientY, ox: vpRef.current.ox, oy: vpRef.current.oy, moved: false, bg: !onShape && e.button === 0 && !space.current }
  }
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current
    const cur = vpRef.current
    if (!d || !cur || d.id !== e.pointerId) return
    const dx = e.clientX - d.sx
    const dy = e.clientY - d.sy
    if (!d.moved && Math.hypot(dx, dy) < 4) return
    if (!d.moved) { d.moved = true; setPanning(true); stageRef.current?.setPointerCapture(e.pointerId) }       // 真的拖动了才捕获指针，普通点击不受影响
    setView({ k: cur.k, ox: d.ox + dx, oy: d.oy + dy })
  }
  const endDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current
    if (!d || d.id !== e.pointerId) return
    drag.current = null
    setPanning(false)
    try { stageRef.current?.releasePointerCapture(e.pointerId) } catch { /* 已释放 */ }
    if (!d.moved && d.bg && !panTool) p.onBackground?.()
  }

  // 缩放按钮、滑条
  const zoomBy = (f: number) => {
    const r = rangeRef.current
    const cur = vpRef.current
    const s = sizeRef.current
    if (r && cur) setView(zoomAt(cur, f, s.w / 2, s.h / 2, r.kMin, r.kMax))
  }
  const setSlider = (v: number) => {
    const r = rangeRef.current
    const cur = vpRef.current
    const s = sizeRef.current
    if (!r || !cur) return
    const k = sliderToK(v, r.kMin, r.kMax)
    setView(zoomAt(cur, k / cur.k, s.w / 2, s.h / 2, r.kMin, r.kMax))
  }
  const fitNow = () => { if (size.w > 0) setView(fitBox(box, box, size.w, size.h)) }

  const dpr = typeof window !== 'undefined' ? Math.min(2, window.devicePixelRatio || 1) : 1
  const z = vp ? tileLevel(box, vp.k, canvas.max_zoom, canvas.tile_px, dpr) : 0
  const tiles = useMemo(() => {
    if (!vp || size.w <= 0) return []
    const out = visibleTiles(box, vp, z, size.w, size.h)
    if (z >= 1) out.unshift(...visibleTiles(box, vp, Math.max(0, z - 2), size.w, size.h))      // 较粗一级垫在下面，细块加载前不露白
    return out
  }, [vp, size, box, z])

  const labels = useMemo(() => (vp && size.w > 0 ? layoutLabels(p.rooms, vp, box, size.w, size.h, p.selected?.kind === 'room' ? p.selected.id : null) : []),
    [vp, size, box, p.rooms, p.selected])

  const dimIds = useMemo(() => new Set(p.rooms.filter(r => r.dim).map(r => r.id)), [p.rooms])
  const api: CanvasApi | null = vp ? { toScreen: (x, y) => toScreen(vp, box, x, y), toWorld: (sx, sy) => toWorld(vp, box, sx, sy), size } : null
  const pct = vp && range ? Math.round((vp.k / range.kFit) * 100) : 100
  const slider = vp && range ? Math.max(0, Math.min(100, kToSlider(vp.k, range.kMin, range.kMax))) : 0

  const tf = vp ? `translate(${vp.ox - box[0] * vp.k} ${vp.oy + box[3] * vp.k}) scale(${vp.k} ${-vp.k})` : ''
  const sel = p.selected
  const inView = (x: number, y: number) => { if (!vp) return false; const [sx, sy] = toScreen(vp, box, x, y); return sx > -20 && sx < size.w + 20 && sy > -20 && sy < size.h + 20 }

  return (
    <div className="pc" data-testid="plan-canvas">
      <div className="pc-bar">
        {p.header}
        <span className="grow" />
      </div>
      <div className="pc-main">
        <div ref={stageRef} className={'pc-stage' + (panTool || spaceDown ? ' can-pan' : '') + (panning ? ' panning' : '')} data-testid="canvas-stage"
          data-k={vp ? vp.k.toExponential(4) : ''} data-z={z} data-pct={pct} data-tiles={tiles.length}
          data-tool={p.tool} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={endDrag} onPointerCancel={endDrag}>
          {vp && (
            <>
              <div className="pc-tiles" aria-hidden="true">
                {p.baseImages?.map(b => {
                  const [bx0, by0] = toScreen(vp, box, b.box[0], b.box[3])
                  const [bx1, by1] = toScreen(vp, box, b.box[2], b.box[1])
                  return <img key={b.id} className="pc-base-img" data-testid="canvas-base-img" src={b.url} alt="" draggable={false} style={{ left: bx0, top: by0, width: bx1 - bx0, height: by1 - by0 }} />
                })}
                {!p.baseImages && tiles.map(t => {
                  const l = Math.round(t.left), tp = Math.round(t.top)
                  return (
                    <div className="pc-tile" key={`${t.z}/${t.x}/${t.y}`} data-testid="canvas-tile" data-z={t.z} data-x={t.x} data-y={t.y}
                      style={{ left: l, top: tp, width: Math.round(t.left + t.size) - l, height: Math.round(t.top + t.size) - tp }}>
                      <img src={tileUrl(taskId, t.z, t.x, t.y, p.admin)} alt="" draggable={false} decoding="async"
                        onLoad={e => { e.currentTarget.dataset.ready = '1' }}
                        onError={e => { const par = e.currentTarget.parentElement; if (par) par.dataset.empty = '1' }} />
                    </div>
                  )
                })}
              </div>
              {(p.emptyViews ?? []).map(v => {
                const [x0, y0] = toScreen(vp, box, v.box[0], v.box[3])
                const [x1, y1] = toScreen(vp, box, v.box[2], v.box[1])
                return (
                  <div className="pc-empty-view" key={v.view_id} data-testid="canvas-empty-view" data-view={v.view_id} style={{ left: x0, top: y0, width: x1 - x0, height: y1 - y0 }}>
                    <span>{v.text}</span>
                  </div>
                )
              })}
              <svg className={'pc-overlay' + (panTool || p.inert ? ' no-hit' : '')} width={size.w} height={size.h} aria-hidden="false">
                <g transform={tf}>
                  {p.rooms.flatMap(r => (r.outlines ?? [r.outline]).map((o, i) => (
                    <polygon key={i ? `${r.id}~${i}` : r.id} className={`pc-room ${STATE_CLASS[r.state]}` + (r.catKey ? ` cat catc-${r.catKey}` : '') + (sel?.kind === 'room' && sel.id === r.id ? ' sel' : '') + (r.deleted ? ' deleted' : '') + (r.flash ? ' flash' : '') + (r.muted ? ' muted' : '') + (r.hi ? ' hi' : '') + (r.dim ? ' dim' : '')}
                      points={o.map(q => `${q[0]},${q[1]}`).join(' ')} data-shape="room" data-testid={i ? 'canvas-room-piece' : 'canvas-room'} data-id={r.id} data-state={r.state}
                      role="button" aria-label={r.aria} onClick={() => p.onPick('room', r.id)} />
                  )))}
                  {p.doors.filter(d => d.sidePts?.length === 2).map(d => <g key={d.id} className={`pc-door-link ${d.kind}`} data-testid="canvas-door-link" data-id={d.id}>
                    <line x1={d.sidePts![0][0]} y1={d.sidePts![0][1]} x2={d.sidePts![1][0]} y2={d.sidePts![1][1]} vectorEffect="non-scaling-stroke" />
                    {d.sidePts!.map((pt, i) => <circle key={i} cx={pt[0]} cy={pt[1]} r={4 / vp.k} />)}
                  </g>)}
                </g>
              </svg>
              <div className="pc-labels" aria-hidden="true">
                {labels.map(l => (
                  <div key={l.id} className={`pc-label ${STATE_CLASS[l.state]}` + (dimIds.has(l.id) ? ' dim' : '')} data-testid="canvas-label" data-id={l.id} style={{ left: l.x, top: l.y, width: l.w }}>
                    <span className="n">{l.name}</span>
                    {l.showArea && l.area && <span className="a num">{l.area} m²</span>}
                    {l.showTag && <span className="t">{l.tag}</span>}
                  </div>
                ))}
              </div>
              {p.doors.filter(d => d.sidePts?.length !== 2 && inView(d.x, d.y)).map(d => {
                const [sx, sy] = toScreen(vp, box, d.x, d.y)
                return (
                  <button type="button" key={d.id} className={`pc-door ${d.kind}` + (sel?.kind === 'door' && sel.id === d.id ? ' sel' : '') + (d.flash ? ' flash' : '') + (panTool || p.inert ? ' no-hit' : '')}
                    style={{ left: sx, top: sy }} data-shape="door" data-testid="canvas-door" data-id={d.id} data-kind={d.kind} aria-label={d.aria} title={d.aria}
                    onClick={() => p.onPick('door', d.id)} />
                )
              })}
            </>
          )}
          {api && p.children?.(api)}

          <div className="pc-toolbar" role="toolbar" aria-label="画布工具" data-nopan="1" data-testid="canvas-toolbar">
            {p.tools.map(t => (
              <button key={t.key} type="button" className={'pc-tool' + (p.tool === t.key ? ' on' : '')} aria-pressed={p.tool === t.key} aria-label={t.label}
                disabled={!!t.disabledWhy} title={t.disabledWhy || undefined} data-why={t.disabledWhy || undefined}
                data-testid={`canvas-tool-${t.key}`} onClick={() => p.onTool(t.key)}>
                {t.icon}<span className="pc-tip" aria-hidden="true">{t.disabledWhy ? `${t.label}（${t.disabledWhy}）` : t.label}</span>
              </button>
            ))}
            <span className="pc-sep" aria-hidden="true" />
            <button type="button" className="pc-tool" aria-label="缩小" data-testid="canvas-zoom-out" onClick={() => zoomBy(1 / 1.25)}><ToolZoomOut /><span className="pc-tip" aria-hidden="true">缩小</span></button>
            <label className="pc-zoom">
              <input className="pc-range" type="range" min={0} max={100} step={1} value={Math.round(slider)} aria-label="缩放比例" data-testid="canvas-zoom-slider"
                onChange={e => setSlider(Number(e.target.value))} />
              <span className="small num pc-zoom-n" data-testid="canvas-zoom-pct">{pct}%</span>
            </label>
            <button type="button" className="pc-tool" aria-label="放大" data-testid="canvas-zoom-in" onClick={() => zoomBy(1.25)}><ToolZoomIn /><span className="pc-tip" aria-hidden="true">放大</span></button>
            <button type="button" className="pc-tool" aria-label="适合窗口" data-testid="canvas-fit" onClick={fitNow}><ToolFit /><span className="pc-tip" aria-hidden="true">适合窗口</span></button>
            <span className="pc-sep" aria-hidden="true" />
            <button type="button" className="pc-tool" aria-label="撤销" data-testid="canvas-undo" disabled={!p.canUndo} onClick={p.onUndo}><ToolUndo /><span className="pc-tip" aria-hidden="true">撤销</span></button>
            <button type="button" className="pc-tool" aria-label="重做" data-testid="canvas-redo" disabled={!p.canRedo} onClick={p.onRedo}><ToolRedo /><span className="pc-tip" aria-hidden="true">重做</span></button>
          </div>
          {p.floating}
        </div>
        {p.hint && <div className="pc-hint" role="status" data-testid="canvas-hint">{p.hint}</div>}
      </div>
    </div>
  )
})
