// 确认页的草稿逻辑（纯函数）：改动先存在前端，点"确认，开始审查"时按接口第 12.3 节把完整确认集合一次提交。
// 草稿只记"用户确认过的房间 / 门"；没有草稿项的对象按接口给的识别结果显示。房间状态、识别依据、类别清单一律取自 /layout，这里不推算。
import type { CvDoor, CvRoom, CvState } from '../canvas/PlanCanvas'
import type { ConfirmBody, DrawingLayout, LayoutDoor, LayoutRoom, PolygonAdd, PolygonOps, Ring, RuleScope } from '../../../types'

export interface RoomEntry { category: string; name?: string }
export interface DoorEntry { sides: [string, string]; opens_to?: string }
/** 边界修改（任务 ⑤b，相对原识别）：一个房间一次只做一种；key = a:房间 / s:房间 / m:第一个房间 */
export type GeomOp =
  | { t: 'add'; oid: string; order: number; value: PolygonAdd }
  | { t: 'delete'; oid: string; carriedFrom?: number }
  | { t: 'adjust'; oid: string; outline: Ring }
  | { t: 'split'; oid: string; parts: { outline: Ring; category: string }[] }
  | { t: 'merge'; oids: string[]; category: string; outlines?: Ring[] }
export interface Draft { rooms: Record<string, RoomEntry>; doors: Record<string, DoorEntry>; geom: Record<string, GeomOp> }
export type Change =
  | { kind: 'room'; id: string; before: RoomEntry | null; after: RoomEntry | null }
  | { kind: 'door'; id: string; before: DoorEntry | null; after: DoorEntry | null }
  | { kind: 'geom'; id: string; before: GeomOp | null; after: GeomOp | null }
/** 撤销 / 重做的一步（按视图分开记录）：一步可以带几处改动（如切分同时去掉这个房间上的确认） */
export interface Action { viewId: string; changes: Change[] }

export const geomKey = (op: GeomOp) => (op.t === 'add' ? `new:${op.oid}` : op.t === 'delete' ? `del:${op.oid}` : op.t === 'adjust' ? `a:${op.oid}` : op.t === 'split' ? `s:${op.oid}` : `m:${op.oids[0]}`)
export const opOids = (op: GeomOp) => (op.t === 'merge' ? op.oids : [op.oid])

export const OUTDOOR = ['室外', '阳台/平台', '柜体']
export const EVAC_CATS = new Set(['楼梯间', '电梯井', '电梯前室', '公共走道'])
export const CONFIRMED = '你已确认'
export const UNEDITABLE_FALLBACK = '疏散相关的房间与门稍后开放修改'

/** 提交当前草稿是否会触发重建疏散模型（与后端 needs_rebuild 一致） */
export function willRebuild(layout: DrawingLayout, draft: Draft): boolean {
  const roomMap = new Map(layout.rooms.map(r => [r.object_id, r]))
  const doorMap = new Map(layout.doors.map(d => [d.object_id, d]))
  const isEvacRoom = (oid: string | null | undefined) => {
    if (!oid) return false
    const r = roomMap.get(oid)
    if (!r) return false
    if (r.evacuation) return true
    return EVAC_CATS.has(r.recognized_category ?? r.category ?? '')
  }
  if (Object.keys(draft.geom).length) return true            // 边界修改一律重建（与后端 needs_rebuild 一致）
  for (const [oid, e] of Object.entries(draft.rooms)) {
    if (isEvacRoom(oid) || EVAC_CATS.has(e.category)) return true
  }
  for (const [did, e] of Object.entries(draft.doors)) {
    const d = doorMap.get(did)
    if (d?.depends_rules.includes('R15')) return true
    if (e.sides.some(s => isEvacRoom(s))) return true
  }
  return false
}

/** 打开确认页时的草稿：接口里已是"你已确认"的房间（含沿用）、已确认或沿用的门 */
export function draftFromLayout(layout: DrawingLayout): Draft {
  const geom = geomFromLayout(layout.boundary_edits)
  for (const r of layout.deleted_rooms ?? []) {
    if (r.reason !== 'deleted') continue
    const op: GeomOp = { t: 'delete', oid: r.object_id }
    const key = geomKey(op)
    geom[key] ??= op
  }
  const rooms: Record<string, RoomEntry> = {}
  for (const r of layout.rooms) {
    // 阶段 4：按核对口径预填的房间（带 check_rule）不是用户逐个确认的，不进草稿——取消时在提交体的 exclude_rules 里说明
    if (r.state === CONFIRMED && r.category && !isGenerated(r) && !r.check_rule) rooms[r.object_id] = r.name ? { category: r.category, name: r.name } : { category: r.category }
  }
  const doors: Record<string, DoorEntry> = {}
  for (const d of layout.doors) {
    if ((d.confirmed || d.carried) && !d.check_rule && d.sides.length === 2 && d.sides[0].room && d.sides[1].room) {
      doors[d.object_id] = { sides: [d.sides[0].room, d.sides[1].room], ...(d.opens_to ? { opens_to: d.opens_to } : {}) }
    }
  }
  return { rooms, doors, geom }
}

/** /layout.boundary_edits（提交体同结构）→ 草稿里的边界修改 */
export function geomFromLayout(pg: PolygonOps | undefined): Record<string, GeomOp> {
  const out: Record<string, GeomOp> = {}
  for (const it of pg?.adjust ?? []) out[`a:${it.object_id}`] = { t: 'adjust', oid: it.object_id, outline: it.outline }
  for (const it of pg?.split ?? []) out[`s:${it.object_id}`] = { t: 'split', oid: it.object_id, parts: it.split.map((o, i) => ({ outline: o, category: it.categories[i] })) }
  for (const it of pg?.merge ?? []) out[`m:${it.object_ids[0]}`] = { t: 'merge', oids: it.object_ids, category: it.category, ...(it.outlines ? { outlines: it.outlines } : {}) }
  const counts = new Map<string, number>()
  for (const value of pg?.add ?? []) {
    const order = (counts.get(value.view_id) ?? 0) + 1
    counts.set(value.view_id, order)
    const op: GeomOp = { t: 'add', oid: `${value.view_id}-a${order}`, order, value }
    out[geomKey(op)] = op
  }
  for (const it of pg?.delete ?? []) {
    const op: GeomOp = { t: 'delete', oid: it.object_id, carriedFrom: it.carried_from }
    out[geomKey(op)] = op
  }
  return out
}

export function additions(geom: Draft['geom']) {
  return Object.values(geom).filter(op => op.t === 'add').sort((a, b) => a.order - b.order)
}

/** 草稿里的边界修改 → 提交体 polygons；没有修改返回 undefined（提交体与原来逐字节相同） */
export function submittedAddIds(geom: Draft['geom']): Map<string, string> {
  const counts = new Map<string, number>()
  return new Map(additions(geom).map(({ oid, value: { view_id } }) => {
    const n = (counts.get(view_id) ?? 0) + 1
    counts.set(view_id, n)
    return [oid, `${view_id}-a${n}`]
  }))
}

export function polygonsOf(geom: Record<string, GeomOp>): PolygonOps | undefined {
  const ops = Object.values(geom)
  if (!ops.length) return undefined
  const out: PolygonOps = {}
  for (const op of ops) {
    if (op.t === 'adjust') (out.adjust ??= []).push({ object_id: op.oid, outline: op.outline })
    else if (op.t === 'split') (out.split ??= []).push({ object_id: op.oid, split: op.parts.map(p => p.outline), categories: op.parts.map(p => p.category) })
    else if (op.t === 'delete') (out.delete ??= []).push({ object_id: op.oid })
    else if (op.t === 'merge') (out.merge ??= []).push({ object_ids: op.oids, category: op.category, ...(op.outlines ? { outlines: op.outlines } : {}) })
  }
  for (const { value: { view_id, outline, category, name } } of additions(geom)) {
    (out.add ??= []).push({ view_id, outline, category, ...(name ? { name } : {}) })
  }
  return out
}

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null)
export const draftEquals = (a: Draft, b: Draft) => same(sortKeys(a.rooms), sortKeys(b.rooms)) && same(sortKeys(a.doors), sortKeys(b.doors)) && same(sortKeys(a.geom), sortKeys(b.geom))
function sortKeys<T>(o: Record<string, T>): [string, T][] { return Object.keys(o).sort().map(k => [k, o[k]]) }
export const entryEquals = (a: unknown, b: unknown) => same(a, b)

export function setEntry(d: Draft, kind: 'room' | 'door' | 'geom', id: string, e: RoomEntry | DoorEntry | GeomOp | null): Draft {
  const key = kind === 'room' ? 'rooms' : kind === 'door' ? 'doors' : 'geom'
  const next = { ...d[key] } as Record<string, RoomEntry | DoorEntry | GeomOp>
  if (e) next[id] = e
  else delete next[id]
  return { ...d, [key]: next } as Draft
}

/** 一步改动整体套用到草稿：dir = after（做 / 重做）或 before（撤销） */
export function applyAction(d: Draft, a: Action, dir: 'before' | 'after'): Draft {
  const list = dir === 'before' ? [...a.changes].reverse() : a.changes
  return list.reduce((acc, c) => setEntry(acc, c.kind, c.id, c[dir]), d)
}

/** 提交体：完整确认集合（含之前已确认、未取消的项与未取消的沿用项） */
export function toBody(d: Draft): ConfirmBody {
  const polygons = polygonsOf(d.geom)
  const deleted = new Set(polygons?.delete?.map(x => x.object_id))
  const ids = submittedAddIds(d.geom)
  const mapped = (id: string) => ids.get(id) ?? id
  return {
    rooms: Object.entries(d.rooms).filter(([id]) => !deleted.has(id)).map(([id, e]) => ({ object_id: mapped(id), confirm: true, category: e.category, ...(e.name ? { name: e.name } : {}) })),
    doors: Object.entries(d.doors).filter(([, e]) => ![...e.sides, e.opens_to ?? ''].some(id => deleted.has(id))).map(([object_id, e]) => ({ object_id, sides: e.sides.map(mapped) as [string, string], ...(e.opens_to ? { opens_to: mapped(e.opens_to) } : {}) })),
    ...(polygons ? { polygons } : {}),
  }
}

/* ---------- 阶段 4：核对口径（第 48 条 B） ---------- */
/** 房间 / 门按核对口径显示："saved" = 项目里已有的生效口径（/layout 的 check_rule，可取消）；否则是确认页上勾选"记为核对口径"后预览命中的位置（提交确认时才保存） */
export interface RuleMark { name?: string; category: string; text: string; why: string; saved: boolean; ruleId?: string; sides?: (string | null)[] }
/** 确认页上勾选了"记为核对口径"的房间 / 门（键是 object_id）；scope 空 = 后端按默认范围 */
export type RuleDrafts = Record<string, { scope: RuleScope | '' }>

/** 提交体加上核对口径：rules（勾选的口径）与 exclude_rules（取消的预填）；两者都没有时返回原提交体（逐字节不变） */
export function withRules(body: ConfirmBody, rules: ConfirmBody['rules'], excludes: ConfirmBody['exclude_rules']): ConfirmBody {
  return { ...body, ...(rules?.length ? { rules } : {}), ...(excludes?.length ? { exclude_rules: excludes } : {}) }
}

/** 房间是否能在确认页上"记为核对口径"：原识别为推测 / AI 推测 / 未识别、没改过边界、没有口径预填、所选类别不是疏散相关的四类 */
export function canGiveRule(r: LayoutRoom, e: RoomEntry | undefined): boolean {
  if (!e || !r.editable || isGenerated(r) || r.boundary_edit || r.check_rule || r.evacuation) return false
  if (EVAC_CATS.has(e.category)) return false
  const rec = r.state === CONFIRMED ? r.recognized_state : r.state
  return rec === '推测' || rec === 'AI 推测' || rec === '未识别'
}

/** 门卡片是否显示"记为核对口径"勾选：两侧中至少一侧原来不确定、可编辑、没被门口径预填、相邻房间未改过边界 */
export function canGiveDoorRule(d: LayoutDoor, _rooms: LayoutRoom[]): boolean {
  return !!d.editable && !d.check_rule && d.check_rule_eligible === true
}

/* ---------- 显示 ---------- */
export interface RoomShow { state: string; category: string | null; name: string | null; why: string; confirmed: boolean; carried: boolean; rule?: RuleMark }

/** 切分 / 合并得到的房间（类别在切分 / 合并时已选，不再单独确认或改类别；要改先还原边界） */
export const isGenerated = (r: LayoutRoom) => r.boundary_edit?.kind === 'add' || r.boundary_edit?.kind === 'split' || r.boundary_edit?.kind === 'merge'

/** 房间按草稿显示：已确认 → "你已确认"；没确认（含取消沿用 / 取消确认）→ 回到接口给的原识别 */
export function roomShow(r: LayoutRoom, e: RoomEntry | undefined, rule?: RuleMark): RoomShow {
  if (isGenerated(r)) return { state: CONFIRMED, category: r.category, name: r.name, why: '', confirmed: true, carried: false }
  if (e) {
    const name = e.name ?? r.name
    return { state: CONFIRMED, category: e.category, name, why: '', confirmed: true, carried: !!r.carried && e.category === r.category && name === r.name }
  }
  // 按核对口径显示（画布上与"你已确认"同色，标"按口径"）；用户逐个改过的（上面的 e）不再按口径
  if (rule) return { state: CONFIRMED, category: rule.category, name: rule.name || r.recognized_name || r.name, why: rule.why, confirmed: false, carried: false, rule }
  if (r.state === CONFIRMED) {
    return { state: r.recognized_state ?? '未识别', category: r.recognized_category ?? null, name: r.recognized_name ?? null, why: r.recognized_why ?? '', confirmed: false, carried: false }
  }
  return { state: r.state, category: r.category, name: r.name, why: r.why, confirmed: false, carried: false }
}

export interface DoorShow { sides: (string | null)[]; opens_to: string | undefined; uncertain: boolean; confirmed: boolean; carried: boolean; rule?: RuleMark }

export function doorShow(d: LayoutDoor, e: DoorEntry | undefined, rule?: RuleMark): DoorShow {
  if (e) return { sides: [...e.sides], opens_to: e.opens_to, uncertain: false, confirmed: true, carried: !!d.carried && same(e.sides, d.sides.map(s => s.room)) && e.opens_to === d.opens_to }
  if (rule) {
    return {
      sides: rule.sides ?? d.sides.map(s => s.room),
      opens_to: d.recognized_opens_to ?? d.opens_to,
      uncertain: false, confirmed: false, carried: false, rule,
    }
  }
  const rec = d.recognized_sides !== undefined
  return {
    sides: rec ? d.recognized_sides! : d.sides.map(s => s.room),
    opens_to: rec ? d.recognized_opens_to : d.opens_to,
    uncertain: rec ? !!d.recognized_uncertain : d.uncertain,
    confirmed: false, carried: false,
  }
}

const STATE_KEY: Record<string, CvState> = { 确定: 'sure', 推测: 'guess', 'AI 推测': 'ai', 未识别: 'unknown', [CONFIRMED]: 'confirmed' }
export const cvState = (s: string): CvState => STATE_KEY[s] ?? 'sure'
const TAG: Record<CvState, string> = { sure: '', guess: '（推测）', ai: '（AI 推测）', unknown: '未识别', confirmed: '✓ 你已确认' }

export const roomLabel = (s: RoomShow) => s.name || (s.state === '未识别' ? '' : s.category) || ''

export function cvRoom(r: LayoutRoom, e: RoomEntry | undefined, flash: boolean, rule?: RuleMark): CvRoom {
  const s = roomShow(r, e, rule)
  const st = cvState(s.state)
  const label = roomLabel(s)
  return {
    id: r.object_id, outline: r.outline, ...(r.outlines ? { outlines: r.outlines } : {}), state: st, name: label || '？', area: r.area_m2 == null ? '' : r.area_m2.toFixed(2), tag: s.rule ? '✓ 按口径' : TAG[st],
    aria: `${r.unit ? r.unit + ' ' : ''}${label || '无名称房间'} ${s.rule ? '按你的核对口径' : s.state}`, flash,
  }
}

export function cvDoor(d: LayoutDoor, e: DoorEntry | undefined, flash: boolean, rule?: RuleMark): CvDoor {
  const s = doorShow(d, e, rule)
  const kind = s.confirmed || s.rule ? 'confirmed' : s.uncertain ? 'uncertain' : 'plain'
  return { id: d.object_id, x: d.x, y: d.y, kind, aria: kind === 'uncertain' ? '门的两侧不确定' : s.rule ? '门的两侧（按核对口径）' : kind === 'confirmed' ? '门的两侧（已确认）' : '门', flash }
}

/** 待确认项：推测 / AI 推测 / 未识别、且还能修改的房间；两侧不确定、且还能修改的门 */
export function isPendingRoom(r: LayoutRoom, e: RoomEntry | undefined, rule?: RuleMark): boolean {
  if (!r.editable) return false
  const s = roomShow(r, e, rule)
  return !s.confirmed && (s.state === '推测' || s.state === 'AI 推测' || s.state === '未识别')
}
export function isPendingDoor(d: LayoutDoor, e: DoorEntry | undefined, rule?: RuleMark): boolean {
  return d.editable && doorShow(d, e, rule).uncertain
}

/** 房间在选项里的名称：名称或类别 +（面积），同户同名时靠面积区分 */
export function roomOption(r: LayoutRoom, e: RoomEntry | undefined): string {
  const s = roomShow(r, e)
  const nm = s.name || s.category || '无名称房间'
  return `${r.unit ? r.unit + ' · ' : ''}${nm}${r.area_m2 != null ? `（${r.area_m2.toFixed(2)} m²）` : ''}`
}

/* ---------- 阶段 5：冲突后"刷新查看对方的修改"，保留还没提交的修改 ---------- */
/** 刷新后把用户还没提交的修改套到新版本上：
 *  用户的修改 = 现在的草稿（oldDraft）与打开确认页时的起点（oldInitial）不同的条目；新起点 = 刷新后 /layout 的确认（含对方的修改）。
 *  这些条目里对象在新版本里还在的（房间、门；边界修改涉及的房间都在）保留用户的值（或用户取消确认的结果）；不在的丢弃并计数，由页面提示"有 n 处修改对应的对象已变化，请重新确认"。
 *  同一个对象对方也改过时，保留用户的修改（用户看到对方的改动后再决定提交什么，不静默覆盖用户的输入）。 */
export function rebaseDraft(oldDraft: Draft, oldInitial: Draft, newLayout: DrawingLayout): { draft: Draft; initial: Draft; kept: number; dropped: number } {
  const initial = draftFromLayout(newLayout)
  const roomIds = new Set([...newLayout.rooms, ...(newLayout.origin_rooms ?? [])].map(r => r.object_id))
  const doorIds = new Set(newLayout.doors.map(d => d.object_id))
  let kept = 0, dropped = 0
  const rooms = { ...initial.rooms }, doors = { ...initial.doors }, geom = { ...initial.geom }
  const keys = <T,>(a: Record<string, T>, b: Record<string, T>) => [...new Set([...Object.keys(a), ...Object.keys(b)])]
  for (const id of keys(oldDraft.rooms, oldInitial.rooms)) {
    if (same(oldDraft.rooms[id], oldInitial.rooms[id])) continue
    if (!roomIds.has(id)) { dropped++; continue }
    if (oldDraft.rooms[id]) rooms[id] = oldDraft.rooms[id]; else delete rooms[id]
    kept++
  }
  for (const id of keys(oldDraft.doors, oldInitial.doors)) {
    if (same(oldDraft.doors[id], oldInitial.doors[id])) continue
    if (!doorIds.has(id)) { dropped++; continue }
    if (oldDraft.doors[id]) doors[id] = oldDraft.doors[id]; else delete doors[id]
    kept++
  }
  for (const k of keys(oldDraft.geom, oldInitial.geom)) {
    if (same(oldDraft.geom[k], oldInitial.geom[k])) continue
    const op = oldDraft.geom[k] ?? oldInitial.geom[k]
    if (!opOids(op).every(id => roomIds.has(id))) { dropped++; continue }
    if (oldDraft.geom[k]) geom[k] = oldDraft.geom[k]; else delete geom[k]
    kept++
  }
  return { draft: { rooms, doors, geom }, initial, kept, dropped }
}
