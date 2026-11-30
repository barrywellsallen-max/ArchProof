// 边界编辑的几何小工具（纯函数，无 React；阶段 3 任务 ⑤b）。世界坐标 mm，Y 向上。
// 前端只做"实时吸附墙线与门点、面积与短边随拖动显示、画切线"；提交后的校正与校验、面积以后端算出的为准（drawing/plan/boundary.py）。
import type { Ring } from '../../../types'

export type Pt = [number, number]
export type Seg = [number, number, number, number]

/** 吸附阈值（世界坐标 mm，与后端 SNAP_MM 一致） */
export const SNAP_MM = 250
/** 合并时两个房间相距多远以内算相邻（隔一道墙，与后端 ADJACENT_MAX_MM 一致） */
export const ADJACENT_MM = 800

export const dist = (a: Pt, b: Pt) => Math.hypot(a[0] - b[0], a[1] - b[1])

/** 多边形面积（m²，取绝对值） */
export function areaM2(r: Ring): number {
  let s = 0
  for (let i = 0; i < r.length; i++) { const [x1, y1] = r[i]; const [x2, y2] = r[(i + 1) % r.length]; s += x1 * y2 - x2 * y1 }
  return Math.abs(s) / 2 / 1e6
}

export function pointInRing(p: Pt, r: Ring): boolean {
  let inside = false
  for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    const [xi, yi] = r[i]; const [xj, yj] = r[j]
    if ((yi > p[1]) !== (yj > p[1]) && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside
  }
  return inside
}

/** 点到线段的最近点与距离 */
export function nearestOnSeg(p: Pt, a: Pt, b: Pt): { pt: Pt; d: number; t: number } {
  const dx = b[0] - a[0], dy = b[1] - a[1]
  const l2 = dx * dx + dy * dy
  const t = l2 === 0 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
  const pt: Pt = [a[0] + dx * t, a[1] + dy * t]
  return { pt, d: dist(p, pt), t }
}

function segDist(a1: Pt, a2: Pt, b1: Pt, b2: Pt): number {
  const cross = (o: Pt, a: Pt, b: Pt) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
  const d1 = cross(b1, b2, a1), d2 = cross(b1, b2, a2), d3 = cross(a1, a2, b1), d4 = cross(a1, a2, b2)
  if (((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0))) return 0
  return Math.min(nearestOnSeg(a1, b1, b2).d, nearestOnSeg(a2, b1, b2).d, nearestOnSeg(b1, a1, a2).d, nearestOnSeg(b2, a1, a2).d)
}

/** 两个多边形边界之间的最近距离（一个在另一个里面时为 0） */
export function ringDistance(a: Ring, b: Ring): number {
  if (a.length && pointInRing(a[0] as Pt, b)) return 0
  if (b.length && pointInRing(b[0] as Pt, a)) return 0
  let m = Infinity
  for (let i = 0; i < a.length; i++) {
    for (let j = 0; j < b.length; j++) {
      m = Math.min(m, segDist(a[i], a[(i + 1) % a.length], b[j], b[(j + 1) % b.length]))
      if (m === 0) return 0
    }
  }
  return m
}

/** 这几块（每个房间的所有块）按相距 ≤ 阈值能不能连成一片 */
export function connected(groups: Ring[][], thr = ADJACENT_MM): boolean {
  if (groups.length < 2) return false
  const seen = new Set([0])
  const todo = [0]
  const near = (x: Ring[], y: Ring[]) => x.some(a => y.some(b => ringDistance(a, b) <= thr))
  while (todo.length) {
    const i = todo.pop()!
    for (let j = 0; j < groups.length; j++) if (!seen.has(j) && near(groups[i], groups[j])) { seen.add(j); todo.push(j) }
  }
  return seen.size === groups.length
}

/** 自相交（相邻边除外的两条边相交） */
export function selfIntersects(r: Ring): boolean {
  const n = r.length
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      if (j === i + 1 || (i === 0 && j === n - 1)) continue
      if (segDist(r[i], r[(i + 1) % n], r[j], r[(j + 1) % n]) === 0) return true
    }
  }
  return false
}

/** 最小外接矩形的短边（m）：凸包每条边的方向各试一次，取面积最小的矩形 */
export function shortSideM(r: Ring): number {
  const pts = [...r].sort((a, b) => a[0] - b[0] || a[1] - b[1])
  if (pts.length < 3) return 0
  const cr = (o: Pt, a: Pt, b: Pt) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
  const lo: Pt[] = [], up: Pt[] = []
  for (const p of pts) { while (lo.length >= 2 && cr(lo[lo.length - 2], lo[lo.length - 1], p) <= 0) lo.pop(); lo.push(p) }
  for (const p of [...pts].reverse()) { while (up.length >= 2 && cr(up[up.length - 2], up[up.length - 1], p) <= 0) up.pop(); up.push(p) }
  const hull = [...lo.slice(0, -1), ...up.slice(0, -1)]
  let best = { a: Infinity, s: 0 }
  for (let i = 0; i < hull.length; i++) {
    const a = hull[i], b = hull[(i + 1) % hull.length]
    const l = dist(a, b)
    if (l < 1) continue
    const ux = (b[0] - a[0]) / l, uy = (b[1] - a[1]) / l
    let u0 = Infinity, u1 = -Infinity, v0 = Infinity, v1 = -Infinity
    for (const p of hull) {
      const u = (p[0] - a[0]) * ux + (p[1] - a[1]) * uy, v = -(p[0] - a[0]) * uy + (p[1] - a[1]) * ux
      u0 = Math.min(u0, u); u1 = Math.max(u1, u); v0 = Math.min(v0, v); v1 = Math.max(v1, v)
    }
    const w = u1 - u0, h = v1 - v0
    if (w * h < best.a) best = { a: w * h, s: Math.min(w, h) }
  }
  return best.s / 1000
}

/** 用一条直线把房间切成两块：直线必须正好穿过边界两次；否则返回 null */
export function splitRing(ring: Ring, p: Pt, q: Pt): [Ring, Ring] | null {
  const n = ring.length
  const dx = q[0] - p[0], dy = q[1] - p[1]
  if (Math.hypot(dx, dy) < 1) return null
  const side = ring.map(v => { const s = dx * (v[1] - p[1]) - dy * (v[0] - p[0]); return Math.abs(s) < 1e-6 ? 1e-6 : s })
  const hits: { i: number; pt: Pt }[] = []
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n
    if ((side[i] > 0) === (side[j] > 0)) continue
    const t = side[i] / (side[i] - side[j])
    hits.push({ i, pt: [ring[i][0] + (ring[j][0] - ring[i][0]) * t, ring[i][1] + (ring[j][1] - ring[i][1]) * t] })
  }
  if (hits.length !== 2) return null
  const [h1, h2] = hits
  const rA: Ring = [h1.pt]
  for (let k = (h1.i + 1) % n; ; k = (k + 1) % n) { rA.push(ring[k]); if (k === h2.i) break }
  rA.push(h2.pt)
  const rB: Ring = [h2.pt]
  for (let k = (h2.i + 1) % n; ; k = (k + 1) % n) { rB.push(ring[k]); if (k === h1.i) break }
  rB.push(h1.pt)
  const r2 = (r: Ring): Ring => r.map(v => [Math.round(v[0]), Math.round(v[1])])
  return [r2(rA), r2(rB)]
}

/* ---------- 吸附 ---------- */
export interface SnapSource { walls: Seg[]; doors: Pt[] }
export interface Guide { kind: 'wall' | 'door' | 'corner'; a?: Pt; b?: Pt; at?: Pt }
export interface SnapResult { pt: Pt; guide: Guide | null }

const isH = (s: Seg) => Math.abs(s[3] - s[1]) <= Math.abs(s[2] - s[0])

/** 一个点吸附：门点 → 两面墙的交点（转角）→ 最近的墙线上的垂足；阈值内没有就原样返回 */
export function snapPoint(p: Pt, src: SnapSource | null, thr = SNAP_MM): SnapResult {
  if (!src) return { pt: p, guide: null }
  let door: { d: number; pt: Pt } | null = null
  for (const d of src.doors) { const dd = dist(p, d); if (dd <= thr && (!door || dd < door.d)) door = { d: dd, pt: d } }
  if (door) return { pt: door.pt, guide: { kind: 'door', at: door.pt } }
  let bestH: { d: number; pt: Pt; s: Seg } | null = null
  let bestV: { d: number; pt: Pt; s: Seg } | null = null
  for (const s of src.walls) {
    const n = nearestOnSeg(p, [s[0], s[1]], [s[2], s[3]])
    if (n.d > thr) continue
    if (isH(s)) { if (!bestH || n.d < bestH.d) bestH = { d: n.d, pt: n.pt, s } } else if (!bestV || n.d < bestV.d) bestV = { d: n.d, pt: n.pt, s }
  }
  if (bestH && bestV) {
    const c: Pt = [bestV.pt[0], bestH.pt[1]]
    if (dist(p, c) <= thr * 1.5) return { pt: c, guide: { kind: 'corner', at: c } }
  }
  const b = bestH && bestV ? (bestH.d <= bestV.d ? bestH : bestV) : (bestH ?? bestV)
  if (!b) return { pt: p, guide: null }
  return { pt: [Math.round(b.pt[0]), Math.round(b.pt[1])], guide: { kind: 'wall', a: [b.s[0], b.s[1]], b: [b.s[2], b.s[3]] } }
}

/** 多边形是否逆时针（Y 向上）：外法线方向由它决定 */
export const isCcw = (r: Ring) => {
  let s = 0
  for (let i = 0; i < r.length; i++) { const [x1, y1] = r[i]; const [x2, y2] = r[(i + 1) % r.length]; s += x1 * y2 - x2 * y1 }
  return s > 0
}
/** 一条边（a→b）的外法线单位向量 */
export function edgeNormal(a: Pt, b: Pt, ccw: boolean): Pt {
  const l = dist(a, b) || 1
  const g = ccw ? 1 : -1
  return [(g * (b[1] - a[1])) / l, (-g * (b[0] - a[0])) / l]
}

/** 沿外法线方向拖一条边：附近平行的墙线按"一面墙"分组（相距 ≤ 500 mm 的线算同一面墙），吸附到这面墙里最靠房间内部的那根线（墙内侧面，与后端校正一致）。
 * shift = 这条边相对原位置沿外法线移动了多少 mm；返回吸附后的 shift 与提示线 */
export function snapEdgeShift(a: Pt, b: Pt, shift: number, src: SnapSource | null, ccw: boolean, thr = SNAP_MM): { shift: number; guide: Guide | null } {
  const l = dist(a, b)
  if (!src || l < 1) return { shift, guide: null }
  const [nx, ny] = edgeNormal(a, b, ccw)
  const ux = (b[0] - a[0]) / l, uy = (b[1] - a[1]) / l
  const cand: { d: number; s: Seg }[] = []
  for (const s of src.walls) {
    const lv = Math.hypot(s[2] - s[0], s[3] - s[1])
    if (lv < 200 || Math.abs(ux * (s[3] - s[1]) - uy * (s[2] - s[0])) / lv > 0.035) continue          // 只吸与这条边平行的墙线
    const ta = (s[0] - a[0]) * ux + (s[1] - a[1]) * uy, tb = (s[2] - a[0]) * ux + (s[3] - a[1]) * uy
    if (Math.min(Math.max(ta, tb), l) - Math.max(Math.min(ta, tb), 0) < 0.4 * Math.min(l, lv)) continue
    const d = ((s[0] - a[0]) * nx + (s[1] - a[1]) * ny + (s[2] - a[0]) * nx + (s[3] - a[1]) * ny) / 2
    if (Math.abs(d - shift) <= thr + 500) cand.push({ d, s })
  }
  cand.sort((p, q) => p.d - q.d)
  const groups: { d: number; s: Seg }[][] = []
  for (const c of cand) {
    const g = groups[groups.length - 1]
    if (g && c.d - g[g.length - 1].d <= 500) g.push(c)
    else groups.push([c])
  }
  let best: { dist: number; lo: { d: number; s: Seg } } | null = null
  for (const g of groups) {
    const lo = g[0], hi = g[g.length - 1]
    const dd = shift >= lo.d && shift <= hi.d ? 0 : Math.min(Math.abs(shift - lo.d), Math.abs(shift - hi.d))
    if (dd <= thr && (!best || dd < best.dist)) best = { dist: dd, lo }
  }
  return best ? { shift: best.lo.d, guide: { kind: 'wall', a: [best.lo.s[0], best.lo.s[1]], b: [best.lo.s[2], best.lo.s[3]] } } : { shift, guide: null }
}
