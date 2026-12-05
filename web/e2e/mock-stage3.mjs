// 阶段 3 任务 ②（整套图画布与确认页）的模拟后端：/canvas、/tiles、/layout、/confirm、/confirm/skip，以及任务里的 confirm、stage3_steps、pending_confirm。
// 字段与 docs/图纸自查接口说明.md 第 12 节、docs/图纸自查接口示例/80_*.json 一致。
// 场景由文件名选：含"待确认"= 识别完成后停在待确认（并给五步 stage3_steps）；再含"沿用"= 第 N 版预填了第 N−1 版的确认；其余任务的确认状态为 skipped，
// 现有 e2e 因此不受影响。/__mock/config { stage3: true } 让所有任务都带五步。
// 世界坐标 mm，Y 向上；分块与 drawing/figures.py 的 tile_grid / tile_box 同一套算法（x 自左向右、y 自上向下）。

import polygonClipping from 'polygon-clipping'

const CATEGORIES = ['卧室', '起居室/客厅', '餐厅', '厨房', '卫生间', '阳台', '楼梯间', '电梯井', '电梯前室', '公共走道', '套内过道', '储物间', '衣帽间', '设备/管井', '庭院/室外', '其他']
const NE = '疏散相关的房间与门稍后开放修改'
const sq = (x0, y0, x1, y1) => [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]

// 视图 0：标准层平面图（建出平面模型）；视图 1：屋顶层平面图（没有建出平面模型）
const VIEWS = [
  { view_id: 'view-0', title: '标准层平面图', floors: [2], box: [0, 0, 14000, 9000], sheet: '示例图号', plan_status: '可处理', plan_reason: '' },
  { view_id: 'view-1', title: '屋顶层平面图', floors: [31], box: [18000, 0, 30000, 9000], sheet: 'JZ-102', plan_status: '无法处理', plan_reason: '未找到封闭的房间轮廓' },
]
const ROOMS = [
  { object_id: 'room-bed', view_id: 'view-0', outline: sq(0, 0, 2000, 2000), area_m2: 4.0, name: '卧室', category: '卧室', state: '推测', why: '相邻房间推测：与卫生间相邻，有窗', editable: true, unit: 'U01' },
  { object_id: 'room-bath', view_id: 'view-0', outline: sq(2000, 0, 4000, 1500), area_m2: 3.0, name: '卫生间', category: '卫生间', state: '确定', why: '图上面内房间名文字直接确定', editable: true, unit: 'U01' },
  { object_id: 'room-kit', view_id: 'view-0', outline: sq(2000, 1500, 4500, 3500), area_m2: 5.0, name: '厨房', category: '厨房', state: '确定', why: '图上面内房间名文字直接确定', editable: true, unit: 'U01' },
  { object_id: 'room-liv', view_id: 'view-0', outline: sq(4500, 0, 9000, 4000), area_m2: 18.0, name: '客厅', category: '起居室/客厅', state: '确定', why: '图上面内房间名文字直接确定', editable: true, unit: 'U01' },
  { object_id: 'room-unk', view_id: 'view-0', outline: sq(0, 2000, 2000, 4100), area_m2: 4.2, name: null, category: null, state: '未识别', why: '没有名称，也没有可用于判断的洁具、门窗特征。', editable: true, unit: 'U01' },
  { object_id: 'room-study', view_id: 'view-0', outline: sq(4500, 4000, 9000, 7000), area_m2: 13.5, name: null, category: '卧室', state: 'AI 推测', why: 'AI 识别为卧室：有床图块', editable: true, unit: 'U02' },
  { object_id: 'room-corr', view_id: 'view-0', outline: sq(9000, 0, 10500, 8000), area_m2: 12.0, name: '公共走道', category: '公共走道', state: '确定', why: '图上面内房间名文字直接确定', editable: true, evacuation: true, unit: null },
  { object_id: 'room-stair', view_id: 'view-0', outline: sq(10500, 0, 13500, 5000), area_m2: 16.0, name: '楼梯间', category: '楼梯间', state: '确定', why: '图上面内房间名文字直接确定', editable: true, evacuation: true, unit: null },
]
const side = (room, category) => ({ room, category })
const DOORS = [
  { object_id: 'door-bed-bath', view_id: 'view-0', x: 2000, y: 1000, width_mm: 750, sides: [side('room-bed', '卧室'), side('room-bath', '卫生间')], uncertain: false, depends_rules: ['R4', 'R11'], editable: true, side_candidates: ['room-bed', 'room-bath'] },
  { object_id: 'door-bath-kit', view_id: 'view-0', x: 3000, y: 1500, width_mm: 750, sides: [side('room-bath', '卫生间'), side('room-kit', '厨房')], uncertain: false, depends_rules: ['R4', 'R11'], editable: true, side_candidates: ['room-bath', 'room-kit'] },
  { object_id: 'door-bed-unk', view_id: 'view-0', x: 1000, y: 2000, width_mm: 850, sides: [side('room-bed', '卧室'), side(null, null)], uncertain: true, check_rule_eligible: true, depends_rules: ['R4'], editable: true, side_candidates: ['room-bed', 'room-unk', 'room-bath', '室外', '阳台/平台'] },
  { object_id: 'door-entry', view_id: 'view-0', x: 9000, y: 2000, width_mm: 900, sides: [side('room-liv', '起居室/客厅'), side('room-corr', '公共走道')], uncertain: false, depends_rules: ['R4', 'R15'], editable: true, side_candidates: ['room-liv', 'room-corr', '室外', '阳台/平台'] },
]
const byId = (arr, id) => arr.find(x => x.object_id === id)
// 任务 ⑤b：墙线（客厅上边是一面 200 厚的双线墙：y=4000 是房间一侧的内侧线、y=4200 是外侧线）与门位置，/walls 返回；前端画边界时实时吸附
const WALLS = [[4000, 4000, 9500, 4000], [4000, 4200, 9500, 4200], [4500, -200, 4500, 4000]]
const shoelace = r => Math.round(Math.abs(r.reduce((a, p, i) => { const q = r[(i + 1) % r.length]; return a + p[0] * q[1] - q[0] * p[1] }, 0)) / 2 / 1e4) / 100
const shortCat = c => String(c).split('/')[0]
function* numberedAdds(pg) {
  const counts = new Map()
  for (const add of pg?.add ?? []) {
    const n = (counts.get(add.view_id) ?? 0) + 1
    counts.set(add.view_id, n)
    yield [`${add.view_id}-a${n}`, add]
  }
}
const remainingParts = (outline, added) => polygonClipping.difference([outline], [added]).map(polygon => ({
  outline: polygon[0].slice(0, -1),
  area: polygon.reduce((sum, ring, i) => sum + (i ? -1 : 1) * shoelace(ring), 0),
})).filter(x => x.area >= 1)

 /** 已提交的边界修改（与后端 apply_edits 同结构的简化版：不做吸附、不查墙线，调整直接用用户画的轮廓） */
function applyPolygons(rooms, pg) {
  let out = rooms.slice()
  const origin = []
  for (const it of pg?.adjust || []) {
    const i = out.findIndex(r => r.object_id === it.object_id)
    if (i < 0) continue
    const r = out[i]
    out[i] = { ...r, recognized_outline: r.outline, outline: it.outline, area_m2: shoelace(it.outline), boundary_edit: { kind: 'adjust', orig_area_m2: r.area_m2, area_m2: shoelace(it.outline), ...(it.carried_from ? { carried_from: it.carried_from } : {}) } }
  }
  for (const it of pg?.split || []) {
    const i = out.findIndex(r => r.object_id === it.object_id)
    if (i < 0) continue
    const r = out[i]
    origin.push(r)
    out.splice(i, 1, ...it.split.map((o, k) => ({ ...r, object_id: `${r.object_id}-s${k + 1}`, outline: o, area_m2: shoelace(o), name: shortCat(it.categories[k]), category: it.categories[k], state: '你已确认', why: '依据你确认的功能分区',
      boundary_edit: { kind: 'split', orig_area_m2: r.area_m2, area_m2: shoelace(it.split[k]), from: r.object_id, part: k + 1, ...(it.carried_from ? { carried_from: it.carried_from } : {}) } })))
  }
  for (const it of pg?.merge || []) {
    const rs = it.object_ids.map(id => out.find(r => r.object_id === id)).filter(Boolean)
    if (rs.length < 2) continue
    origin.push(...rs)
    const pieces = it.outlines || rs.map(r => r.outline)
    const a = Math.round(pieces.reduce((x, p) => x + shoelace(p), 0) * 100) / 100
    const merged = { ...rs[0], outline: pieces[0], ...(pieces.length > 1 ? { outlines: pieces } : {}), area_m2: a, name: shortCat(it.category), category: it.category, state: '你已确认', why: '依据你确认的功能分区',
      boundary_edit: { kind: 'merge', orig_area_m2: Math.round(rs.reduce((x, r) => x + r.area_m2, 0) * 100) / 100, area_m2: a, from: it.object_ids, across_wall: pieces.length > 1 } }
    out = out.filter(r => !it.object_ids.includes(r.object_id))
    out.push(merged)
  }
  const deleted = []
  const remember = (r, reason, by) => {
    if (!origin.some(x => x.object_id === r.object_id)) origin.push(r)
    deleted.push({ object_id: r.object_id, view_id: r.view_id, label: r.recognized_name ?? r.name, category: r.recognized_category ?? r.category,
      area_m2: r.area_m2, reason, ...(by ? { by } : {}) })
  }
  for (const it of pg?.delete ?? []) {
    const r = byId(out, it.object_id)
    if (!r) continue
    remember(r, 'deleted')
    out = out.filter(x => x !== r)
  }
  for (const [id, it] of numberedAdds(pg)) {
    out = out.flatMap(r => {
      if (r.view_id !== it.view_id || (r.boundary_edit && r.boundary_edit.kind !== 'clipped')) return [r]
      if (!polygonClipping.intersection([r.outline], [it.outline]).length) return [r]
      const [part] = remainingParts(r.outline, it.outline)
      const original = byId(origin, r.object_id) ?? r
      const by = [...(r.boundary_edit?.by ?? []), id]
      if (!part) { remember(original, 'covered', by); return [] }
      if (!byId(origin, r.object_id)) origin.push(original)
      return [{ ...r, outline: part.outline, area_m2: part.area, recognized_outline: original.outline,
        boundary_edit: { kind: 'clipped', orig_area_m2: original.area_m2, area_m2: part.area, by } }]
    })
    out.push({ object_id: id, view_id: it.view_id, name: it.name ?? shortCat(it.category), category: it.category,
      outline: it.outline, area_m2: shoelace(it.outline), editable: true, state: '你已确认', why: '依据你新增的房间',
      boundary_edit: { kind: 'add', area_m2: shoelace(it.outline), ...(it.carried_from ? { carried_from: it.carried_from } : {}) } })
  }
  return { rooms: out, origin, deleted }
}
// /__mock/config { layoutTitles: true }：视图图名换成虚构演示图名（结果页的功能分区按图名与 overview.views / egress 对上，疏散概况与户型小表才显示）
const D2_TITLES = ['虚构演示平面甲', '虚构演示平面乙']

/** 分块（与 drawing/figures.py 一致）：第 z 级每块是边长 S / 2^z 的正方形，x 自左向右、y 自上向下 */
export const CANVAS_BOX = (() => {
  const x0 = 0, y0 = 0, x1 = 30000, y1 = 9000
  const pad = Math.max(x1 - x0, y1 - y0, 1000) * 0.02
  return [Math.round(x0 - pad), Math.round(y0 - pad), Math.round(x1 + pad), Math.round(y1 + pad)]
})()
const MAX_ZOOM = 5
function tileBox(z, x, y) {
  const b = CANVAS_BOX
  if (z < 0 || z > MAX_ZOOM || x < 0 || y < 0) return null
  const w = b[2] - b[0], h = b[3] - b[1]
  const tw = Math.max(w, h) / (1 << z)
  const nx = Math.max(1, Math.ceil(w / tw - 1e-9)), ny = Math.max(1, Math.ceil(h / tw - 1e-9))
  if (x >= nx || y >= ny) return null
  const x0 = b[0] + x * tw, y1 = b[3] - y * tw
  return [x0, y1 - tw, x0 + tw, y1]
}
const overlaps = (a, b) => a[2] >= b[0] && a[0] <= b[2] && a[3] >= b[1] && a[1] <= b[3]
function tileSvg(z, x, y) {
  const tb = tileBox(z, x, y)
  const s = 512 / (tb[2] - tb[0])
  const X = v => ((v - tb[0]) * s).toFixed(1), Y = v => ((tb[3] - v) * s).toFixed(1)
  const paths = []
  for (const r of ROOMS) {
    const bb = [Math.min(...r.outline.map(p => p[0])), Math.min(...r.outline.map(p => p[1])), Math.max(...r.outline.map(p => p[0])), Math.max(...r.outline.map(p => p[1]))]
    if (!overlaps(bb, tb)) continue
    paths.push('M' + [...r.outline, r.outline[0]].map(p => `${X(p[0])} ${Y(p[1])}`).join(' '))
  }
  if (!paths.length) return null
  return `<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512"><rect width="512" height="512" fill="#ffffff"/><path fill="none" stroke="#262626" stroke-width="0.8" d="${paths.join('')}"/></svg>`
}

export function createStage3({ state, send, readBody, addVersion, dstate, taskPayload }) {
  const V = () => (state.config.layoutTitles ? VIEWS.map((v, i) => ({ ...v, title: D2_TITLES[i] ?? v.title })) : VIEWS)
  const st3 = { confirms: [], skips: [], tileReqs: [] }
  /** 阶段 4（mock-stage4.mjs）挂在这里：layout 返回前加工、确认 / 跳过提交之后的处理 */
  const hooks = {}
  state.isPendingConfirm = id => dstate.tasks.get(id)?.s3 === 'pending'
  const carriedOn = t => /沿用/.test(t.name)
  // 文件名含"沿用边界"：待确认时预填了第 1 版的两处边界修改（调整客厅上边、切分厨房），另有一处（合并）对不上、没有沿用（第 114 条 B）
  const carriedBoundaryOn = t => /沿用边界/.test(t.name)
  const carriedPolygons = () => ({
    adjust: [{ object_id: 'room-liv', outline: sq(4500, 0, 9000, 3600), carried_from: 1 }],
    split: [{ object_id: 'room-kit', split: [sq(2000, 1500, 3250, 3500), sq(3250, 1500, 4500, 3500)], categories: ['厨房', '餐厅'], carried_from: 1 }],
  })
  const DROPPED = [{ kind: 'merge', object_ids: ['room-bed', 'room-unk'], label: '卧室、未识别房间', reason: '房间“卧室”的面积在这一版变了（原识别 4.00 → 4.80 m²），超出误差带' }]

  /** 当前任务的 /layout：基础识别结果 + 已提交的确认（t.saved）+ 第 N 版预填的沿用（待确认且文件名含"沿用"） */
  function layoutFor(t, version) {
    // 任务 ③：按判定版本显示确认（原始识别 = 没有确认；确认之后的版本按确认）；不给 version 时按任务当前的确认（确认页用）
    const useSaved = version == null || (t.confirmAt != null && version >= t.confirmAt)
    const saved = useSaved ? (t.saved || { rooms: [], doors: [] }) : { rooms: [], doors: [] }
    const carry = t.s3 === 'pending' && carriedOn(t)
    const rooms = ROOMS.map(r0 => {
      const r = JSON.parse(JSON.stringify(r0))
      const sv = saved.rooms.find(x => x.object_id === r.object_id)
      const isCarry = carry && r.object_id === 'room-bed'
      if (sv || isCarry) {
        Object.assign(r, { recognized_state: r0.state, recognized_why: r0.why, recognized_category: r0.category, recognized_name: r0.name })
        r.state = '你已确认'
        r.why = isCarry && !sv ? '沿用第 1 版你的确认' : '依据你确认的功能分区'
        if (sv) { r.category = sv.category || r0.category; r.name = sv.name ?? r0.name }
        if (isCarry && !sv) Object.assign(r, { carried: true, carried_from: 1 })
      }
      return r
    })
    const doors = DOORS.map(d0 => {
      const d = JSON.parse(JSON.stringify(d0))
      const sv = saved.doors.find(x => x.object_id === d.object_id)
      const isCarry = carry && d.object_id === 'door-bath-kit'
      if (sv || isCarry) {
        Object.assign(d, { recognized_sides: d0.sides.map(s => s.room), recognized_uncertain: d0.uncertain })
        if (sv) {
          d.sides = sv.sides.map(id => side(id, id === '室外' || id === '柜体' ? id : byId(ROOMS, id)?.category ?? null))
          d.uncertain = false; d.confirmed = true
          if (sv.opens_to) d.opens_to = sv.opens_to
        } else {
          Object.assign(d, { carried: true, carried_from: 1 })
          if (carriedBoundaryOn(t) && version == null) {        // 沿用边界修改的场景：这扇门的一侧是切分出的新房间（第 1 版确认时选的）
            d.sides = [side('room-bath', '卫生间'), side('room-kit-s1', '厨房')]
            d.side_candidates = ['room-bath', 'room-kit-s1', 'room-kit-s2']
          }
        }
      }
      return d
    })
    const prefill = version == null && t.s3 === 'pending' && carriedBoundaryOn(t) && !t.polygons
    const roomPrefill = version == null && t.s3 === 'pending' && /沿用增删/.test(t.name) && !t.polygons
    const sharedClip = version == null && t.s3 === 'pending' && /共同扣除/.test(t.name) && !t.polygons
    const pg = sharedClip ? {
      add: [
        { view_id: 'view-0', outline: sq(4500, 0, 5000, 4000), category: '储物间', name: '左侧储物' },
        { view_id: 'view-0', outline: sq(8500, 0, 9000, 4000), category: '储物间', name: '右侧储物' },
        { view_id: 'view-0', outline: sq(0, 0, 1000, 2000), category: '储物间', name: '西侧储物' },
        { view_id: 'view-0', outline: sq(1000, 0, 2000, 2000), category: '储物间', name: '东侧储物' },
      ],
    } : roomPrefill ? {
      add: [{ view_id: 'view-0', outline: sq(500, 5000, 2300, 6200), category: '储物间', name: '沿用储物间', carried: true, carried_from: 1 }],
      delete: [{ object_id: 'room-kit', carried: true, carried_from: 1 }],
    } : prefill ? carriedPolygons() : (useSaved ? t.polygons : null)
    const ap = applyPolygons(rooms, pg)
    const removed = new Set(ap.deleted.map(r => r.object_id))
    if (removed.size) for (const d of doors) {
      if (d.confirmed || !d.sides.some(s => removed.has(s.room))) continue
      d.recognized_sides ??= d.sides.map(s => s.room)
      d.recognized_uncertain ??= d.uncertain
      d.sides = d.sides.map(s => removed.has(s.room) ? side(null, null) : s)
      d.side_candidates = d.side_candidates.filter(id => !removed.has(id))
      d.uncertain = true
    }
    const lay = { task_id: t.id, confirm_status: t.s3, extent: [0, 0, 30000, 9000], views: V(), rooms: ap.rooms, doors, categories: CATEGORIES, zones: zonesOf(ap.rooms) }
    if (pg) Object.assign(lay, { boundary_edits: pg, origin_rooms: ap.origin })
    if (ap.deleted.length) lay.deleted_rooms = ap.deleted
    if (roomPrefill) lay.polygons_dropped = [
      { kind: 'add', object_ids: [], label: '书房', reason: '这一版已识别出这里的房间「书房」' },
      { kind: 'delete', object_ids: ['old-room'], label: '卧室', reason: '这一版找不到对应的房间' },
    ]
    if (prefill) lay.polygons_dropped = DROPPED
    return lay
  }

  /** 功能分区汇总（与 agent/drawing_api.py _zones 一致）：按视图；数量与面积按房间相加，面积两位小数；类别顺序按 categories；来源按房间状态 */
  const SRC = { 确定: '识别', 你已确认: '你确认', 推测: '推测', 'AI 推测': 'AI推测', 未识别: '未识别' }
  function zonesOf(rooms) {
    return V().filter(v => rooms.some(r => r.view_id === v.view_id)).map(v => {
      const rs = rooms.filter(r => r.view_id === v.view_id)
      const rows = new Map()
      for (const r of rs) {
        const cat = r.category || '未识别类别'
        const row = rows.get(cat) || { category: cat, count: 0, area: 0, source: { 识别: 0, 你确认: 0, 推测: 0, AI推测: 0, 未识别: 0 } }
        row.count++; row.area += r.area_m2 || 0; row.source[SRC[r.state] || '未识别']++
        rows.set(cat, row)
      }
      const idx = c => (CATEGORIES.includes(c) ? CATEGORIES.indexOf(c) : 99)
      return { view_id: v.view_id, title: v.title, units: new Set(rs.map(r => r.unit).filter(Boolean)).size, rooms: rs.length,
        rows: [...rows.values()].sort((a, b) => idx(a.category) - idx(b.category)).map(x => ({ category: x.category, count: x.count, area_m2: Math.round(x.area * 100) / 100, source: x.source })) }
    })
  }

  function countsOf(t) {
    const lay = layoutFor(t)
    const view = V()[0]
    const rs = lay.rooms.filter(r => r.view_id === view.view_id)
    const c = { rooms_total: rs.length, rooms_guess: rs.filter(r => r.state === '推测').length, rooms_ai: rs.filter(r => r.state === 'AI 推测').length, rooms_unknown: rs.filter(r => r.state === '未识别').length,
      doors_uncertain: lay.doors.filter(d => d.uncertain).length }
    return { counts: c, by_view: [{ view_id: view.view_id, title: view.title, ...c }] }
  }
  const confirmOf = t => {
    const out = { status: t.s3, ...countsOf(t) }
    if (t.s3 === 'confirmed') out.confirmed_version = t.latest
    if (t.s3 === 'pending' && carriedOn(t)) out.carried = carriedBoundaryOn(t) ? { from_revision: 1, rooms: 1, doors: 1, polygons: 2, polygons_dropped: 1 } : { from_revision: 1, rooms: 1, doors: 1 }
    if (t.s3 === 'skipped' && t.s3reason) out.reason = t.s3reason
    return out
  }
  const STEP_KEYS = [['read', '读图'], ['plan', '识别功能格局'], ['confirm', '等你确认'], ['rules', '规则判定'], ['explain', '生成说明']]
  const steps = cur => STEP_KEYS.map(([key, label], i) => ({ key, label, status: i < cur ? 'done' : i === cur ? 'now' : 'todo' }))
  /** 运行中的旧步骤序号（0 读图 / 1 识别 / 2 规则 / 3 批注 / -1 排队）→ 五步 */
  const runningSteps = legacy => steps(legacy < 0 ? -1 : legacy === 0 ? 0 : 1)
  const doneSteps = t => steps(t.s3 === 'pending' ? 2 : 5)

  /** 建筑高度来源（任务 ③）：表单上传的任务按上传时的 building_height_source（"项目信息"→项目信息，其余有高度→用户提供，没填→图中文字）；/__mock/drawing 种子任务沿用"项目信息" */
  const heightSrc = t => {
    const f = t.uploaded?.fields
    if (!f) return '项目信息'
    return f.building_height_source === '项目信息' && f.building_height_m ? '项目信息' : f.building_height_m ? '用户提供' : '图中文字'
  }
  function payloadExtras(t) {      // 任务 GET 的 done 附加字段
    const changed = state.config.infoChanged ? { info_changed: state.config.infoChanged } : {}
    if (!t.s3steps) return { confirm: confirmOf(t), ...changed }
    return { confirm: confirmOf(t), stage3_steps: doneSteps(t), ...changed,
      info_used: { building_height_m: t.uploaded?.fields?.building_height_m ? Number(t.uploaded.fields.building_height_m) : 79.8, building_height_source: heightSrc(t), storeys: 30, storeys_source: '图纸识别', building_type: '住宅', building_type_source: '上传前提' } }
  }

  const errOf = (status, code, detail, extra = {}) => ({ status, body: { code, detail, ...extra } })

  /** 校验提交体（与 drawing/rules/corrections.py validate_confirm 的规则一致，只做确认页会碰到的几类） */
  function validate(body) {
    const added = new Set([...numberedAdds(body.polygons)].map(([id]) => id))
    const removed = new Set((body.polygons?.delete ?? []).map(r => r.object_id))
    const errors = []
    for (const e of body.rooms || []) {
      const r = byId(ROOMS, e.object_id)
      if (!r) { errors.push(`没有编号为 ${e.object_id} 的房间`); continue }
      if (!r.editable) { errors.push(`房间 ${e.object_id}：${NE}`); continue }
      if (e.confirm === false) continue
      if (e.category == null && !r.category) errors.push(`房间 ${e.object_id} 尚未识别出类别，确认时须指定 category`)
      if (e.category != null && !CATEGORIES.includes(e.category)) errors.push(`房间 ${e.object_id}：房间类别只能是 ${CATEGORIES.join(' / ')}`)
    }
    for (const e of body.doors || []) {
      const d = byId(DOORS, e.object_id)
      if (!d) { errors.push(`没有编号为 ${e.object_id} 的门`); continue }
      if (!d.editable) { errors.push(`门 ${e.object_id}：${NE}`); continue }
      if (!Array.isArray(e.sides) || e.sides.length !== 2) { errors.push(`门 ${e.object_id} 的 sides 必须包含两个相邻房间`); continue }
      const affected = d.sides.some(s => removed.has(s.room))
      for (const s of e.sides) if (removed.has(s) || (!d.side_candidates.includes(s) && !/^room-kit-s\d+$/.test(s) && !added.has(s)
        && !(affected && (['室外', '阳台/平台', '柜体'].includes(s) || byId(ROOMS, s)?.view_id === d.view_id)))) errors.push(`门 ${e.object_id} 与房间“${s}”不相邻`)      // 切分出的新房间（原编号-s序号）按相邻处理
      if (e.sides[0] === e.sides[1] && e.sides[0] !== '阳台/平台') errors.push(`门 ${e.object_id} 两侧不能是同一个房间`)
      if (e.opens_to && !e.sides.includes(e.opens_to)) errors.push(`门 ${e.object_id} 的开向 opens_to（${e.opens_to}）必须是两侧房间之一`)
    }
    for (const id of state.config.confirm422 || []) errors.push(`房间 ${id} 的类别与相邻房间冲突（模拟）`)
    return errors
  }

  /** 边界修改的结构校验（与 drawing/rules/corrections.py _validate_polygons 同类的几条）→ errors[] 对象数组 */
  function validatePolygons(pg) {
    const errs = []
    const E = (object_id, code, message, extra = {}) => errs.push({ object_id, code, message, ...extra })
    for (const it of pg?.adjust || []) if (!byId(ROOMS, it.object_id)) E(it.object_id, 'unknown_room', `没有编号为 ${it.object_id} 的房间，不能调整边界`)
    for (const it of pg?.split || []) {
      if (!byId(ROOMS, it.object_id)) E(it.object_id, 'unknown_room', `没有编号为 ${it.object_id} 的房间，不能切分`)
      else if (!Array.isArray(it.split) || it.split.length < 2 || !Array.isArray(it.categories) || it.categories.length !== it.split.length || !it.categories.every(Boolean)) E(it.object_id, 'split_category', '切分要给出至少两块轮廓，并且每个新房间都要选类别')
    }
    for (const it of pg?.merge || []) if (!it.category) E(it.object_ids?.[0] ?? null, 'merge_category', '合并后的房间要重新选类别')
    const used = new Set([...(pg?.adjust ?? []).map(r => r.object_id), ...(pg?.split ?? []).map(r => r.object_id),
      ...(pg?.merge ?? []).flatMap(r => r.object_ids)])
    for (const { object_id } of pg?.delete ?? []) {
      if (!byId(ROOMS, object_id)) E(object_id, 'unknown_room', '找不到要删除的房间')
      if (used.has(object_id)) E(object_id, 'duplicate', '一个房间一次只能做一项修改')
      used.add(object_id)
    }
    for (const [id, add] of numberedAdds(pg)) {
      const box = V().find(v => v.view_id === add.view_id)?.box
      const point = add.outline?.[0]
      if (!CATEGORIES.includes(add.category)) E(id, 'add_category', '请选择类别', { point })
      if (!box || !add.outline?.every(([x, y]) => x >= box[0] && x <= box[2] && y >= box[1] && y <= box[3])) {
        E(id, 'outside_view', '房间超出平面范围', { point })
        continue
      }
      if (!Array.isArray(add.outline) || add.outline.length < 3 || shoelace(add.outline) < 1) {
        E(id, 'too_small', '房间面积至少 1 m²', { point })
        continue
      }
      for (const r of ROOMS.filter(r => r.view_id === add.view_id && !used.has(r.object_id))) {
        if (remainingParts(r.outline, add.outline).length > 1) E(id, 'clip_split', `新增的房间把「${r.name}」切成了几块，请先切分或删除它`, { other: r.object_id, point })
      }
    }
    for (const x of state.config.boundary422 || []) errs.push(x)
    return errs
  }

  async function routes(req, res, p, url) {
    const m = p.match(/^\/api\/drawing\/check\/([^/]+)\/(canvas|layout|walls|confirm|confirm\/skip|tiles\/(\d+)\/(\d+)\/(\d+)\.svg)$/)
    if (!m) return null
    const t = dstate.tasks.get(m[1])
    if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这个任务，或任务不属于当前邀请码' })
    if (t.status !== 'done') return send(res, 409, { code: 'not_done', detail: '任务尚未完成' })
    const what = m[2]
    // 格式不支持 / 读取不全：没有读图明细，整套图画布与功能格局不可用（与真实后端一致：404 figure_unavailable）
    if (req.method === 'GET' && ['unsupported', 'partial'].includes(t.scenario)) return send(res, 404, { code: 'figure_unavailable', detail: '这份图纸没有可用的识别数据' })
    if (req.method === 'POST' && what === 'confirm/skip') {
      if (t.s3 === 'confirmed') return send(res, 409, { code: 'already_confirmed', detail: '已经提交过确认，不能跳过确认' })
      t.s3 = 'skipped'
      hooks.onSkip?.(t)
      st3.skips.push(t.id)
      return send(res, 200, { ok: true, confirm: confirmOf(t) })
    }
    if (req.method === 'POST' && what === 'confirm') {
      const body = await readBody(req)
      if (state.config.confirmDelayMs) await new Promise(r => setTimeout(r, state.config.confirmDelayMs))
      if (state.config.confirm504) return send(res, 504, { code: 'rebuild_failed', detail: state.config.confirm504 })
      if (t.expired || t.filesExpired) return send(res, 410, { code: 'expired', detail: '图纸文件已超过保留时长（24 小时）被删除，不能提交确认' })
      const errors = validate(body)
      if (errors.length) return send(res, 422, { code: 'invalid_confirm', detail: errors.join('；'), errors })
      const berrs = validatePolygons(body.polygons)
      if (berrs.length) return send(res, 422, { code: 'invalid_boundary', detail: berrs.map(x => x.message).join('；'), errors: berrs })
      st3.confirms.push({ task: t.id, body })
      t.saved = { rooms: (body.rooms || []).filter(r => r.confirm !== false), doors: body.doors || [] }
      t.polygons = body.polygons || null
      if (t.polygons?.add?.length || t.polygons?.delete?.length) t.deletedRooms = applyPolygons(ROOMS, t.polygons).deleted
      else delete t.deletedRooms
      const stt = addVersion(t, {})
      stt.kind = `依据你的确认（第 ${(t.confirmN = (t.confirmN || 0) + 1)} 次）`
      t.confirmAt = stt.version
      t.s3 = 'confirmed'
      hooks.onConfirm?.(t, body)
      return send(res, 200, taskPayload(t))
    }
    if (req.method !== 'GET') return send(res, 405, { code: 'method', detail: 'method not allowed' })
    if (t.expired || t.filesExpired) return send(res, 410, { code: 'expired', detail: '图纸文件已超过保留时长（24 小时）被删除，确认页面不可用' })
    if (what === 'canvas') {
      return send(res, 200, { task_id: t.id, canvas_box: CANVAS_BOX, tile_px: 512, max_zoom: MAX_ZOOM, views: V().map(v => ({ view_id: v.view_id, title: v.title, box: v.box })) })
    }
    if (what === 'walls') {
      if (url.searchParams.get('view_id') !== 'view-0') return send(res, 404, { code: 'view_not_found', detail: '这张视图没有建出平面模型，没有墙线数据' })
      if (state.config.wallsFail) return send(res, 500, { code: 'x', detail: 'x' })
      return send(res, 200, { task_id: t.id, view_id: 'view-0', snap_mm: 250, walls: WALLS, doors: DOORS.map(d => [d.x, d.y]) })
    }
    if (what === 'layout') { const v = url.searchParams.get('version'); const lay = layoutFor(t, v == null ? undefined : Number(v)); hooks.layout?.(t, lay, v == null ? undefined : Number(v)); return send(res, 200, lay) }
    // 分块底图：越界 404、空块 204、其余返回矢量 SVG
    const z = Number(m[3]), x = Number(m[4]), y = Number(m[5])
    st3.tileReqs.push(`${z}/${x}/${y}`)
    if (!tileBox(z, x, y)) return send(res, 404, { code: 'tile_not_found', detail: '没有这一块底图' })
    const svg = tileSvg(z, x, y)
    const hdr = { 'Cache-Control': 'private, max-age=3600' }
    if (!svg) { res.writeHead(204, hdr); return res.end() }
    res.writeHead(200, { 'Content-Type': 'image/svg+xml', ...hdr })
    return res.end(svg)
  }

  /** 阶段 3 任务 ④：评论位置 → 检查对象（与 agent/drawing_tools.py locate_in 同一顺序的简化版：房间多边形 → 最近的门 ≤ 1 m → 空白；没有批注框） */
  function locate(anchor) {
    const inPoly = (x, y, poly) => { let c = false; for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) { const [xi, yi] = poly[i], [xj, yj] = poly[j]; if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) c = !c } return c }
    const pts = anchor.kind === 'stroke' && anchor.stroke?.length ? anchor.stroke : [[anchor.x, anchor.y]]
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1])
    const cx = (Math.min(...xs) + Math.max(...xs)) / 2, cy = (Math.min(...ys) + Math.max(...ys)) / 2
    const titleOf = id => V().find(v => v.view_id === id)?.title || ''
    const room = ROOMS.find(r => inPoly(cx, cy, r.outline))
    if (room) return { object: { object_id: room.object_id, kind: '房间', label: (room.unit ? room.unit + ' ' : '') + (room.name || room.category || '未识别房间'), rule_codes: [] }, view_title: titleOf(room.view_id) }
    const door = DOORS.map(d => ({ d, dist: Math.hypot(d.x - cx, d.y - cy) })).sort((a, b) => a.dist - b.dist)[0]
    if (door && door.dist <= 1000) return { object: { object_id: door.d.object_id, kind: '门', label: `门 ${door.d.width_mm} mm`, rule_codes: [] }, view_title: titleOf(door.d.view_id) }
    return { object: { object_id: '', kind: '空白', label: '', rule_codes: [] }, view_title: titleOf(anchor.view_id) }
  }

  return { routes, confirmOf, runningSteps, payloadExtras, st3, layoutFor, locate, hooks, viewIds: () => V().map(v => v.view_id) }
}
