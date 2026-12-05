import { useVisibleEffect } from '../Retained'
// 边界编辑层（阶段 3 任务 ⑤b，画板 Ⓒ）：放在画布里、高于房间多边形，只负责"拖顶点 / 拖边 / 画切线"这类需要指针交互的部分，
// 状态（草稿、待确认的切分与合并、面板）由确认页管理。拖动时实时吸附墙线与门点（阈值 250 mm，画出吸附提示线），
// 面积随拖动显示；吸附只用于显示，提交后的校正与校验以后端为准。
import { useEffect, useRef, useState } from 'react'
import type { LayoutRoom, Ring } from '../../../types'
import type { CanvasApi } from '../canvas/PlanCanvas'
import { areaM2, dist, edgeNormal, isCcw, nearestOnSeg, selfIntersects, snapEdgeShift, snapPoint, SNAP_MM, type Guide, type Pt, type SnapSource } from './geom'

const NEIGHBOR_MM = 60               // 与被拖顶点相距不到 60 mm 的相邻房间顶点，视为共用边的一部分，一起移动

export interface LiveEdit { oid: string; outline: Ring; neighbors: { oid: string; outline: Ring }[]; valid: boolean }
export interface SplitPending { roomId: string; line: [Pt, Pt]; parts: [Ring, Ring]; cats: [string, string] }

const pts = (r: Ring, api: CanvasApi) => r.map(q => api.toScreen(q[0], q[1]).join(',')).join(' ')
const centroid = (r: Ring): Pt => { let x = 0, y = 0; for (const q of r) { x += q[0]; y += q[1] }; return [x / r.length, y / r.length] }

export function BoundaryLayer({ api, tool, rooms, selId, mergeIds, walls, split, onAdjust, onLive, onInvalid, onSplitLine }: {
  api: CanvasApi
  tool: string
  /** 画布上显示的房间（已合成草稿） */
  rooms: LayoutRoom[]
  selId: string | null
  /** 合并工具里已点选的房间 */
  mergeIds: string[]
  /** 选中房间所在这张平面的墙线与门点（没取到时不吸附） */
  walls: SnapSource | null
  split: SplitPending | null
  onAdjust: (oid: string, outline: Ring, neighbors: { oid: string; outline: Ring }[]) => void
  onLive: (live: LiveEdit | null) => void
  onInvalid: (msg: string) => void
  onSplitLine: (a: Pt, b: Pt) => void
}) {
  const root = useRef<HTMLDivElement>(null)
  const [live, setLive] = useState<LiveEdit | null>(null)
  const [guide, setGuide] = useState<Guide | null>(null)
  const [line, setLine] = useState<[Pt, Pt] | null>(null)
  const [locked, setLocked] = useState<{ at: Pt; text: string } | null>(null)
  const lastPointer = useRef<{ clientX: number; clientY: number } | null>(null)
  const menuRoot = useRef<HTMLDivElement>(null)
  const [menu, setMenu] = useState<{ x: number; y: number; v: number; edge: number; pt: Pt } | null>(null)
  const drag = useRef<{ kind: 'v' | 'e'; i: number; base: Ring; nb: { oid: string; base: Ring; idx: number[]; which: number[] }[]; start: Pt } | null>(null)

  const room = tool === 'edit' && selId ? rooms.find(r => r.object_id === selId) : undefined
  const editable = !!room && !room.outlines && room.boundary_edit?.kind !== 'split' && room.boundary_edit?.kind !== 'merge'
  const world = (e: { clientX: number; clientY: number }): Pt => {
    const rc = root.current!.getBoundingClientRect()
    return api.toWorld(e.clientX - rc.left, e.clientY - rc.top)
  }

  const startDrag = (e: React.PointerEvent<HTMLElement>, kind: 'v' | 'e', i: number) => {
    if (!room || e.button !== 0) return
    onInvalid(''); setMenu(null); lastPointer.current = e
    e.stopPropagation()
    e.currentTarget.setPointerCapture(e.pointerId)
    const base = room.outline
    const a = base[i], b = base[(i + 1) % base.length]
    const targets: Pt[] = kind === 'v' ? [a] : [a, b]
    // 共用边：相邻房间里与被拖顶点（或被拖边两端）重合的顶点一起动
    const nb = room.boundary_edit?.kind === 'add' ? [] : rooms.filter(o => o.object_id !== room.object_id && o.view_id === room.view_id && !o.outlines && o.boundary_edit?.kind !== 'add' && o.boundary_edit?.kind !== 'split' && o.boundary_edit?.kind !== 'merge')
      .map(o => {
        const idx: number[] = [], which: number[] = []
        o.outline.forEach((q, j) => { const w = targets.findIndex(t => dist(q as Pt, t) <= NEIGHBOR_MM); if (w >= 0) { idx.push(j); which.push(w) } })
        return { oid: o.object_id, base: o.outline, idx, which }
      }).filter(x => x.idx.length)
    drag.current = { kind, i, base, nb, start: world(e) }
  }

  const move = (e: { clientX: number; clientY: number; shiftKey: boolean }) => {
    const d = drag.current
    if (!d || !room) return
    const w = world(e)
    lastPointer.current = { clientX: e.clientX, clientY: e.clientY }
    const base = d.base
    let out: Ring
    let delta: Pt[] = []                                           // 每个被拖顶点的位移（邻房间的对应顶点同样位移）
    let g: Guide | null = null
    if (d.kind === 'v') {
      const p = lineEnd(w, base[d.i], e.shiftKey)
      let s = snapPoint(p, walls)
      if (e.shiftKey && ((p[1] === base[d.i][1] && s.pt[1] !== p[1]) || (p[0] === base[d.i][0] && s.pt[0] !== p[0]))) s = { pt: p, guide: null }
      setLocked(e.shiftKey ? { at: s.pt, text: p[1] === base[d.i][1] ? '已锁定水平' : '已锁定垂直' } : null)
      g = s.guide
      const np: Pt = [Math.round(s.pt[0]), Math.round(s.pt[1])]
      out = base.map((q, j) => (j === d.i ? np : q)) as Ring
      delta = [[np[0] - base[d.i][0], np[1] - base[d.i][1]]]
    } else {
      const a = base[d.i], b = base[(d.i + 1) % base.length]
      const [nx, ny] = edgeNormal(a as Pt, b as Pt, isCcw(base))
      const shift = (w[0] - d.start[0]) * nx + (w[1] - d.start[1]) * ny
      const sn = snapEdgeShift(a as Pt, b as Pt, shift, walls, isCcw(base))
      g = sn.guide
      const v: Pt = [Math.round(nx * sn.shift), Math.round(ny * sn.shift)]
      const j2 = (d.i + 1) % base.length
      out = base.map((q, j) => (j === d.i || j === j2 ? [q[0] + v[0], q[1] + v[1]] : q)) as Ring
      delta = [v, v]
    }
    const neighbors = d.nb.map(n => ({ oid: n.oid, outline: n.base.map((q, j) => { const k = n.idx.indexOf(j); return k >= 0 ? [q[0] + delta[n.which[k]][0], q[1] + delta[n.which[k]][1]] : q }) as Ring }))
    const valid = !selfIntersects(out) && !neighbors.some(n => selfIntersects(n.outline))
    const next = { oid: room.object_id, outline: out, neighbors, valid }
    setLive(next)
    setGuide(g)
    onLive(next)
  }

  const end = (e: React.PointerEvent<HTMLElement>) => {
    const d = drag.current
    drag.current = null
    try { e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* 已释放 */ }
    const cur = live
    setLive(null); setGuide(null); setLocked(null); onLive(null)
    if (!d || !cur) return
    if (!cur.valid) { onInvalid('边界不能画到自己身上（自相交），这次拖动没有生效'); return }
    if (JSON.stringify(cur.outline) !== JSON.stringify(d.base) || cur.neighbors.length) onAdjust(cur.oid, cur.outline, cur.neighbors)
  }

  // 切分：在画布上按下 → 拖出一条线（按住 Shift 保持水平或垂直）→ 松开
  const splitDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return
    onInvalid(''); lastPointer.current = e
    e.currentTarget.setPointerCapture(e.pointerId)
    const w = world(e)
    setLine([w, w])
  }
  const lineEnd = (w: Pt, a: Pt, shift: boolean): Pt => {
    if (!shift) return w
    return Math.abs(w[0] - a[0]) >= Math.abs(w[1] - a[1]) ? [w[0], a[1]] : [a[0], w[1]]
  }
  const splitMove = (e: { clientX: number; clientY: number; shiftKey: boolean }) => {
    if (!line) return
    lastPointer.current = { clientX: e.clientX, clientY: e.clientY }
    const p = lineEnd(world(e), line[0], e.shiftKey)
    setLine([line[0], p])
    setLocked(e.shiftKey ? { at: p, text: p[1] === line[0][1] ? '已锁定水平' : '已锁定垂直' } : null)
  }
  const splitUp = (e: React.PointerEvent<HTMLDivElement>) => {
    try { e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* 已释放 */ }
    const l = line
    setLine(null); setLocked(null)
    if (l && dist(l[0], l[1]) >= 300) onSplitLine(l[0], l[1])
  }

  const deleteVertex = (i: number) => {
    setMenu(null); onInvalid('')
    if (!room || !editable) return
    const target = room.outline[i]
    const affected = room.boundary_edit?.kind === 'add' ? [room] : rooms.filter(r => r.object_id === room.object_id || (r.view_id === room.view_id && !r.outlines && r.boundary_edit?.kind !== 'add' && r.boundary_edit?.kind !== 'split' && r.boundary_edit?.kind !== 'merge' && r.outline.some(p => dist(p, target) <= NEIGHBOR_MM)))
    const edits = affected.map(r => ({ oid: r.object_id, outline: r.outline.filter((p, j) => r === room ? j !== i : dist(p, target) > NEIGHBOR_MM) }))
    if (edits.some(r => r.outline.length < 3)) { onInvalid('房间至少要有 3 个端点'); return }
    if (edits.some(r => selfIntersects(r.outline))) { onInvalid('删除这个端点后边界会自相交，没有删除'); return }
    onAdjust(room.object_id, edits.find(r => r.oid === room.object_id)!.outline, edits.filter(r => r.oid !== room.object_id))
  }
  const addVertex = () => {
    if (!menu || !room || menu.edge < 0) return
    const a = room.outline[menu.edge], b = room.outline[(menu.edge + 1) % room.outline.length]
    const insert = (r: Ring, i: number): Ring => [...r.slice(0, i + 1), menu.pt, ...r.slice(i + 1)]
    const neighbors = room.boundary_edit?.kind === 'add' ? [] : rooms.filter(r => r.object_id !== room.object_id && r.view_id === room.view_id && !r.outlines && r.boundary_edit?.kind !== 'add' && r.boundary_edit?.kind !== 'split' && r.boundary_edit?.kind !== 'merge').flatMap(r => {
      const i = r.outline.findIndex((p, j) => { const q = r.outline[(j + 1) % r.outline.length]; return (dist(p, a) <= NEIGHBOR_MM && dist(q, b) <= NEIGHBOR_MM) || (dist(p, b) <= NEIGHBOR_MM && dist(q, a) <= NEIGHBOR_MM) })
      return i < 0 ? [] : [{ oid: r.object_id, outline: insert(r.outline, i) }]
    })
    const outline = insert(room.outline, menu.edge)
    setMenu(null); onInvalid('')
    if (selfIntersects(outline) || neighbors.some(r => selfIntersects(r.outline))) { onInvalid('增加这个端点后边界会自相交，没有增加'); return }
    onAdjust(room.object_id, outline, neighbors)
  }
  // 监听画布容器而非透明覆盖层，空白右键也能命中且不妨碍原画布选择与拖动。
  useVisibleEffect(() => {
    const canvas = root.current?.parentElement
    if (!canvas || !editable || !room) return
    const context = (e: MouseEvent) => {
      e.preventDefault(); e.stopPropagation(); onInvalid('')
      const rc = root.current!.getBoundingClientRect(), x = e.clientX - rc.left, y = e.clientY - rc.top
      const screen = room.outline.map(p => api.toScreen(p[0], p[1]))
      const v = screen.findIndex(p => dist(p, [x, y]) <= 8)
      let edge = -1, best = 8, pt: Pt = [0, 0]
      if (v < 0) screen.forEach((p, i) => { const n = nearestOnSeg([x, y], p, screen[(i + 1) % screen.length]); if (n.d <= best) { best = n.d; edge = i; const a = room.outline[i], b = room.outline[(i + 1) % screen.length]; pt = [Math.round(a[0] + n.t * (b[0] - a[0])), Math.round(a[1] + n.t * (b[1] - a[1]))] } })
      setMenu({ x: Math.max(0, Math.min(x, api.size.w - 180)), y: Math.max(0, Math.min(y, api.size.h - 90)), v, edge, pt })
    }
    canvas.addEventListener('contextmenu', context)
    return () => canvas.removeEventListener('contextmenu', context)
  })
  useVisibleEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenu(null)
      if (e.key === 'Shift' && lastPointer.current) {
        const p = { ...lastPointer.current, shiftKey: e.type === 'keydown' }
        if (drag.current) move(p)
        else if (line) splitMove(p)
      }
    }
    const close = (e: Event) => { if (e.type === 'wheel' || !menuRoot.current?.contains(e.target as Node)) setMenu(null) }
    window.addEventListener('keydown', key); window.addEventListener('keyup', key)
    window.addEventListener('pointerdown', close, true); window.addEventListener('wheel', close, true)
    return () => { window.removeEventListener('keydown', key); window.removeEventListener('keyup', key); window.removeEventListener('pointerdown', close, true); window.removeEventListener('wheel', close, true) }
  })
  useEffect(() => { setMenu(null); setLocked(null); setLine(null); drag.current = null }, [tool, selId])

  const showEdit = tool === 'edit'
  const cur = live && room && live.oid === room.object_id ? live : null
  const shown = cur?.outline ?? room?.outline
  const edgesN = shown ? shown.length : 0
  const sp = (q: Pt) => api.toScreen(q[0], q[1])
  const gl = (g: Guide) => {
    if (g.kind === 'wall' && g.a && g.b) { const a = sp(g.a), b = sp(g.b); return <line className="bd-guide" x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} data-testid="bd-guide" data-kind="wall" /> }
    if (g.at) { const c = sp(g.at); return <circle className="bd-guide-pt" cx={c[0]} cy={c[1]} r={9} data-testid="bd-guide" data-kind={g.kind} /> }
    return null
  }

  return (
    <div ref={root} className="bd-layer" style={menu ? { zIndex: 12 } : undefined} data-testid="bd-layer" data-tool={tool}>
      {locked && <div className="bd-lock" data-testid="bd-lock" style={{ left: Math.min(api.size.w - 120, Math.max(0, api.toScreen(...locked.at)[0] + 12)), top: Math.max(0, api.toScreen(...locked.at)[1] - 28) }}>{locked.text}</div>}
      {menu && <div ref={menuRoot} className="bd-menu" role="menu" data-testid="bd-menu" data-nopan="1" style={{ left: menu.x, top: menu.y }}>
        <button type="button" role="menuitem" disabled={menu.edge < 0} title={menu.v >= 0 ? '请在边上右键增加端点' : menu.edge < 0 ? '请在边界的端点或边上右键' : ''} onClick={addVertex}>增加端点</button>
        <button type="button" role="menuitem" disabled={menu.v < 0 || (room?.outline.length ?? 0) <= 3} title={menu.v >= 0 ? (room!.outline.length <= 3 ? '房间至少要有 3 个端点' : '') : menu.edge >= 0 ? '请在端点上右键删除' : '请在边界的端点或边上右键'} onClick={() => deleteVertex(menu.v)}>删除端点</button>
      </div>}
      <svg className="bd-svg" width={api.size.w} height={api.size.h} aria-hidden="true">
        {showEdit && rooms.filter(r => r.recognized_outline && r.boundary_edit?.kind === 'adjust').map(r => (
          <polygon key={`o-${r.object_id}`} className="bd-orig" points={pts(r.recognized_outline!, api)} data-testid="bd-orig" />
        ))}
        {showEdit && cur && <polygon className={'bd-live' + (cur.valid ? '' : ' bad')} points={pts(cur.outline, api)} data-testid="bd-live" />}
        {showEdit && cur && cur.neighbors.map(n => <polygon key={n.oid} className="bd-live nb" points={pts(n.outline, api)} data-testid="bd-live-nb" />)}
        {showEdit && guide && gl(guide)}
        {tool === 'merge' && rooms.filter(r => mergeIds.includes(r.object_id)).flatMap(r => (r.outlines ?? [r.outline]).map((o, i) => (
          <polygon key={`${r.object_id}-${i}`} className="bd-merge-sel" points={pts(o, api)} data-testid="bd-merge-sel" data-id={r.object_id} />
        )))}
        {tool === 'split' && line && <line className="bd-cut drawing" x1={sp(line[0])[0]} y1={sp(line[0])[1]} x2={sp(line[1])[0]} y2={sp(line[1])[1]} data-testid="bd-cut-draw" />}
        {tool === 'split' && split && (
          <>
            {split.parts.map((p, i) => <polygon key={i} className={`bd-part p${i + 1}`} points={pts(p, api)} data-testid="bd-part" data-part={i + 1} />)}
            <line className="bd-cut" x1={sp(split.line[0])[0]} y1={sp(split.line[0])[1]} x2={sp(split.line[1])[0]} y2={sp(split.line[1])[1]} data-testid="bd-cut" />
          </>
        )}
      </svg>
      {tool === 'split' && split && split.parts.map((p, i) => {
        const c = sp(centroid(p))
        return <div key={i} className="bd-part-label" style={{ left: c[0], top: c[1] }} data-testid="bd-part-label">新房间 {i + 1}<span className="num">{areaM2(p).toFixed(2)} m²</span></div>
      })}
      {tool === 'split' && !split && <div className="bd-draw" data-drawlayer="1" data-testid="bd-draw" onPointerDown={splitDown} onPointerMove={splitMove} onPointerUp={splitUp} onPointerCancel={splitUp} />}
      {showEdit && room && editable && shown && (
        <>
          {shown.map((q, i) => {
            const c = sp(q as Pt)
            return <span key={`v${i}`} className="bd-handle v" style={{ left: c[0], top: c[1] }} data-nopan="1" data-testid="bd-vertex" data-i={i}
              tabIndex={0} role="button" aria-label={`端点 ${i + 1}`} title="拖动调整；按住 Shift 锁定水平或垂直；Delete / Backspace 删除端点" onKeyDown={e => { if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); e.stopPropagation(); deleteVertex(i) } }}
              onPointerDown={e => startDrag(e, 'v', i)} onPointerMove={move} onPointerUp={end} onPointerCancel={end} />
          })}
          {Array.from({ length: edgesN }, (_, i) => {
            const a = shown[i], b = shown[(i + 1) % edgesN]
            if (dist(a as Pt, b as Pt) < 3 * SNAP_MM) return null
            const c = sp([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2])
            return <span key={`e${i}`} className="bd-handle e" style={{ left: c[0], top: c[1] }} data-nopan="1" data-testid="bd-edge" data-i={i}
              onPointerDown={e => startDrag(e, 'e', i)} onPointerMove={move} onPointerUp={end} onPointerCancel={end} />
          })}
        </>
      )}
    </div>
  )
}
