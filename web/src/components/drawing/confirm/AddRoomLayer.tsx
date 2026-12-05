import { useId, useState } from 'react'
import type { CanvasApi } from '../canvas/PlanCanvas'
import type { Box4, LayoutRoom, PolygonAdd, Ring } from '../../../types'
import { overlapsFor } from './boundary'
import { areaM2, dist, nearestOnSeg, selfIntersects, snapPoint, type Pt, type SnapSource } from './geom'

export const insideBox = ([x, y]: Pt, box: Box4) => x >= box[0] && x <= box[2] && y >= box[1] && y <= box[3]
export const blockedOverlap = (hits: ReturnType<typeof overlapsFor>) =>
  hits.some(({ room, area }) => area > 0.5 && room.boundary_edit && room.boundary_edit.kind !== 'clipped')
export const overlapText = (room: LayoutRoom) => `重叠部分会从「${room.name || room.category || '无名称房间'}」里扣掉`

export function OverlapHatch({ api, hits }: { api: CanvasApi; hits: ReturnType<typeof overlapsFor> }) {
  const pattern = useId()
  return <svg className="bd-svg" width={api.size.w} height={api.size.h} aria-hidden="true">
    <defs><pattern id={pattern} width="8" height="8" patternUnits="userSpaceOnUse">
      <path d="M-2 2L2 -2M0 8L8 0M6 10L10 6" className="bd-add-stripe" />
    </pattern></defs>
    {hits.flatMap(({ room, rings }) => rings.map((polygon, i) => <path key={`${room.object_id}-${i}`}
      d={polygon.map(ring => `M${ring.map(q => api.toScreen(...q).join(',')).join('L')}Z`).join(' ')}
      fillRule="evenodd" fill={`url(#${pattern})`} data-testid="add-overlap-hatch" />))}
  </svg>
}

export function AddRoomLayer({ api, viewId, box, walls, rooms, categories, onSave, onCancel }: {
  api: CanvasApi; viewId: string; box: Box4 | null; walls: SnapSource | null; rooms: LayoutRoom[]; categories: string[]
  onSave: (value: PolygonAdd) => void; onCancel: () => void
}) {
  const [undo, setUndo] = useState<Ring[]>([])
  const [redo, setRedo] = useState<Ring[]>([])
  const [points, setPoints] = useState<Ring>([])
  const [hover, setHover] = useState<ReturnType<typeof snapPoint> | null>(null)
  const [menu, setMenu] = useState<{ at: Pt; index: number; insert?: Pt } | null>(null)
  const [closed, setClosed] = useState(false)
  const [category, setCategory] = useState('')
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const replace = (next: Ring) => {
    setUndo([...undo, points]); setRedo([]); setPoints(next); setError(''); setMenu(null); setClosed(false)
  }
  const locate = (at: Pt, shift: boolean) => {
    const raw = api.toWorld(...at)
    const prev = points.at(-1)
    if (!prev || !shift) return snapPoint(raw, walls)
    const fix = Math.abs(raw[0] - prev[0]) >= Math.abs(raw[1] - prev[1]) ? 1 : 0
    raw[fix] = prev[fix]
    const snapped = snapPoint(raw, walls)
    if (Math.abs(snapped.pt[fix] - prev[fix]) > 1) return { pt: raw, guide: null }
    const pt: Pt = [...snapped.pt]
    pt[fix] = prev[fix]
    return { ...snapped, pt }
  }
  const hits = closed ? overlapsFor(points, rooms, viewId) : []
  const close = () => {
    if (points.length < 3 || selfIntersects(points) || areaM2(points) < 1) {
      setError('房间至少要有 3 个端点，面积至少 1 m²，且边界不能自相交'); return
    }
    if (blockedOverlap(overlapsFor(points, rooms, viewId))) {
      setError('不能与已修改边界或另一个新增房间重叠超过 0.5 m²'); return
    }
    setClosed(true); setHover(null); setError('')
  }
  const screen = (p: Pt) => api.toScreen(...p)
  const coords = (r: Ring) => r.map(p => screen(p).join(',')).join(' ')
  const offset = (e: { clientX: number; clientY: number; currentTarget: HTMLDivElement }): Pt => {
    const r = e.currentTarget.getBoundingClientRect()
    return [e.clientX - r.left, e.clientY - r.top]
  }
  return <div className="bd-layer" data-testid="add-room-layer">
    <svg className="bd-svg" width={api.size.w} height={api.size.h} aria-hidden="true">
      {closed ? <polygon className="bd-live" points={coords(points)} /> :
        <polyline fill="none" className="bd-cut drawing" points={coords(hover && points.length ? [...points, hover.pt] : points)} />}
      {points.map((p, i) => <circle key={i} className="bd-guide-pt" cx={screen(p)[0]} cy={screen(p)[1]} r={i === 0 ? 6 : 4} data-testid="add-vertex" />)}
      {hover?.guide?.kind === 'wall' && hover.guide.a && hover.guide.b && <line className="bd-guide"
        x1={screen(hover.guide.a)[0]} y1={screen(hover.guide.a)[1]} x2={screen(hover.guide.b)[0]} y2={screen(hover.guide.b)[1]}
        data-testid="bd-guide" data-kind="wall" />}
      {hover?.guide && hover.guide.kind !== 'wall' && <circle className="bd-guide-pt" cx={screen(hover.pt)[0]} cy={screen(hover.pt)[1]} r={9} data-testid="bd-guide" data-kind={hover.guide.kind} />}
    </svg>
    {closed && <OverlapHatch api={api} hits={hits} />}
    {!closed && <div className="bd-draw" data-drawlayer="1" data-testid="add-room-draw"
      onPointerMove={e => setHover(locate(offset(e), e.shiftKey))} onPointerLeave={() => setHover(null)}
      onClick={e => {
        const at = offset(e)
        if (e.altKey) return
        if (points.length >= 3 && dist(at, screen(points[0])) <= 10) { close(); return }
        const { pt } = locate(at, e.shiftKey)
        if (!box || !insideBox(pt, box)) { setError('房间要画在一张平面图里'); return }
        if (points.length && dist(pt, points.at(-1)!) < 1) return
        replace([...points, pt])
      }}
      onContextMenu={e => {
        e.preventDefault()
        const at = offset(e)
        const vertices = points.map(screen)
        const index = vertices.findIndex(p => dist(p, at) <= 8)
        const edge = vertices.findIndex((p, i) => i + 1 < vertices.length && nearestOnSeg(at, p, vertices[i + 1]).d <= 8)
        if (index >= 0 || edge >= 0) setMenu({ at, index: index >= 0 ? index : edge + 1,
          insert: index >= 0 ? undefined : api.toWorld(...nearestOnSeg(at, vertices[edge], vertices[edge + 1]).pt) })
      }} />}
    {menu && <div className="bd-menu" role="menu" data-nopan="1" style={{ left: Math.max(0, Math.min(menu.at[0], api.size.w - 160)), top: Math.max(0, menu.at[1] - 36) }}>
      <button type="button" role="menuitem" onClick={() => replace([...points.slice(0, menu.index), ...(menu.insert ? [menu.insert] : []), ...points.slice(menu.index + (menu.insert ? 0 : 1))])}>
        {menu.insert ? '增加端点' : '删除端点'}
      </button>
    </div>}
    <div className="bd-panel cf-add-panel" data-nopan="1">
      <strong>新增房间</strong>
      {closed ? <>
        <label>类别<select aria-label="新增房间类别" value={category} onChange={e => setCategory(e.target.value)}>
          <option value="">请选择类别</option>
          {categories.map(c => <option key={c}>{c}</option>)}
        </select></label>
        <label>名称（可选）<input maxLength={40} aria-label="新增房间名称" value={name} onChange={e => setName(e.target.value)} /></label>
        {hits.map(({ room }) => <span key={room.object_id}>{overlapText(room)}</span>)}
        <button type="button" className="btn pri" disabled={!category} onClick={() => onSave({ view_id: viewId, outline: points, category, ...(name.trim() ? { name: name.trim() } : {}) })}>完成新增</button>
        <button type="button" className="btn" onClick={() => setClosed(false)}>继续画轮廓</button>
      </> : <>
        <span>逐点画轮廓，点起点闭合。按住 Shift 锁定水平或垂直。</span>
        <div className="cf-add-actions">
          <button type="button" className="btn" disabled={!undo.length} onClick={() => { setRedo([...redo, points]); setPoints(undo.at(-1)!); setUndo(undo.slice(0, -1)); setError(''); setMenu(null) }}>撤销端点</button>
          <button type="button" className="btn" disabled={!redo.length} onClick={() => { setUndo([...undo, points]); setPoints(redo.at(-1)!); setRedo(redo.slice(0, -1)); setError(''); setMenu(null) }}>重做端点</button>
          <button type="button" className="btn" disabled={points.length < 3} onClick={close}>闭合轮廓</button>
        </div>
      </>}
      {error && <span role="alert">{error}</span>}
      <button type="button" className="btn" onClick={onCancel}>取消新增</button>
    </div>
  </div>
}
