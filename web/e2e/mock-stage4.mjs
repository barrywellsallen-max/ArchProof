// 阶段 4 任务 ②（核对口径前端）的模拟后端：口径预览 / 保存 / 列表 / 位置 / 暂停与恢复 / 撤销 / 单处排除，
// 以及结果里的 result.check_rules、/layout 里的 check_rule、确认提交体里的 rules / exclude_rules。字段与 docs/图纸自查接口说明.md 第 13 节一致。
// 只对文件名含"口径"的任务生效（其余任务逐字节不变，现有 e2e 因此不受影响）：把 D2 结果里三项 R8 需核对改成落在阶段 3 模拟布局的三间房上——
//   room-unk（未识别，4.20 m²）、room-bed（推测，4.00 m²）、room-study（AI 推测，13.50 m²，有床图块）。
// 模拟的"同类"规则（不是真实的确定性匹配，只为让前端有位置可显示）：口径范围里每份图纸的 room-unk 与 room-bed 套用，room-study 因"有床图块"不套用；
// 文件名含"独立"的图纸不在项目里（范围只有"只限这份图纸 / 只限这张平面"）。
const EVAC = ['楼梯间', '电梯井', '电梯前室', '公共走道']
const SCOPE_LABELS = { project: '本项目所有图纸（含以后的版本）', series: '只限这份图纸', view: '只限这张平面' }
const ROOMS = {
  'room-unk': { id: 'V01-R022', name: null, label: '未识别房间', area: 4.2, state: '未识别' },
  'room-bed': { id: 'V01-R023', name: '卧室', label: '卧室', area: 4.0, state: '推测' },
  'room-study': { id: 'V01-R024', name: null, label: '房间', area: 13.5, state: 'AI 推测' },
}
const PAIR = ['room-unk', 'room-bed']          // 口径范围内套用的两间
const STUDY_WHY = '有床图块（AI 佐证），不符合口径条件，仍为需核对'
const OTHER_WHY = '有外窗，不符合口径条件，仍为需核对'
const VIEW = { id: 'view-0', title: '标准层平面图' }

export function createStage4({ state, send, readBody, dstate, addVersion, taskPayload }) {
  const rules = new Map()          // rule_id → rule
  const excl = []                  // { rule_id, series_id, room }
  const dismissed = new Set()      // 被忽略的提议 id（turn_id 字符串）
  const commentChanges = new Map() // change_id → record (V0.11)
  const st4 = { previews: [], creates: [], confirms: [], patches: [], deletes: [], excludes: [], unexcludes: [], places: [], lists: [], rejudges: [], dismissals: [], changes: [], undos: [], fail: {} }
  let seq = 0
  let chgSeq = 0
  const reset = () => { rules.clear(); excl.length = 0; dismissed.clear(); commentChanges.clear(); for (const k of Object.keys(st4)) if (Array.isArray(st4[k])) st4[k].length = 0; st4.fail = {}; seq = 0; chgSeq = 0 }

  const isS4 = t => /口径/.test(t.name)
  const isWaiveTask = t => /不适用/.test(t.name)
  const inProject = t => !/独立/.test(t.name)
  const placeOf = (room, t) => ROOMS[room] ? `${VIEW.title} · U01 ${ROOMS[room].name || ROOMS[room].label}（${ROOMS[room].id}）` : room === 'room-liv' ? `${VIEW.title} · U01 客厅（V01-R004）` : `${VIEW.title} · ${room}`
  const nowDate = () => '11/24'
  const kindOf = t => { t.s4n = (t.s4n || 0) + 1; return `核对口径（第 ${t.s4n} 次）` }
  const flatTasks = () => [...dstate.tasks.values()].filter(t => t.owner === 'me' && t.status === 'done' && !t.expired && isS4(t))
  const latestOfSeries = () => { const m = new Map(); for (const t of flatTasks()) { const c = m.get(t.series); if (!c || t.revision > c.revision) m.set(t.series, t) } return [...m.values()] }
  const pending = t => t.s3 === 'pending'

  /** 口径范围内的图纸：project = 项目里每个系列的最新一版；series / view = 源图纸系列的最新一版 */
  function scopeTasks(rule) {
    const all = latestOfSeries()
    if (rule.scope === 'project') return all.filter(inProject)
    return all.filter(t => t.series === rule.source.series_id)
  }
  const isEx = (rid, series, room) => excl.some(x => x.rule_id === rid && x.series_id === series && x.room === room)
  const sourceOf = rule => rule.source

  /** 对这份图纸生效的口径：范围是项目的（图纸在项目里）或源图纸系列就是这一份的 */
  const activeFor = t => [...rules.values()].filter(r => r.status === 'active' && (r.scope === 'project' ? inProject(t) : r.source.series_id === t.series))

  /** 某条口径在某份图纸上的套用 / 不套用 / 排除位置 */
  function placesOn(rule, t) {
    const out = { applied: [], not_applied: [], excluded: [] }
    if (rule.status !== 'active' && !excl.some(x => x.rule_id === rule.rule_id)) return out
    if (rule.kind === 'waive') {
      const rid = rule.conditions?.rule_id || rule.category
      const oid = rule.source.object_id || rule.source.room_object_id || rule.source.door_object_id || 'room-liv'
      const pl = oid === 'door-bed-bath' ? `${VIEW.title} · 卧室 ↔ 卫生间（${oid}）` : `${VIEW.title} · 客厅（${oid}）`
      const baseW = { kind: 'waive', rule_id: rule.rule_id, target_rule_id: rid, task_id: t.id, series_id: t.series, file_name: t.name, revision: t.revision, view_id: VIEW.id, view_title: VIEW.title,
        object_id: oid, room_object_id: oid, place: pl }
      if (isEx(rule.rule_id, t.series, oid)) out.excluded.push({ ...baseW, reason: '你排除了这处' })
      else if (rule.status === 'active') out.applied.push({ ...baseW, is_source: t.series === rule.source.series_id })
      return out
    }
    if (rule.kind === 'door') {
      const did = rule.source.door_object_id || 'door-bed-unk'
      const baseD = { kind: 'door', rule_id: rule.rule_id, task_id: t.id, series_id: t.series, file_name: t.name, revision: t.revision, view_id: VIEW.id, view_title: VIEW.title,
        object_id: did, door_object_id: did, room_object_id: did, place: `${VIEW.title} · 卧室 ↔ 未识别（${did}）` }
      if (isEx(rule.rule_id, t.series, did)) out.excluded.push({ ...baseD, reason: '你排除了这处' })
      else if (rule.status === 'active') out.applied.push({ ...baseD, is_source: t.series === rule.source.series_id })
      return out
    }
    const base = room => ({ rule_id: rule.rule_id, task_id: t.id, series_id: t.series, file_name: t.name, revision: t.revision, view_id: VIEW.id, view_title: VIEW.title,
      room_object_id: room, room_id: ROOMS[room].id, area_m2: ROOMS[room].area, place: placeOf(room, t) })
    for (const room of PAIR) {
      if (isEx(rule.rule_id, t.series, room)) { out.excluded.push({ ...base(room), reason: '你排除了这处' }); continue }
      if (rule.status === 'active') out.applied.push({ ...base(room), is_source: t.series === rule.source.series_id && room === rule.source.room_object_id })
    }
    if (rule.status === 'active') out.not_applied.push({ ...base('room-study'), reason: t.series === rule.source.series_id ? STUDY_WHY : OTHER_WHY })
    return out
  }

  function statsOf(rule) {
    const tasks = scopeTasks(rule)
    const all = { applied: [], not_applied: [], excluded: [] }
    for (const t of tasks) { const p = placesOn(rule, t); for (const k of Object.keys(all)) all[k].push(...p[k]) }
    const byView = {}
    for (const a of all.applied) byView[a.view_title] = (byView[a.view_title] || 0) + 1
    const by_view = Object.entries(byView).map(([view_title, count]) => ({ view_title, count }))
    const n = all.applied.length, m = all.not_applied.length, k = all.excluded.length
    const vp = by_view.length ? `（${by_view.map(x => `${x.view_title} ${x.count}`).join('、')}）` : ''
    const target = rule.scope === 'project' ? '本项目的图纸' : rule.scope === 'series' ? '这份图纸' : '这张平面'
    return { places: all, stats: { applied_count: n, not_applied_count: m, excluded_count: k, conflict_count: 0, by_view,
      usage_text: `套用 ${n} 处${vp} · 不符合条件未套用 ${m} 处 · 你排除 ${k} 处`, undo_text: `这 ${n} 处恢复原判定，${target}会重新检查，不计次数。` } }
  }
  const hooks = { rule: null, note: null }          // 阶段 5：共享项目里口径多一个 given_by（mock-stage5.mjs 挂在这里）
  const ruleOut = rule => ({ ...rule, scope_label: SCOPE_LABELS[rule.scope], stats: statsOf(rule).stats, ...(hooks.rule ? hooks.rule(rule) : {}) })

  /** 口径生效的所有图纸重新判定：新版本 "核对口径（第 n 次）"；待确认的跳过 */
  function rejudge(rule, only) {
    const affected = [], skipped = []
    for (const t of scopeTasks(rule)) {
      if (only && t.id === only) continue
      if (pending(t)) { skipped.push({ task_id: t.id, file_name: t.name, reason: '这份图纸正在等你确认，确认后按口径判定' }); continue }
      const st = addVersion(t, {}); st.kind = kindOf(t); t.s4from = t.s4from ?? st.version
      affected.push({ task_id: t.id, file_name: t.name })
    }
    return { affected, skipped }
  }

  const err = (status, code, detail) => ({ status, body: { code, detail } })

  /** 预览 / 保存的公共校验与候选口径 */
  function candidate(t, body) {
    if (body.kind === 'waive') {
      const proj = inProject(t)
      const scope = body.scope || (proj ? 'project' : 'series')
      if (!SCOPE_LABELS[scope]) return err(422, 'invalid_rule', '范围只能是 project / series / view')
      if (scope === 'project' && !proj) return err(422, 'invalid_rule', '这份图纸不在项目里，范围不能选“本项目所有图纸”')
      const rid = body.rule_id || body.category || 'R14'
      const oid = body.object_id || body.door_object_id || body.room_object_id || ''
      if (oid === 'room-unk') return err(422, 'invalid_rule', '该房间类别未确定或可信度不高，无法提取房间特征')
      if (oid === 'door-bed-unk') return err(422, 'invalid_rule', '门至少一侧位置或房间类别不确定，无法提取门两侧特征')
      if (rid === 'R1') return err(422, 'invalid_rule', '这条规则不针对单个门或单个房间，不能记为「此类不检查」口径')
      const isDoor = rid === 'R4' || rid === 'R11' || rid === 'R15' || oid.startsWith('door-')
      if (isDoor) {
        const sides = oid === 'door-bed-bath' ? ['卧室', '卫生间'] : ['卧室', '厨房']
        const sideDesc = `${sides[0]} ↔ ${sides[1]} 门`
        const txt = (body.text || '').trim() || `${rid} 对${sideDesc}不检查`
        return {
          kind: 'waive', rule_id: rid, object_id: oid, scope, category: rid, failCount: oid === 'door-bed-bath' ? 1 : 0,
          target_desc: sideDesc,
          conditions: { rule_id: rid, target_type: 'door', side_categories: sides.slice().sort() },
          condition_texts: [`规则 ${rid}`, `门两侧房间类别组合：${sideDesc}（不分先后，不含门宽）`],
          text: txt,
          source: { series_id: t.series, task_id: t.id, revision: t.revision, version: t.latest, file_name: t.name, view_id: VIEW.id, view_title: VIEW.title, rule_id: rid, object_id: oid, door_object_id: oid, target_desc: sideDesc, location_text: `${VIEW.title} · ${sideDesc}（${oid}）`, created_date: nowDate() },
        }
      }
      const rcat = oid === 'room-liv' ? '起居室/客厅' : oid === 'room-bed' ? '卧室' : '起居室/客厅'
      const rdesc = oid === 'room-liv' ? '客厅（按起居室/客厅归类）' : oid === 'room-bed' ? '主卧（按卧室归类）' : rcat
      const txt = (body.text || '').trim() || `${rid} 对${rdesc}不检查`
      return {
        kind: 'waive', rule_id: rid, object_id: oid, scope, category: rid, failCount: oid === 'room-liv' ? 1 : 0,
        target_desc: rdesc,
        conditions: { rule_id: rid, target_type: 'room', room_category: rcat },
        condition_texts: [`规则 ${rid}`, `房间类别：${rcat}（不含面积与门数）`],
        text: txt,
        source: { series_id: t.series, task_id: t.id, revision: t.revision, version: t.latest, file_name: t.name, view_id: VIEW.id, view_title: VIEW.title, rule_id: rid, object_id: oid, room_object_id: oid, target_desc: rdesc, location_text: `${VIEW.title} · ${rdesc}（${oid}）`, created_date: nowDate() },
      }
    }
    const isDoor = body.kind === 'door' || body.door_object_id || String(body.object_id || '').startsWith('door-')
    const proj = inProject(t)
    const scope = body.scope || (proj ? 'project' : 'series')
    if (!SCOPE_LABELS[scope]) return err(422, 'invalid_rule', '范围只能是 project / series / view')
    if (scope === 'project' && !proj) return err(422, 'invalid_rule', '这份图纸不在项目里，范围不能选“本项目所有图纸”')
    if (isDoor) {
      const did = body.door_object_id || body.object_id || 'door-bed-unk'
      const sides = body.sides || ['room-bed', '室外']
      const target = sides.find(s => ['室外', '阳台/平台', '柜体'].includes(s)) || body.category || '室外'
      const tgtDisp = target === '阳台/平台' ? '阳台 / 平台' : target
      const txt = (body.text || '').trim() || `门：一侧是卧室、另一侧是${tgtDisp}`
      return { kind: 'door', door: did, scope, category: target,
        conditions: { determined_category: '卧室', uncertain_mode: 'no_room', in_unit: true, unit_composition: { 卧室: 1, 卫生间: 1, 厨房: 1, '起居室/客厅': 1 } },
        condition_texts: ['一侧为可信度高的「卧室」', '另一侧没有房间', '同户型（卧室×1、卫生间×1、厨房×1、起居室×1）'],
        text: txt,
        source: { series_id: t.series, task_id: t.id, revision: t.revision, version: t.latest, file_name: t.name, view_id: VIEW.id, view_title: VIEW.title, door_object_id: did, location_text: `${VIEW.title} · 卧室 ↔ 未识别（${did}）`, created_date: nowDate() } }
    }
    const room = body.object_id || body.room_object_id
    if (!ROOMS[room]) return err(422, 'invalid_rule', '没有找到这个房间')
    if (!body.category) return err(422, 'invalid_rule', '请选择房间类别')
    if (EVAC.includes(body.category)) return err(422, 'invalid_rule', `口径不能把房间定为${body.category}：疏散相关的房间请在功能格局里逐个确认`)
    if (ROOMS[room].state === '确定') return err(422, 'invalid_rule', '这个房间的名称是确定的，不能作为核对口径的来源')
    const area = ROOMS[room].area
    const maxArea = Math.ceil((area + 0.5) * 2) / 2
    const nameCond = ROOMS[room].name ? `房间名为「${ROOMS[room].name}」` : '没有房间名称'
    return { room, scope, category: body.category, conditions: { name: ROOMS[room].name ? { type: 'exact_name', name: ROOMS[room].name } : { type: 'no_name' }, max_doors: 0, max_area_m2: maxArea, adjacent_categories: ['电梯井', '楼梯间'], states: ['推测', 'AI 推测', '未识别'] },
      condition_texts: [nameCond, '没有门', `面积 ≤ ${maxArea.toFixed(1)} m²`, '与电梯井或楼梯间相邻'],
      text: (body.text || '').trim() || `${ROOMS[room].name ? `标注「${ROOMS[room].name}」的房间` : '无名小房间'}是${body.category}`,
      source: { series_id: t.series, task_id: t.id, revision: t.revision, version: t.latest, file_name: t.name, view_id: VIEW.id, view_title: VIEW.title, room_object_id: room, room_id: ROOMS[room].id, location_text: placeOf(room, t), created_date: nowDate() } }
  }

  function newRule(c, t) {
    const rule = { rule_id: `cr_${(++seq).toString(16).padStart(4, '0')}`, project_id: inProject(t) ? 'p-s4' : null, source_series_id: t.series,
      ...(c.kind ? { kind: c.kind } : {}),
      category: c.category, text: c.text, conditions: c.conditions,
      condition_texts: c.condition_texts, scope: c.scope, source: c.source, status: 'active', created_at: Date.now() / 1000 + seq, updated_at: Date.now() / 1000 }
    rules.set(rule.rule_id, rule)
    return rule
  }

  function preview(t, body) {
    const c = candidate(t, body)
    if (c.status) return c
    if (c.kind === 'waive') {
      const cand = { rule_id: '__preview', kind: 'waive', category: c.category, scope: c.scope, status: 'active', conditions: c.conditions, source: c.source }
      const tasks = c.scope === 'project' ? latestOfSeries().filter(inProject) : [t]
      if (!tasks.some(x => x.id === t.id)) tasks.unshift(t)
      const applied = []
      for (const x of tasks) {
        for (const a of placesOn(cand, x).applied) {
          if (x.id === t.id && a.object_id === c.object_id) continue
          applied.push({ ...a, is_source: false, label: x.id === t.id ? a.place : `${x.name} · ${a.place}` })
        }
      }
      const src = { is_source: true, kind: 'waive', task_id: t.id, series_id: t.series, file_name: t.name, revision: t.revision, view_id: VIEW.id, view_title: VIEW.title,
        object_id: c.object_id, room_object_id: c.object_id, place: c.source.location_text, label: `这处 · ${c.source.location_text}` }
      const all = [src, ...applied]
      const fail_count = c.failCount || 0
      return { status: 200, body: {
        kind: 'waive', rule_id: c.rule_id, target_desc: c.target_desc, category: c.category, scope: c.scope, scope_label: SCOPE_LABELS[c.scope], in_project: inProject(t),
        text: c.text, conditions: c.conditions, condition_texts: c.condition_texts, source: c.source,
        fail_count,
        ...(fail_count > 0 ? { fail_warning: `将把 ${fail_count} 处强制性条文问题改为未发现问题` } : {}),
        applied: all, not_applied: [], conflicts: [], counts: { total: all.length, other: all.length - 1, in_drawing: all.filter(a => a.task_id === t.id).length, not_applied: 0, conflict: 0 },
        by_view: [{ view_title: VIEW.title, count: all.length }],
      } }
    }
    if (c.kind === 'door') {
      const cand = { rule_id: '__preview', kind: 'door', category: c.category, scope: c.scope, status: 'active', source: c.source }
      const tasks = c.scope === 'project' ? latestOfSeries().filter(inProject) : [t]
      if (!tasks.some(x => x.id === t.id)) tasks.unshift(t)
      const applied = []
      for (const x of tasks) {
        for (const a of placesOn(cand, x).applied) {
          if (x.id === t.id && a.door_object_id === c.door) continue
          applied.push({ ...a, is_source: false, label: x.id === t.id ? a.place : `${x.name} · ${a.place}` })
        }
      }
      const src = { is_source: true, kind: 'door', task_id: t.id, series_id: t.series, file_name: t.name, revision: t.revision, view_id: VIEW.id, view_title: VIEW.title,
        object_id: c.door, door_object_id: c.door, room_object_id: c.door, place: c.source.location_text, label: `这处 · ${c.source.location_text}` }
      const all = [src, ...applied]
      return { status: 200, body: { kind: 'door', target: c.category, category: c.category, scope: c.scope, scope_label: SCOPE_LABELS[c.scope], in_project: inProject(t), text: c.text, conditions: c.conditions, condition_texts: c.condition_texts, source: c.source,
        applied: all, not_applied: [], conflicts: [], counts: { total: all.length, other: all.length - 1, in_drawing: all.filter(a => a.task_id === t.id).length, not_applied: 0, conflict: 0 },
        by_view: [{ view_title: VIEW.title, count: all.length }] } }
    }
    const cand = { rule_id: '__preview', category: c.category, scope: c.scope, status: 'active', source: c.source }
    const tasks = c.scope === 'project' ? latestOfSeries().filter(inProject) : [t]
    if (!tasks.some(x => x.id === t.id)) tasks.unshift(t)
    const applied = [], not_applied = []
    for (const x of tasks) {
      const p = placesOn(cand, x)
      for (const a of p.applied) {
        if (x.id === t.id && a.room_object_id === c.room) continue
        applied.push({ ...a, is_source: false, label: x.id === t.id ? a.place : `${x.name} · ${a.place}` })
      }
      for (const a of p.not_applied) not_applied.push(a)
    }
    const src = { is_source: true, task_id: t.id, series_id: t.series, file_name: t.name, revision: t.revision, view_id: VIEW.id, view_title: VIEW.title, room_object_id: c.room, room_id: ROOMS[c.room].id,
      area_m2: ROOMS[c.room].area, place: placeOf(c.room, t), label: `这处 · ${placeOf(c.room, t)}` }
    const all = [src, ...applied]
    const byView = {}
    for (const a of all) byView[a.view_title] = (byView[a.view_title] || 0) + 1
    return { status: 200, body: { category: c.category, scope: c.scope, scope_label: SCOPE_LABELS[c.scope], in_project: inProject(t), text: c.text, conditions: c.conditions, condition_texts: c.condition_texts, source: c.source,
      applied: all, not_applied, conflicts: [], counts: { total: all.length, other: all.length - 1, in_drawing: all.filter(a => a.task_id === t.id).length, not_applied: not_applied.length, conflict: 0 },
      by_view: Object.entries(byView).map(([view_title, count]) => ({ view_title, count })) } }
  }

  /** result.check_rules 与 R8 需核对的变化（只对 s4 图纸、已经到了套用的那一版） */
  function decorateResult(t, own, v) {
    if (!isS4(t)) return
    const r8 = own.rules.find(r => r.id === 'R8')
    if (!r8) return
    // 三项 R8 需核对落到模拟布局的三间房上
    const picks = r8.items.filter(i => i.status === '需核对' && i.anno && i.location && i.location.x != null).slice(0, 3)
    const keys = Object.keys(ROOMS)
    picks.forEach((it, k) => {
      const room = ROOMS[keys[k]]
      const stTxt = room.state === '未识别' ? '类别未识别' : room.state === 'AI 推测' ? '类别为 AI 推测' : '类别为推测'
      it.object_id = keys[k]
      it.item = `${room.name || room.label}（${room.state === '未识别' ? '未识别' : room.state}）${room.area.toFixed(2)} m²`
      it.finding = `房间${stTxt}，使用面积 ${room.area.toFixed(2)} m² 不能按类别判定，最多判到需核对`
      it.anno = { ...it.anno, group: `R8-X${k + 1}`, code: `R8-X${k + 1}`, line1: `${it.item}：${it.finding}`, line2: `${room.name || room.label}的${stTxt}，最多判到需核对。`, line2_template: `${room.name || room.label}的${stTxt}，最多判到需核对。` }
      it.location = { ...it.location, rooms: room.name || room.label, text: `${VIEW.title} · ${room.name || room.label}` }
    })
    // 仅对文件名含"不适用"的口径任务注入明确可抽取的问题项（客厅 R14 问题 + 卧室↔卫生间门 R4 问题）
    if (isWaiveTask(t)) {
      const r14 = own.rules.find(r => r.id === 'R14')
      const f14 = r14?.items?.find(i => i.status === '问题')
      if (f14) {
        f14.object_id = 'room-liv'
        f14.item = '客厅 18.00 m²'
        f14.finding = '住宅客厅不满足消防救援条件（模拟问题）'
        f14.location = { ...f14.location, view: VIEW.title, rooms: '客厅', text: `${VIEW.title} · 客厅`, x: 6500, y: 2000 }
        if (f14.anno) f14.anno = { ...f14.anno, line1: '客厅：住宅客厅不满足消防救援条件' }
      }
      const r4 = own.rules.find(r => r.id === 'R4')
      if (r4) {
        const dIt = r4.items.find(i => i.object_id === 'door-bed-bath') || r4.items[0]
        if (dIt) {
          const prevSt = dIt.status
          dIt.object_id = 'door-bed-bath'
          dIt.door_id = 'door-bed-bath'
          dIt.status = '问题'
          dIt.item = '门 750 mm（卧室 ↔ 卫生间）'
          dIt.finding = '卫生间门净宽不足（模拟问题）'
          dIt.location = { ...dIt.location, view: VIEW.title, rooms: '卧室 ↔ 卫生间', text: `${VIEW.title} · 卧室 ↔ 卫生间`, x: 2000, y: 1000 }
          if (dIt.anno) dIt.anno = { ...dIt.anno, line1: '门 750 mm（卧室 ↔ 卫生间）：门宽问题' }
          if (prevSt !== '问题') {
            r4.counts = { ...r4.counts, [prevSt]: Math.max(0, (r4.counts[prevSt] || 0) - 1), 问题: (r4.counts.问题 || 0) + 1 }
            if (own.issue_counts) own.issue_counts = { ...own.issue_counts, [prevSt]: Math.max(0, (own.issue_counts[prevSt] || 0) - 1), 问题: (own.issue_counts.问题 || 0) + 1 }
            if (own.issue_counts_merged) own.issue_counts_merged = { ...own.issue_counts_merged, [prevSt]: Math.max(0, (own.issue_counts_merged[prevSt] || 0) - 1), 问题: (own.issue_counts_merged.问题 || 0) + 1 }
            if (own.summary) own.summary = { ...own.summary, [prevSt]: Math.max(0, (own.summary[prevSt] || 0) - 1), 问题: (own.summary.问题 || 0) + 1 }
          }
        }
      }
    }
    if (t.s4from == null || v < t.s4from) return
    const act = activeFor(t)
    const exAny = excl.filter(x => x.series_id === t.series)
    if (!act.length && !exAny.length) return
    const applied_items = [], not_applied_items = [], excluded_items = [], rulesMeta = []
    let excluded_count = 0
    const removed = new Set()
    for (const rule of act) {
      const p = placesOn(rule, t)
      const src = rule.source
      for (const a of p.applied) {
        if (rule.kind === 'waive') {
          const rObj = own.rules.find(r => r.id === a.target_rule_id)
          const idx = rObj ? rObj.items.findIndex(i => i.object_id === a.object_id) : -1
          let before_status = '需核对'
          if (idx >= 0) {
            const it = rObj.items[idx]
            before_status = it.status
            rObj.items[idx] = {
              ...it, status: '未发现问题',
              finding: `${it.finding}（按你在「${src.location_text}」的核对口径：${rule.text}）`,
              user_provided: true, user_basis: '核对口径',
              check_rule_id: rule.rule_id, check_rule_source: src.location_text, check_rule_text: rule.text, check_rule_kind: 'waive',
            }
            if (before_status !== '未发现问题') {
              rObj.counts = { ...rObj.counts, [before_status]: Math.max(0, (rObj.counts[before_status] || 0) - 1), 未发现问题: (rObj.counts.未发现问题 || 0) + 1 }
              if (own.issue_counts && before_status in own.issue_counts) own.issue_counts = { ...own.issue_counts, [before_status]: Math.max(0, own.issue_counts[before_status] - 1) }
              if (own.issue_counts_merged && before_status in own.issue_counts_merged) own.issue_counts_merged = { ...own.issue_counts_merged, [before_status]: Math.max(0, own.issue_counts_merged[before_status] - 1) }
              if (own.summary) own.summary = { ...own.summary, [before_status]: Math.max(0, (own.summary[before_status] || 0) - 1), 未发现问题: (own.summary.未发现问题 || 0) + 1 }
            }
          }
          applied_items.push({ ...a, rule_text: rule.text, category: rule.category, source_loc: src.location_text, source_file: src.file_name, source_revision: src.revision, source_date: src.created_date,
            ...(hooks.rule ? hooks.rule(rule) : {}),
            note: (hooks.note || (x => x))(a.is_source ? `你在这里给出的口径 · 按你在「${src.location_text}」的核对口径` : `按你在「${src.location_text}」的核对口径`),
            before_status, after_status: '未发现问题', before_summary: `原：${before_status}（${a.target_rule_id}）` })
          continue
        }
        if (rule.kind === 'door') {
          applied_items.push({ ...a, rule_text: rule.text, category: rule.category, source_loc: src.location_text, source_file: src.file_name, source_revision: src.revision, source_date: src.created_date,
            ...(hooks.rule ? hooks.rule(rule) : {}),
            note: (hooks.note || (x => x))(a.is_source ? `你在这里给出的口径 · 门两侧按你在「${src.location_text}」的核对口径` : `门两侧按你在「${src.location_text}」的核对口径`),
            before_status: '需核对', after_status: '未发现问题', before_summary: '原：需核对（R4 门宽）' })
          continue
        }
        removed.add(a.room_object_id)
        const hadItem = picks.some((_, k) => keys[k] === a.room_object_id)
        applied_items.push({ ...a, rule_text: rule.text, category: rule.category, source_loc: src.location_text, source_file: src.file_name, source_revision: src.revision, source_date: src.created_date,
          ...(hooks.rule ? hooks.rule(rule) : {}),
          note: (hooks.note || (x => x))(a.is_source ? `你在这里给出的口径 · 按你在「${src.location_text}」的核对口径` : `按你在「${src.location_text}」的核对口径`),
          before_status: hadItem ? '需核对' : '不涉及', after_status: '不涉及', before_summary: hadItem ? '原：需核对（R8 房间使用面积，类别为推测）' : '原：不涉及' })
      }
      not_applied_items.push(...p.not_applied)
      excluded_items.push(...p.excluded)
      excluded_count += p.excluded.length
      rulesMeta.push({ rule_id: rule.rule_id, ...(rule.kind ? { kind: rule.kind } : {}), category: rule.category, text: rule.text, scope: rule.scope, source_loc: src.location_text, source_file: src.file_name, source_revision: src.revision, source_date: src.created_date,
        applied_count: p.applied.length, not_applied_count: p.not_applied.length, excluded_count: p.excluded.length, undo_text: statsOf(rule).stats.undo_text,
        ...(hooks.rule ? hooks.rule(rule) : {}) })
    }
    if (!applied_items.length && !excluded_count) return
    const gone = r8.items.filter(i => removed.has(i.object_id) && i.status === '需核对')
    r8.items = r8.items.filter(i => !gone.includes(i))
    r8.counts = { ...r8.counts, 需核对: (r8.counts['需核对'] ?? 0) - gone.length }
    for (const k of ['issue_counts', 'issue_counts_merged']) if (own[k]) own[k] = { ...own[k], 需核对: own[k]['需核对'] - gone.length }
    own.check_rules = { applied_count: applied_items.length, not_applied_count: not_applied_items.length, excluded_count, conflict_count: 0, rules: rulesMeta, applied_items, not_applied_items, excluded_items, conflicts: [] }
  }

  /** /layout：口径命中的房间（待确认时，以及口径判定版本）显示为"你已确认"并带 check_rule */
  function decorateLayout(t, lay, version) {
    if (!isS4(t)) return
    const useIt = version == null ? pending(t) : (t.s4from != null && version >= t.s4from)
    if (!useIt) return
    const hit = new Map()
    for (const rule of activeFor(t)) {
      if (rule.kind === 'door') {
        const did = rule.source.door_object_id || 'door-bed-unk'
        if (!isEx(rule.rule_id, t.series, did)) {
          const d = lay.doors.find(x => x.object_id === did)
          if (d && !d.confirmed) {
            const src = rule.source
            d.recognized_sides = d.sides.map(s => s.room)
            d.recognized_uncertain = d.uncertain
            d.sides = [{ room: 'room-bed', category: '卧室' }, { room: rule.category, category: rule.category }]
            d.uncertain = false
            d.check_rule = { rule_id: rule.rule_id, target: rule.category, category: rule.category, text: rule.text, source_loc: src.location_text, source_file: src.file_name, source_revision: src.revision, source_date: src.created_date, why: `门两侧按你在「${src.location_text}」的核对口径：${rule.text}` }
          }
        }
        continue
      }
      for (const room of PAIR) {
        if (isEx(rule.rule_id, t.series, room)) continue
        if (!hit.has(room)) hit.set(room, rule)
      }
    }
    for (const r of lay.rooms) {
      const rule = hit.get(r.object_id)
      if (!rule || r.state === '你已确认') continue
      const src = rule.source
      Object.assign(r, { recognized_state: r.state, recognized_why: r.why, recognized_category: r.category, recognized_name: r.name })
      r.state = '你已确认'; r.category = rule.category
      r.why = `按你在「${src.location_text}」的核对口径：${rule.text}`
      r.check_rule = { rule_id: rule.rule_id, category: rule.category, text: rule.text, source_loc: src.location_text, source_file: src.file_name, source_revision: src.revision, source_date: src.created_date }
    }
  }

  /** 确认提交：rules 保存口径（与确认同一事务）、exclude_rules 记单处排除；保存后范围内其他图纸重新判定 */
  function onConfirm(t, body) {
    if (!isS4(t)) return
    st4.confirms.push({ task: t.id, rules: body.rules ?? null, exclude_rules: body.exclude_rules ?? null })
    for (const e of body.exclude_rules || []) {
      const room = typeof e === 'string' ? e : e.object_id
      const rid = typeof e === 'string' ? [...rules.values()].find(r => r.status === 'active')?.rule_id : e.rule_id
      if (rid && room) excl.push({ rule_id: rid, series_id: t.series, room })
    }
    const made = []
    for (const r of body.rules || []) {
      const isDoor = r.kind === 'door' || String(r.object_id || '').startsWith('door-')
      const dEntry = isDoor ? (body.doors || []).find(d => d.object_id === r.object_id) : null
      const c = candidate(t, dEntry ? { ...r, sides: dEntry.sides } : r)
      if (c.status) continue
      made.push(newRule(c, t))
    }
    if (made.length || (body.exclude_rules || []).length || [...rules.values()].some(r => r.status === 'active')) t.s4from = t.latest
    for (const r of made) rejudge(r, t.id)
  }
  function onSkip(t) {
    if (!isS4(t) || ![...rules.values()].some(r => r.status === 'active' && (r.scope === 'project' ? inProject(t) : r.source.series_id === t.series))) return
    const st = addVersion(t, {}); st.kind = kindOf(t); t.s4from = st.version
  }

  const ruleById = (rid, res) => { const r = rules.get(rid); if (!r) send(res, 404, { code: 'rule_not_found', detail: '核对口径不存在' }); return r }

  async function routes(req, res, p) {
    let m = p.match(/^\/api\/projects\/([^/]+)\/check-rules$/)
    if (m && req.method === 'GET') {
      st4.lists.push(m[1])
      if (state.config.checkRulesFail) return send(res, 500, { code: 'x', detail: '读取口径失败' })
      const list = [...rules.values()].filter(r => r.project_id).sort((a, b) => b.created_at - a.created_at).map(ruleOut)
      return send(res, 200, { project_id: m[1], rules: list, total: list.length })
    }
    m = p.match(/^\/api\/drawing\/check\/([^/]+)\/changes\/([^/]+)\/undo$/)
    if (m && req.method === 'POST') {
      const t = dstate.tasks.get(m[1])
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这个图纸任务' })
      const ch = commentChanges.get(m[2])
      if (!ch || ch.task_id !== t.id) return send(res, 404, { code: 'change_not_found', detail: '没有找到这条修改记录' })
      const viewerUid = state.curViewer?.uid || 'U001'
      if (ch.actor && ch.actor !== viewerUid && viewerUid !== 'U001') {
        return send(res, 403, { code: 'owner_only', detail: '只有这条评论的作者或项目所有者可以撤销这次改动' })
      }
      if (ch.status === 'undone') return send(res, 409, { code: 'already_undone', detail: '这次改动已经撤销过' })
      for (const rid of ch.rule_ids || []) rules.delete(rid)
      if (ch.resolve_key && t.feedback) delete t.feedback[ch.resolve_key]
      t.undoN = (t.undoN || 0) + 1
      const st = addVersion(t, {}); st.kind = `撤销按评论处理（第 ${t.undoN} 次）`
      ch.status = 'undone'
      ch.undo_version = st.version
      ch.undo_allowed = false
      st4.undos.push({ task: t.id, change_id: ch.change_id })
      return send(res, 200, { ...taskPayload(t), undone_change: { change_id: ch.change_id, status: 'undone', undo_version: st.version } })
    }
    m = p.match(/^\/api\/drawing\/check\/([^/]+)\/pending-proposals$/)
    if (m && req.method === 'GET') {
      const t = dstate.tasks.get(m[1])
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这个图纸任务' })
      const proposals = collectPending(t)
      return send(res, 200, { task_id: t.id, proposals, total: proposals.length })
    }
    m = p.match(/^\/api\/drawing\/check\/([^/]+)\/pending-proposals\/apply$/)
    if (m && req.method === 'POST') {
      const t = dstate.tasks.get(m[1])
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这个图纸任务' })
      const body = await readBody(req)
      st4.rejudges.push({ task: t.id, body })
      if (pending(t)) return send(res, 409, { code: 'confirm_pending', detail: '图纸尚未完成功能格局确认，请在确认页勾选保存或先跳过确认' })
      const reqIds = [...new Set((body.proposal_ids || body.ids || []).map(x => String(x).trim()).filter(Boolean))]
      if (!reqIds.length) return send(res, 422, { code: 'invalid_rule', detail: '请至少选择一条核对口径提议' })
      const allProps = collectProposalItems(t)
      const byId = new Map(allProps.map(x => [x.id, x]))
      const applied_proposals = []
      const skipped_proposals = []
      const made = []
      const batchPairs = new Set()
      for (const pid of reqIds) {
        const it = byId.get(pid)
        if (!it || dismissed.has(pid)) { skipped_proposals.push({ id: pid, reason: '提议不存在或已忽略' }); continue }
        const pairKey = `${it.object_id}|${it.category}`
        if (batchPairs.has(pairKey) || isAdopted(it.object_id, it.category)) {
          skipped_proposals.push({ id: pid, object_id: it.object_id, category: it.category, reason: '该位置已按此类别生效' })
          continue
        }
        if (!it.can_apply) {
          skipped_proposals.push({ id: pid, object_id: it.object_id, category: it.category, reason: it.reason || '不符合生效条件' })
          continue
        }
        const c = candidate(t, { object_id: it.object_id, category: it.category, ...(it.kind ? { kind: it.kind } : {}), ...(it.rule_id ? { rule_id: it.rule_id } : {}), ...(it.text ? { text: it.text } : {}), scope: inProject(t) ? 'project' : 'series' })
        if (c.status) {
          skipped_proposals.push({ id: pid, object_id: it.object_id, category: it.category, reason: c.body?.detail || '不符合生效条件' })
          continue
        }
        if ((c.failCount || 0) > 0 && !body.confirm_fail && !(Array.isArray(body.confirm_fail_ids) && body.confirm_fail_ids.includes(pid))) {
          return send(res, 422, { code: 'confirm_fail_required', detail: `将把 ${c.failCount} 处强制性条文问题改为未发现问题，请勾选确认后再重新审查` })
        }
        const rule = newRule(c, t)
        made.push(rule)
        batchPairs.add(pairKey)
        applied_proposals.push({ id: pid, rule_id: rule.rule_id, object_id: it.object_id, category: it.category })
      }
      let affected = [], skipped = []
      if (made.length) {
        const st = addVersion(t, {}); st.kind = kindOf(t); t.s4from = st.version
        if (made.some(ru => ru.scope === 'project')) {
          const rj = rejudge(made[0], t.id)
          affected = rj.affected; skipped = rj.skipped
        }
      }
      return send(res, 200, { ...taskPayload(t), applied_proposals, skipped_proposals, rules: made.map(ruleOut), affected_tasks: affected, skipped_tasks: skipped })
    }
    m = p.match(/^\/api\/drawing\/check\/([^/]+)\/pending-proposals\/([^/]+)\/dismiss$/)
    if (m && req.method === 'POST') {
      const t = dstate.tasks.get(m[1])
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这个图纸任务' })
      const pid = decodeURIComponent(m[2])
      dismissed.add(pid)
      st4.dismissals.push({ task: t.id, id: pid })
      return send(res, 200, { ok: true, id: pid })
    }
    m = p.match(/^\/api\/drawing\/check\/([^/]+)\/check-rules(\/preview)?$/)
    if (m) {
      const t = dstate.tasks.get(m[1])
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这个图纸任务' })
      if (req.method === 'GET') { const list = [...rules.values()].map(ruleOut); return send(res, 200, { task_id: t.id, series_id: t.series, project_id: inProject(t) ? 'p-s4' : null, rules: list, total: list.length }) }
      if (req.method !== 'POST') return send(res, 405, { code: 'method', detail: 'method not allowed' })
      const body = await readBody(req)
      if (m[2]) {
        st4.previews.push({ task: t.id, body })
        if (state.config.previewDelayMs) await new Promise(r => setTimeout(r, state.config.previewDelayMs))
        const r = preview(t, body)
        return send(res, r.status, r.body)
      }
      st4.creates.push({ task: t.id, body })
      if (pending(t)) return send(res, 409, { code: 'confirm_pending', detail: '这份图纸还在等你确认，请在确认功能格局页勾选“记为核对口径”后一起提交' })
      if (state.config.createRuleError) return send(res, 409, { code: 'rule_limit', detail: state.config.createRuleError })
      const c = candidate(t, body)
      if (c.status) return send(res, c.status, c.body)
      if (c.kind === 'waive' && (c.failCount || 0) > 0 && !body.confirm_fail) {
        return send(res, 422, { code: 'confirm_fail_required', detail: `将把 ${c.failCount} 处强制性条文问题改为未发现问题，请勾选确认后再保存` })
      }
      const rule = newRule(c, t)
      const st = addVersion(t, {}); st.kind = kindOf(t); t.s4from = st.version
      const { affected, skipped } = rejudge(rule, t.id)
      return send(res, 200, { ...taskPayload(t), rule: ruleOut(rule), affected_tasks: affected, skipped_tasks: skipped })
    }
    m = p.match(/^\/api\/drawing\/check-rules\/([^/]+)(?:\/(places|exclude|unexclude))?$/)
    if (m) {
      const rule = ruleById(m[1], res)
      if (!rule) return undefined
      const what = m[2]
      if (req.method === 'GET' && what === 'places') {
        st4.places.push(rule.rule_id)
        const s = statsOf(rule)
        return send(res, 200, { rule: ruleOut(rule), applied: s.places.applied, not_applied: s.places.not_applied, excluded: s.places.excluded, conflicts: [] })
      }
      if (req.method === 'PATCH' && !what) {
        const body = await readBody(req)
        st4.patches.push({ rule: rule.rule_id, body })
        if (body.text != null) rule.text = String(body.text)
        if (body.status) rule.status = body.status
        const { affected, skipped } = rejudge(rule)
        return send(res, 200, { ok: true, rule: ruleOut(rule), affected_tasks: affected, skipped_tasks: skipped })
      }
      if (req.method === 'DELETE' && !what) {
        st4.deletes.push(rule.rule_id)
        const was = rule.status === 'active'
        const scope = scopeTasks(rule)
        rules.delete(rule.rule_id)
        for (let i = excl.length - 1; i >= 0; i--) if (excl[i].rule_id === rule.rule_id) excl.splice(i, 1)
        const affected = [], skipped = []
        if (was) for (const t of scope) { if (pending(t)) { skipped.push({ task_id: t.id, file_name: t.name, reason: '等你确认' }); continue } const st = addVersion(t, {}); st.kind = kindOf(t); affected.push({ task_id: t.id, file_name: t.name }) }
        return send(res, 200, { ok: true, rule_id: rule.rule_id, affected_tasks: affected, skipped_tasks: skipped })
      }
      if (req.method === 'POST' && (what === 'exclude' || what === 'unexclude')) {
        const body = await readBody(req)
        const t = dstate.tasks.get(body.task_id)
        const room = body.object_id || body.room_object_id
        if (!t || !room) return send(res, 422, { code: 'invalid_rule', detail: '请提供 task_id 与房间编号' })
        ;(what === 'exclude' ? st4.excludes : st4.unexcludes).push({ rule: rule.rule_id, body })
        if (what === 'exclude') { if (!isEx(rule.rule_id, t.series, room)) excl.push({ rule_id: rule.rule_id, series_id: t.series, room }) }
        else { const i = excl.findIndex(x => x.rule_id === rule.rule_id && x.series_id === t.series && x.room === room); if (i >= 0) excl.splice(i, 1) }
        const st = addVersion(t, {}); st.kind = kindOf(t); t.s4from = t.s4from ?? st.version
        return send(res, 200, { ok: true, rule: ruleOut(rule), task: taskPayload(t), affected_tasks: [], skipped_tasks: [] })
      }
      return send(res, 405, { code: 'method', detail: 'method not allowed' })
    }
    return null
  }

  /** 测试用：直接播种口径 { rules: [{ text, category, scope, status, task（来源任务 id）, room }] } */
  function seed(body) {
    const out = []
    for (const s of body.rules || []) {
      const t = dstate.tasks.get(s.task)
      const room = s.room || 'room-unk'
      const c = candidate(t, { object_id: room, category: s.category || '设备/管井', scope: s.scope, text: s.text })
      if (c.status) throw new Error(JSON.stringify(c.body))
      const rule = newRule(c, t)
      if (s.status) rule.status = s.status
      if (!s.no_version) { const st = addVersion(t, {}); st.kind = kindOf(t); t.s4from = t.s4from ?? st.version }
      out.push(rule.rule_id)
    }
    for (const e of body.excludes || []) excl.push(e)
    if (body.fail) Object.assign(st4.fail, body.fail)
    return { ids: out }
  }

  const isAdopted = (oid, cat, kind) => [...rules.values()].some(r => r.status === 'active' && (r.source?.object_id === oid || r.source?.room_object_id === oid || r.source?.door_object_id === oid) && r.category === cat && (!kind || (r.kind || 'room') === kind))
  const findDrawingSession = t => [...state.sessions.values()].find(v => v.owner === 'me' && !v.deleted && v.drawingTask && dstate.tasks.get(v.drawingTask)?.series === t.series)

  function collectProposalItems(t) {
    const ses = findDrawingSession(t)
    const out = []
    if (ses) {
      const threadNo = new Map()
      for (const turn of ses.turns) {
        if (turn.deleted || !turn.anchor) continue
        if (!turn.anchor.thread_id) threadNo.set(turn.turn_id, threadNo.size + 1)
        const prop = turn.result?.rule_proposal
        if (!prop) continue
        const oid = prop.object_id
        const cat = prop.category
        const kind = prop.kind || 'room'
        let can_apply = true
        let reason = ''
        let fail_count = 0
        let original_status = ''
        let target_place = ROOMS[oid] ? placeOf(oid, t) : `${VIEW.title} · ${prop.label || oid}`
        if (pending(t)) {
          can_apply = false; reason = '图纸尚未完成功能格局确认，请在确认页勾选保存或先跳过确认'
        } else if (st4.fail[oid]) {
          can_apply = false; reason = String(st4.fail[oid])
        } else {
          const c = candidate(t, { object_id: oid, category: cat, ...(kind === 'waive' ? { kind: 'waive', rule_id: prop.rule_id || cat, text: prop.text } : kind === 'door' ? { kind: 'door', door_object_id: oid } : {}), scope: inProject(t) ? 'project' : 'series' })
          if (c.status) { can_apply = false; reason = c.body?.detail || '不符合生效条件' }
          else if (kind === 'waive') {
            fail_count = c.failCount || 0
            original_status = fail_count > 0 ? '问题' : '需核对'
            target_place = c.source?.location_text || target_place
          } else if (kind === 'door') {
            target_place = c.source?.location_text || target_place
          }
        }
        const msg = String(turn.user_message || '').trim()
        const summary = msg.length > 60 ? msg.slice(0, 60) + '…' : msg
        const viewer = state.curViewer || { uid: 'U001', username: 'lin_arch' }
        const author = turn.author || { uid: viewer.uid, username: viewer.username }
        const cno = threadNo.get(turn.anchor.thread_id || turn.turn_id) || 1
        out.push({
          id: String(turn.turn_id),
          source_type: 'comment',
          source_label: `评论 #${cno}`,
          turn_id: turn.turn_id,
          turn_index: turn.turn_index ?? 0,
          thread_id: turn.anchor.thread_id || turn.turn_id,
          comment_no: cno,
          author,
          summary,
          understood_text: prop.understood_text || (kind === 'waive' ? `${prop.rule_id || cat} 对「${prop.label || oid}」不检查（此类不适用）` : kind === 'door' ? `将「${prop.label || oid}」不确定一侧记为「${cat}」，同类门均按此判定` : `将「${prop.label || oid}」记为「${cat}」，同类房间均按此判定`),
          created_at: turn.created_at || Date.now() / 1000,
          task_id: prop.task_id || t.id,
          object_id: oid,
          category: cat,
          ...(kind === 'waive' ? {
            kind: 'waive',
            rule_id: prop.rule_id || cat,
            text: prop.text || '',
            original_status,
            fail_count,
            ...(fail_count > 0 ? { fail_warning: `将把 ${fail_count} 处强制性条文问题改为未发现问题` } : {}),
          } : kind === 'door' ? { kind: 'door', door_target: cat } : {}),
          label: prop.label || '',
          target_place,
          can_apply,
          reason,
        })
      }
    }
    for (const [k, fb] of Object.entries(t.feedback || {})) {
      const prop = fb?.proposal
      if (!prop || fb.proposal_status !== 'understood') continue
      const viewer = state.curViewer || { uid: 'U001', username: 'lin_arch' }
      out.push({
        id: `fb:${k}`,
        source_type: 'feedback',
        source_label: '问题清单备注',
        turn_id: 0, turn_index: 0, thread_id: 0, comment_no: 0,
        author: { uid: viewer.uid, username: viewer.username },
        summary: fb.note || prop.summary || '',
        understood_text: prop.understood_text || '',
        created_at: fb.at || Date.now() / 1000,
        task_id: t.id,
        object_id: prop.object_id,
        category: prop.category,
        kind: prop.kind || 'waive',
        ...(prop.rule_id ? { rule_id: prop.rule_id } : {}),
        ...(prop.target_desc ? { target_desc: prop.target_desc } : {}),
        ...(prop.text ? { text: prop.text } : {}),
        ...(prop.original_status ? { original_status: prop.original_status } : {}),
        ...(prop.fail_count ? { fail_count: prop.fail_count } : {}),
        ...(prop.fail_warning ? { fail_warning: prop.fail_warning } : {}),
        label: prop.label || '',
        target_place: prop.target_place || '',
        can_apply: prop.can_apply !== false && !st4.fail[prop.object_id],
        reason: st4.fail[prop.object_id] || prop.reason || '',
      })
    }
    return out
  }

  function collectPending(t) {
    return collectProposalItems(t).filter(it => !dismissed.has(it.id) && !isAdopted(it.object_id, it.category, it.kind))
  }

  function decorateComments(ses, threads) {
    const t = ses.drawingTask ? dstate.tasks.get(ses.drawingTask) : null
    if (!t) return threads
    const viewerUid = state.curViewer?.uid || 'U001'
    return threads.map(th => ({
      ...th,
      turns: th.turns.map(turn => {
        let outTurn = turn
        const ac = outTurn.result?.applied_change
        if (ac && commentChanges.has(ac.change_id)) {
          const live = commentChanges.get(ac.change_id)
          const canUndo = live.status === 'applied' && (live.actor === viewerUid || viewerUid === 'U001')
          outTurn = { ...outTurn, result: { ...outTurn.result, applied_change: { ...ac, status: live.status, undo_version: live.undo_version, undo_allowed: canUndo } } }
        }
        const prop = outTurn.result?.rule_proposal
        if (!prop || !isAdopted(prop.object_id, prop.category, prop.kind)) return outTurn
        return { ...outTurn, result: { ...outTurn.result, rule_proposal: { ...prop, adopted: true } } }
      }),
    }))
  }

  const PROPOSAL_CUES = ['都是', '这种', '这类', '这样的', '同类', '一律', '全部', '以后', '全都', '都按', '全按', '均按', '统一按', '通通', '统统', '类似']
  const PROPOSAL_ALIASES = {
    卧室: '卧室', 主卧: '卧室', 次卧: '卧室', 客卧: '卧室', 儿童房: '卧室', 老人房: '卧室',
    '起居室/客厅': '起居室/客厅', 起居室: '起居室/客厅', 客厅: '起居室/客厅', 餐厅: '餐厅', 厨房: '厨房',
    卫生间: '卫生间', 洗手间: '卫生间', 厕所: '卫生间', 主卫: '卫生间', 客卫: '卫生间', 公卫: '卫生间', 浴室: '卫生间',
    阳台: '阳台', 生活阳台: '阳台', 景观阳台: '阳台',
    套内过道: '套内过道', 户内过道: '套内过道', 入户过道: '套内过道', 玄关: '套内过道', 过道: '套内过道',
    储物间: '储物间', 储藏: '储物间', 储藏间: '储物间', 储藏室: '储物间', 杂物间: '储物间',
    衣帽间: '衣帽间', 衣柜间: '衣帽间', 步入式衣帽间: '衣帽间', 步入式衣柜: '衣帽间',
    '设备/管井': '设备/管井', 管井: '设备/管井', 水井: '设备/管井', 风井: '设备/管井', 强电井: '设备/管井', 弱电井: '设备/管井', 电井: '设备/管井', 管道井: '设备/管井', 设备井: '设备/管井', 设备间: '设备/管井', 设备平台: '设备/管井',
    '庭院/室外': '庭院/室外', 庭院: '庭院/室外', 露台: '庭院/室外', 其他: '其他',
  }
  const PROPOSAL_EVAC = new Set(['楼梯间', '电梯井', '电梯前室', '公共走道', '合用前室', '消防电梯前室', '前室', '公共过道', '公区过道'])
  const PROPOSAL_TERMS = [...Object.keys(PROPOSAL_ALIASES), ...PROPOSAL_EVAC].sort((a, b) => b.length - a.length)

  function proposalFor(t, anchor, message) {
    const msg = String(message || '').trim()
    if (t && isWaiveTask(t) && anchor && /柜体|室外|阳台/.test(msg) && anchor.object?.kind === '门') {
      const cat = /柜体/.test(msg) ? '柜体' : /阳台/.test(msg) ? '阳台/平台' : '室外'
      const oid = anchor.object?.object_id || 'door-bed-unk'
      return { kind: 'door', source: 'model', task_id: t.id, object_id: oid, category: cat, label: anchor.object?.label || '门', understood_text: `将「卧室 ↔ 未识别」不确定一侧记为「${cat}」，同类门均按此判定` }
    }
    if (t && isWaiveTask(t) && anchor && /不检查|不适用/.test(msg)) {
      const oid = anchor.object?.object_id || 'room-liv'
      const isModelStyle = /按|记为|算|忽略/.test(msg)
      const desc = oid === 'room-liv' ? '客厅（按起居室/客厅归类）' : (anchor.object?.label || oid)
      if (isModelStyle) {
        return { kind: 'waive', source: 'model', rule_id: 'R14', task_id: t.id, object_id: oid, category: 'R14', label: anchor.object?.label || '', text: `R14 对${desc}不检查`, understood_text: `R14 对「${desc}」不检查（此类不适用）` }
      }
      return { kind: 'waive', rule_id: 'R14', task_id: t.id, object_id: oid, category: 'R14', label: anchor.object?.label || '', text: 'R14 对起居室/客厅不检查' }
    }
    if (!t || !isS4(t) || !anchor || anchor.object?.kind !== '房间') return null
    const oid = anchor.object.object_id
    const room = ROOMS[oid]
    if (!room || room.state === '确定') return null
    if (!msg || !PROPOSAL_CUES.some(w => msg.includes(w))) return null
    const found = []
    let i = 0
    while (i < msg.length) {
      const term = PROPOSAL_TERMS.find(k => msg.startsWith(k, i))
      if (!term) { i++; continue }
      const before = msg.slice(Math.max(0, i - 8), i)
      const after = msg.slice(i + term.length)
      i += term.length
      if (term === '其他' && (/^(?:房间|地方|位置|问题|情况|规则|楼层|门|窗|层|人|的|都|也|还)/.test(after) || (!/(?:是|为|成|作|归|类|按)\s*$/.test(before) && after.trim()))) continue
      const neg = /(?:不是|并非|不算|别按|不要按|别设为|不要设为|别当成|不要|非)\s*$/.test(before) && !before.endsWith('不是说')
      const tgt = /(?:都是|全是|一律是|一律按|都按|全按|均按|统一按|改为|改成|换成|修改为|修改成|定为|记为|设为|算作|归为|视为|其实是|应该是|本来是)\s*(?:按|为|成)?\s*$/.test(before)
      found.push({ cat: PROPOSAL_EVAC.has(term) ? '__EVAC__' : PROPOSAL_ALIASES[term], neg, tgt })
    }
    const pos = found.filter(x => !x.neg).map(x => x.cat)
    if (!pos.length) return null
    const tgts = found.filter(x => x.tgt && !x.neg).map(x => x.cat)
    let cat = null
    if (tgts.length) {
      if (new Set(tgts).size !== 1 || (msg.includes('还是') && new Set(pos).size > 1)) return null
      cat = tgts[0]
    } else if (new Set(pos).size === 1) {
      cat = pos[0]
    }
    if (!cat || cat === '__EVAC__') return null
    return { task_id: t.id, object_id: oid, category: cat, label: anchor.object.label || '' }
  }
  function applyFor(t, anchor, message) {
    if (!t || !isS4(t) || !anchor) return null
    const msg = String(message || '').trim()
    if (!msg || /[？?]$/.test(msg)) return null
    const viewerUid = state.curViewer?.uid || 'U001'
    const scope = PROPOSAL_CUES.some(w => msg.includes(w)) ? 'similar' : 'single'
    const c = proposalFor(t, anchor, msg) || (
      anchor.object?.kind === '房间' && /改成|改为|按/.test(msg)
        ? (() => {
            const term = Object.keys(PROPOSAL_ALIASES).sort((a, b) => b.length - a.length).find(k => msg.includes(k))
            return term ? { task_id: t.id, object_id: anchor.object.object_id, category: PROPOSAL_ALIASES[term], label: anchor.object.label || '' } : null
          })()
        : null
    )
    if (!c && /已解决/.test(msg)) {
      const oid = anchor.object?.object_id || 'room-unk'
      t.chgN = (t.chgN || 0) + 1
      const st = addVersion(t, {}); st.kind = `按评论处理（第 ${t.chgN} 次）`
      const rk = `R8|${oid}|1`
      t.feedback = t.feedback || {}
      t.feedback[rk] = { value: 'resolved', note: '按评论标记已解决', at: Date.now() / 1000, source: 'comment' }
      const chId = `chg_${String(++chgSeq).padStart(4, '0')}`
      const item = { action: 'resolve', scope: 'single', object_id: oid, rule_id: 'R8', label: anchor.object?.label || oid, before: '需核对（未标记处理状态）', after: '已解决', count: 1, text: `R8 · ${anchor.object?.label || oid}：需核对 → 已解决` }
      const rec = { change_id: chId, task_id: t.id, version: st.version, version_kind: st.kind, status: 'applied', actor: viewerUid, items: [item], rule_ids: [], resolve_key: rk, undo_allowed: true }
      commentChanges.set(chId, rec)
      st4.changes.push(rec)
      return { answer: `已按你的要求处理：\n- ${item.text}`, applied_change: { change_id: chId, task_id: t.id, version: st.version, version_kind: st.kind, status: 'applied', actor: viewerUid, items: [item], undo_allowed: true } }
    }
    if (!c) return null
    const kind = c.kind || 'room'
    const cand = candidate(t, { object_id: c.object_id, category: c.category, ...(kind === 'waive' ? { kind: 'waive', rule_id: c.rule_id || 'R14', text: c.text } : kind === 'door' ? { kind: 'door', door_object_id: c.object_id } : {}), scope: inProject(t) ? 'project' : 'series' })
    if (cand.status) return null
    const rule = newRule(cand, t)
    t.chgN = (t.chgN || 0) + 1
    const st = addVersion(t, {}); st.kind = `按评论处理（第 ${t.chgN} 次）`; t.s4from = t.s4from ?? st.version
    const chId = `chg_${String(++chgSeq).padStart(4, '0')}`
    const action = kind === 'waive' ? 'waive' : kind === 'door' ? 'door_sides' : 'room_category'
    const cnt = scope === 'similar' ? (kind === 'room' ? 2 : 1) : 1
    const scopeNote = scope === 'similar' ? `（同类共 ${cnt} 处，含这一处）` : ''
    const beforeTxt = kind === 'waive' ? (cand.failCount > 0 ? '问题' : '需核对') : (c.label || '未识别')
    const afterTxt = kind === 'waive' ? '未发现问题' : c.category
    const text = `${c.label || c.object_id}：${beforeTxt} → ${afterTxt}${scopeNote}`
    const item = { action, scope, object_id: c.object_id, rule_id: rule.rule_id, label: c.label || c.object_id, before: beforeTxt, after: afterTxt, count: cnt, text }
    const rec = { change_id: chId, task_id: t.id, version: st.version, version_kind: st.kind, status: 'applied', actor: viewerUid, items: [item], rule_ids: [rule.rule_id], undo_allowed: true }
    commentChanges.set(chId, rec)
    st4.changes.push(rec)
    return { answer: `已按你的要求处理：\n- ${text}`, applied_change: { change_id: chId, task_id: t.id, version: st.version, version_kind: st.kind, status: 'applied', actor: viewerUid, items: [item], undo_allowed: true } }
  }
  const taskExtras = t => (isS4(t) && rules.size > 0 ? { in_project: inProject(t) } : {})

  return { routes, decorateResult, decorateLayout, decorateComments, onConfirm, onSkip, seed, reset, st4, rules, proposalFor, applyFor, taskExtras, hooks }
}
