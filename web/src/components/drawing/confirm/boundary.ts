// 边界编辑的草稿逻辑（纯函数，阶段 3 任务 ⑤b）：把"接口给的房间 + 草稿里的边界修改"合成画布上显示的房间，
// 并给出调整 / 切分 / 合并三类修改的改动步骤（供撤销 / 重做）。面积、短边这里只用于显示，提交后以后端算出的为准。
import { intersection } from 'polygon-clipping'
import type { DrawingLayout, LayoutRoom, Ring } from '../../../types'
import { areaM2, connected, ringDistance } from './geom'
import { additions, CONFIRMED, geomKey, isGenerated, opOids, type Change, type Draft, type GeomOp } from './draft'

const round2 = (v: number) => Math.round(v * 100) / 100
const shortName = (cat: string) => cat.split('/')[0]
export const partId = (oid: string, k: number) => `${oid}-s${k}`

/** 原房间（相对原识别）：调整过的用原识别的边界与面积，被切分 / 合并掉的取 origin_rooms */
export function originalOf(layout: DrawingLayout, oid: string): LayoutRoom | undefined {
  const o = (layout.origin_rooms ?? []).find(r => r.object_id === oid)
  if (o) return o
  const r = layout.rooms.find(x => x.object_id === oid)
  if ((r?.boundary_edit?.kind === 'adjust' || r?.boundary_edit?.kind === 'clipped') && r.recognized_outline) {
    return { ...r, outline: r.recognized_outline, area_m2: r.boundary_edit.orig_area_m2, boundary_edit: undefined }
  }
  return r
}

const unitOf = (rs: LayoutRoom[]) => rs[0]?.unit ?? null

/** 房间原识别的轮廓（"还原边界"、改动是否等于没改用） */
export const originalOutline = (layout: DrawingLayout, oid: string): Ring => originalOf(layout, oid)?.outline ?? []

/** 画布上显示的房间：草稿里与已提交的一致的修改用接口给的（后端校正后的）房间，改过的用草稿的边界重新生成；被消耗的原房间不再显示 */
export function effectiveRooms(layout: DrawingLayout, draft: Draft, initial: Draft): LayoutRoom[] {
  const out: LayoutRoom[] = []
  const consumed = new Set<string>()
  // 任一扣除来源变化后，先恢复原轮廓供草稿显示重叠，实际扣除结果由后端重算。
  const sourceChanged = (id: string) => {
    const key = `new:${id}`
    return JSON.stringify(draft.geom[key]) !== JSON.stringify(initial.geom[key])
  }
  const layoutBy = new Map(layout.rooms.map(r => [r.object_id, r]))
  for (const [key, op] of Object.entries(draft.geom)) {
    const same = JSON.stringify(op) === JSON.stringify(initial.geom[key])
    for (const o of opOids(op)) consumed.add(o)
    if (op.t === 'delete') continue
    if (op.t === 'add') {
      const { outline, view_id, category, name, carried_from } = op.value
      const cur = layoutBy.get(op.oid)
      if (same && cur) { out.push(cur); continue }
      const a = round2(areaM2(outline))
      out.push({ object_id: op.oid, view_id, outline, area_m2: a, name: name ?? null, category, state: CONFIRMED,
        why: '', editable: true, boundary_edit: { kind: 'add', area_m2: a, orig_area_m2: a, carried_from } })
    } else if (op.t === 'adjust') {
      const cur = layoutBy.get(op.oid)
      const orig = originalOf(layout, op.oid)
      if (same && cur) { out.push(cur); continue }
      const base = cur ?? orig
      if (!base || !orig) continue
      const a = round2(areaM2(op.outline))
      out.push({ ...base, outline: op.outline, area_m2: a, boundary_edit: { kind: 'adjust', orig_area_m2: orig.area_m2 ?? a, area_m2: a }, recognized_outline: orig.outline })
    } else if (op.t === 'split') {
      if (same) { out.push(...layout.rooms.filter(r => r.boundary_edit?.kind === 'split' && r.boundary_edit.from === op.oid)); continue }
      const orig = originalOf(layout, op.oid)
      if (!orig) continue
      op.parts.forEach((p, i) => {
        const a = round2(areaM2(p.outline))
        out.push({ object_id: partId(op.oid, i + 1), view_id: orig.view_id, outline: p.outline, area_m2: a, name: shortName(p.category), category: p.category, state: CONFIRMED, why: '',
          editable: true, unit: orig.unit, boundary_edit: { kind: 'split', orig_area_m2: orig.area_m2 ?? a, area_m2: a, from: op.oid, part: i + 1 } })
      })
    } else {
      const cur = layoutBy.get(op.oids[0])
      if (same && cur) { out.push(cur); continue }
      const origs = op.oids.map(o => originalOf(layout, o)).filter((r): r is LayoutRoom => !!r)
      if (origs.length < 2) continue
      const pieces: Ring[] = op.outlines ?? origs.map(r => r.outline)
      const a = round2(pieces.reduce((s, p) => s + areaM2(p), 0))
      const orig = round2(origs.reduce((s, r) => s + (r.area_m2 ?? 0), 0))
      out.push({ object_id: op.oids[0], view_id: origs[0].view_id, outline: pieces[0], outlines: pieces, area_m2: a, name: shortName(op.category), category: op.category, state: CONFIRMED, why: '',
        editable: true, unit: unitOf(origs), boundary_edit: { kind: 'merge', orig_area_m2: orig, area_m2: a, from: op.oids, across_wall: pieces.some((p, i) => pieces.some((q, j) => j > i && ringDistance(p, q) > 30)) } })
    }
  }
  // 没被草稿里的修改消耗的原房间：接口给的房间（调整过的、切分 / 合并得到的已在上面处理）+ 已还原回来的原房间
  const seen = new Set(out.map(r => r.object_id))
  for (const r of layout.rooms) {
    if (consumed.has(r.object_id) || seen.has(r.object_id)) continue
    if (isGenerated(r) || r.boundary_edit?.kind === 'adjust') {
      // 接口里的这个房间是已提交的修改产物，草稿里把那项修改去掉了（还原）：换回原房间
      if (r.boundary_edit?.kind === 'adjust') { const o = originalOf(layout, r.object_id); if (o) out.push(o) }
      continue
    }
    const by = r.boundary_edit?.kind === 'clipped' ? r.boundary_edit.by : undefined
    if (by?.some(sourceChanged)) {
      out.push(originalOf(layout, r.object_id) ?? r)
    } else out.push(r)
  }
  for (const o of layout.origin_rooms ?? []) {
    if (consumed.has(o.object_id) || out.some(r => r.object_id === o.object_id)) continue
    const removed = layout.deleted_rooms?.find(r => r.object_id === o.object_id && r.reason === 'covered')
    if (removed) {
      const sources = removed.by?.length ? removed.by : additions(initial.geom)
        .filter(op => op.value.view_id === o.view_id)
        .map(op => op.oid)
      if (sources.length && !sources.some(sourceChanged)) continue
    }
    out.push(o)
  }
  return out
}

/* ---------- 改动步骤 ---------- */
/** 去掉这些房间上已有的确认与边界修改（做切分 / 合并 / 还原时先清掉） */
function clearFor(draft: Draft, oids: string[], keep?: string): Change[] {
  const out: Change[] = []
  for (const [k, op] of Object.entries(draft.geom)) {
    if (k !== keep && opOids(op).some(o => oids.includes(o))) out.push({ kind: 'geom', id: k, before: op, after: null })
  }
  for (const o of oids) if (draft.rooms[o]) out.push({ kind: 'room', id: o, before: draft.rooms[o], after: null })
  return out
}

/** 调整边界：保存这个房间的新轮廓；与原识别边界一样时等于还原（去掉修改） */
export function adjustChanges(draft: Draft, oid: string, outline: Ring, original: Ring): Change[] {
  const key = `a:${oid}`
  const before = draft.geom[key] ?? null
  const same = JSON.stringify(outline) === JSON.stringify(original)
  const after: GeomOp | null = same ? null : { t: 'adjust', oid, outline }
  return JSON.stringify(before) === JSON.stringify(after) ? [] : [{ kind: 'geom', id: key, before, after }]
}

/** 切分：原房间上的调整、确认一并去掉，改成一项切分（各块类别在切分时选好） */
export function splitChanges(draft: Draft, oid: string, parts: { outline: Ring; category: string }[]): Change[] {
  const op: GeomOp = { t: 'split', oid, parts }
  const rest = clearFor(draft, [oid]).filter(c => !(c.kind === 'geom' && c.id === geomKey(op)))
  return [...rest, { kind: 'geom', id: geomKey(op), before: draft.geom[geomKey(op)] ?? null, after: op }]
}

/** 合并：各房间上的调整并入 outlines（有调整的块用调整后的轮廓）、确认去掉，改成一项合并 */
export function mergeChanges(draft: Draft, oids: string[], category: string, outlines: Ring[], original: Ring[]): Change[] {
  const adjusted = outlines.some((o, i) => JSON.stringify(o) !== JSON.stringify(original[i]))
  const op: GeomOp = { t: 'merge', oids, category, ...(adjusted ? { outlines } : {}) }
  const rest = clearFor(draft, oids).filter(c => !(c.kind === 'geom' && c.id === geomKey(op)))
  return [...rest, { kind: 'geom', id: geomKey(op), before: draft.geom[geomKey(op)] ?? null, after: op }]
}

/** 还原边界（含"取消沿用"）：去掉这个房间相关的调整 / 切分 / 合并；
 *  同时去掉引用了随之消失的新房间（切分出的 原编号-s序号）的门确认（沿用来的门也在内），否则提交时会引用不存在的房间 */
export function restoreChanges(draft: Draft, oid: string, from?: string | string[]): Change[] {
  const ids = [oid, ...(Array.isArray(from) ? from : from ? [from] : [])]
  const geom = clearFor(draft, ids).filter(c => c.kind === 'geom')
  const gone = new Set<string>()
  for (const c of geom) {
    const op = c.before
    if (!op) continue
    if (op.t === 'add') gone.add(op.oid)
    if (op.t === 'split') op.parts.forEach((_, i) => gone.add(partId(op.oid, i + 1)))        // 合并后的房间沿用第一个房间的编号，还原后仍是存在的房间，门确认不动
  }
  const doors: Change[] = Object.entries(draft.doors)
    .filter(([, e]) => e.sides.some(s => gone.has(s)) || (e.opens_to != null && gone.has(e.opens_to)))
    .map(([id, e]) => ({ kind: 'door', id, before: e, after: null }))
  const rooms: Change[] = [...gone].filter(id => draft.rooms[id]).map(id => ({ kind: 'room', id, before: draft.rooms[id], after: null }))
  return [...geom, ...rooms, ...doors]
}

/** 能不能再对这个房间做调整 / 切分 / 合并：切分、合并得到的房间要先还原 */
export const geomBlockedWhy = (r: LayoutRoom) => r.boundary_edit?.kind === 'add' ? '请先撤销新增房间，再进行切分或合并' : (isGenerated(r) ? '这个房间是切分或合并得到的，先点卡片里的「还原边界」再重做' : '')

export function overlapsFor(outline: Ring, rooms: LayoutRoom[], view: string, except?: string) {
  return rooms.filter(r => r.view_id === view && r.object_id !== except && r.outline.length >= 3).flatMap(room => {
    const rings = (room.outlines ?? [room.outline]).flatMap(r => intersection([outline], [r]))
    const area = rings.reduce((sum, polygon) => sum + polygon.reduce((a, ring, i) => a + (i ? -1 : 1) * areaM2(ring), 0), 0)
    return area > 0 ? [{ room, rings, area }] : []
  })
}

export { connected }
