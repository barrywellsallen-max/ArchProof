// 阶段 7 任务 ③（我的规则前端）的模拟后端：按 docs/图纸自查接口说明.md 第 19 节与 S8* 画板实现。
// 默认空状态（rules = []），不改变任何既有接口与既有 e2e 的返回。
// 控制接口：POST /__mock/my-rules { rules?, projectRules?, taskMyRules?, expiredTasks? }；GET /__mock/my-rules 查调用日志。

const clone = o => JSON.parse(JSON.stringify(o))

const CATALOG = {
  room: { area_m2: ['m²', 'R8'], short_side_m: ['m', 'R9'] },
  door: { width_mm: ['mm', 'R4'] },
  unit: { unit_area_m2: ['m²', 'R10'], has_category: ['个', 'R10'] },
  floor: { storey_height_m: ['m', 'R1'] },
  stair: { flight_width_m: ['m', 'R6'], tread_mm: ['mm', 'R5'], riser_mm: ['mm', 'R5'] },
}

const PLAN_CATEGORIES = [
  '卧室', '起居室/客厅', '餐厅', '厨房', '卫生间', '阳台',
  '楼梯间', '电梯井', '电梯前室', '公共走道', '套内过道',
  '储物间', '衣帽间', '设备/管井', '庭院/室外', '其他',
]

const CLAUSE_DB = {
  'GB 55038|4.2.2': {
    text: '公共楼梯踏步宽度不应小于0.26m，踏步高度不应大于0.175m；套内楼梯踏步宽度不应小于0.22m，踏步高度不应大于0.20m。',
    tier: 'official',
    doc_id: '',
  },
  'GB 55038|4.1.1': {
    text: '卧室使用面积不应小于5m²；卧室短边净宽不应小于1.80m。',
    tier: 'official',
    doc_id: '',
  },
  'GB 50096|5.2.1': {
    text: '1 双人卧室不应小于9m²；2 单人卧室不应小于5m²；3 兼起居的卧室不应小于12m²。',
    tier: 'official',
    doc_id: '',
  },
  'DB00/T 0000|5.1.3': {
    text: '公共楼梯踏步宽度不应小于0.28m，踏步高度不应大于0.170m。',
    tier: 'personal',
    doc_id: 'doc-prov-1',
  },
}

const UNIT_FACTOR = {
  mm: ['length', 0.001], 毫米: ['length', 0.001], m: ['length', 1], 米: ['length', 1],
  'm²': ['area', 1], m2: ['area', 1], '㎡': ['area', 1], 平方米: ['area', 1], 个: ['count', 1],
}

function sourceLabelOf(rule) {
  const s = rule.source || {}
  if (s.type === '条文') return `${s.standard_code} 第 ${s.clause_id} 条`
  return '自定义要求'
}

export function createMyRules({ state, dstate, pjm, s5, taskPayload, send, readBody }) {
  const st = {
    rules: [],
    revisions: new Map(),
    projectRules: new Map(), // projectId -> Set(ruleId)
    trials: new Map(),       // ruleId -> Set(revision)
    taskResults: new Map(),  // taskId -> ResultMyRules
    expiredTasks: new Set(),
    seq: 1,
    log: { validates: 0, saves: 0, trials: [], confirms: [], rejudges: [], projectPuts: [] },
  }

  const reset = () => {
    st.rules = []
    st.revisions.clear()
    st.projectRules.clear()
    st.trials.clear()
    st.taskResults.clear()
    st.expiredTasks.clear()
    st.seq = 1
    st.log = { validates: 0, saves: 0, trials: [], confirms: [], rejudges: [], projectPuts: [] }
  }

  function validateDraft(draft) {
    const r = clone(draft || {})
    const errors = []
    const reasons = []
    const warnings = []
    const spec = CATALOG[r.object]?.[r.metric]
    if (!spec || !UNIT_FACTOR[r.unit] || UNIT_FACTOR[r.unit][0] !== UNIT_FACTOR[spec[0]][0]) {
      errors.push('图纸自查暂无该项数据，无法制定规则')
    }
    if (!r.name || !String(r.name).trim() || String(r.name).length > 120) {
      errors.push('请填写不超过 120 字的规则名称')
    }
    if (r.metric === 'has_category') {
      if (!PLAN_CATEGORIES.includes(r.value)) errors.push('图纸自查暂无该项数据，无法制定规则')
    } else if (typeof r.value !== 'number' || !Number.isFinite(r.value) || r.value <= 0) {
      errors.push('限值必须是大于零的有限数值')
    }
    const src = r.source || {}
    let text = ''
    if (src.type === '条文') {
      const code = String(src.standard_code || '').trim()
      const cid = String(src.clause_id || '').trim()
      if (!code || !cid) {
        errors.push('请填写规范编号和条文号')
      } else {
        const hit = CLAUSE_DB[`${code}|${cid}`]
        if (!hit) {
          errors.push('没有可核对的来源文字')
        } else {
          text = hit.text
          src.text = text
          src.tier = src.tier || hit.tier
          src.doc_id = hit.doc_id
          src.snapshot = 'mock-snap-' + code + '-' + cid
        }
      }
    } else if (src.type === '自定义要求') {
      text = String(src.text || '').trim()
      if (!text) errors.push('没有可核对的来源文字')
    } else {
      errors.push('来源只能是条文或自定义要求')
    }

    if (text && spec && r.metric !== 'has_category' && typeof r.value === 'number' && UNIT_FACTOR[r.unit]) {
      const norm = text.replace(/m2/g, 'm²')
      const numRe = /(\d+(?:\.\d+)?)\s*(mm|毫米|m²|㎡|平方米|m|米)/g
      const matches = []
      for (const m of norm.matchAll(numRe)) {
        const num = Number(m[1])
        const u = UNIT_FACTOR[m[2]]
        if (u && u[0] === UNIT_FACTOR[r.unit][0] && Math.abs(num * u[1] - r.value * UNIT_FACTOR[r.unit][1]) < 1e-6) {
          matches.push(m)
        }
      }
      if (!matches.length) {
        errors.push(`数值 ${r.value} 与原话 / 原文对不上（第一版不支持表格或图片中的数值）`)
      } else {
        const idx = matches[0].index
        const before = norm.slice(Math.max(0, idx - 24), idx)
        let dir = r.op
        if (/不应大于|不得大于|不大于|不应超过|不得超过|不宜大于|不宜超过/.test(before)) dir = '≤'
        else if (/不应小于|不得小于|不小于|不应低于|不得低于|不宜小于|不宜低于|不少于|至少/.test(before)) dir = '≥'
        if (dir !== r.op) {
          reasons.push('比较方向以来源文字为准改正')
          r.op = dir
        }
        let lvl = '问题'
        if (/不宜|宜/.test(before)) lvl = '建议'
        else if (/不应|应|必须|不得|严禁/.test(before)) lvl = '问题'
        else if (src.type === '自定义要求') {
          lvl = '问题'
          reasons.push("原话没有'应/宜'，按'应'处理")
        }
        if (r.level && r.level !== lvl) reasons.push('力度以来源文字为准改正')
        r.level = lvl
      }
    } else if (!r.level) {
      r.level = '问题'
    }

    r.filter = r.filter || {}
    r.when = r.when || {}
    r.uncovered = Array.isArray(r.uncovered) ? r.uncovered : []
    r.status = '待验收'
    r.global = false
    if (spec) warnings.push(`官方规则 ${spec[1]} 也在查这一项`)
    for (const ex of st.rules) {
      if (ex.object === r.object && ex.metric === r.metric) {
        warnings.push(`已有规则「${ex.name}」也在查这一项`)
      }
    }
    return { ok: errors.length === 0, errors, reasons, warnings, rule: r }
  }

  function evaluateRule(rule, taskId) {
    const rid = rule.rule_id
    const capped = rule.status !== '已验收' || (rule.uncovered && rule.uncovered.length > 0)
    const badStatus = capped ? '需核对' : (rule.level || '问题')
    const items = []
    if (rule.object === 'stair' && rule.metric === 'tread_mm') {
      items.push(
        {
          item: rule.name, status: badStatus,
          finding: `踏步宽 280 mm，小于 ${rule.value} ${rule.unit}${capped ? '；规则待验收，结论最多为需核对' : ''}`,
          brief: `踏步宽 280 mm，小于 ${rule.value} ${rule.unit}`,
          measured_value: 280, notes: ['按踏步线量取'],
          object_id: `my-${rid}-stair-1`,
          location: { view: '二层平面图', floors: [2, 3], text: '1# 楼梯 2–3 层梯段', x: 3500, y: 2200 },
          figures: [], my_rule_id: rid, my_rule_status: rule.status, source_label: sourceLabelOf(rule), clause: null,
        },
        {
          item: rule.name, status: '需核对',
          finding: '踏步宽 270 mm；标注与测量值不一致，需核对',
          brief: '踏步宽 270 mm',
          measured_value: 270, notes: [],
          object_id: `my-${rid}-stair-2`,
          location: { view: '二层平面图', floors: [1], text: '2# 楼梯首层梯段', x: 5200, y: 2600 },
          figures: [], my_rule_id: rid, my_rule_status: rule.status, source_label: sourceLabelOf(rule), clause: null,
        },
        {
          item: rule.name, status: '未发现问题',
          finding: `踏步宽 300 mm，满足要求`,
          brief: `踏步宽 300 mm`,
          measured_value: 300, notes: [],
          object_id: `my-${rid}-stair-3`,
          location: { view: '二层平面图', floors: [4], text: '其余梯段' },
          figures: [], my_rule_id: rid, my_rule_status: rule.status, source_label: sourceLabelOf(rule), clause: null,
        },
      )
    } else if (rule.object === 'room' && rule.metric === 'short_side_m') {
      items.push(
        {
          item: rule.name, status: '需核对',
          finding: '次卧非矩形，短边量法不唯一，需核对',
          brief: '次卧非矩形，短边量法不唯一',
          measured_value: 1.78, notes: [],
          object_id: `my-${rid}-room-2`,
          location: { view: '二层平面图', floors: [3], text: '3 层 U02 次卧', x: 4100, y: 3100 },
          figures: [], my_rule_id: rid, my_rule_status: rule.status, source_label: sourceLabelOf(rule), clause: null,
        },
        {
          item: rule.name, status: '未发现问题',
          finding: '卧室短边净宽 2.40 m，满足要求',
          brief: '卧室短边净宽 2.40 m',
          measured_value: 2.4, notes: [],
          object_id: `my-${rid}-room-1`,
          location: { view: '二层平面图', floors: [2], text: '2 层 U01 主卧' },
          figures: [], my_rule_id: rid, my_rule_status: rule.status, source_label: sourceLabelOf(rule), clause: null,
        },
      )
    } else {
      items.push(
        {
          item: rule.name, status: badStatus,
          finding: `${rule.name}不满足 ${rule.op} ${rule.value} ${rule.unit}`,
          brief: `${rule.name}不满足 ${rule.op} ${rule.value} ${rule.unit}`,
          measured_value: typeof rule.value === 'number' ? Number((rule.value * 0.9).toFixed(2)) : null,
          notes: [],
          object_id: `my-${rid}-obj-1`,
          location: { view: '二层平面图', floors: [2], text: '二层平面图', x: 3800, y: 2500 },
          figures: [], my_rule_id: rid, my_rule_status: rule.status, source_label: sourceLabelOf(rule), clause: null,
        },
        {
          item: rule.name, status: '未发现问题',
          finding: `${rule.name}满足要求`,
          brief: `${rule.name}满足要求`,
          measured_value: typeof rule.value === 'number' ? rule.value : true,
          notes: [],
          object_id: `my-${rid}-obj-2`,
          location: { view: '二层平面图', floors: [2], text: '二层平面图' },
          figures: [], my_rule_id: rid, my_rule_status: rule.status, source_label: sourceLabelOf(rule), clause: null,
        },
      )
    }
    const counts = { 问题: 0, 建议: 0, 需核对: 0, 未发现问题: 0 }
    for (const it of items) if (it.status in counts) counts[it.status] += 1
    return { rule_id: rid, name: rule.name, status: rule.status, source_label: sourceLabelOf(rule), items, counts, _taskId: taskId }
  }

  function activeRulesForTask(task) {
    const ses = [...state.sessions.values()].find(s => !s.deleted && s.drawingTask && dstate.tasks.get(s.drawingTask)?.series === task.series)
    const pid = ses?.projectId || null
    if (pid) {
      const ids = st.projectRules.get(pid) || new Set()
      return st.rules.filter(r => ids.has(r.rule_id) && r.status !== '已暂停')
    }
    return st.rules.filter(r => r.global && r.status !== '已暂停')
  }

  function buildTaskMyRules(task) {
    const active = activeRulesForTask(task)
    if (!active.length) return null
    const evals = active.map(r => {
      const e = evaluateRule(r, task.id)
      delete e._taskId
      return e
    })
    const counts = { 问题: 0, 建议: 0, 需核对: 0, 未发现问题: 0 }
    let seq = 0
    for (const e of evals) {
      for (const k of Object.keys(counts)) counts[k] += e.counts[k] || 0
      for (const it of e.items) {
        if (it.status === '未发现问题') continue
        it.code = `M-${String(++seq).padStart(2, '0')}`
        it.anno = { code: it.code, group: it.code, brief: it.brief, notes: it.notes,
          line1: `我的规则｜${it.status}｜${it.brief}｜${it.source_label}`,
          line2: it.finding, line2_template: it.finding, line2_source: '模板' }
      }
    }
    return { rules: evals, counts }
  }

  const seed = b => {
    if (Array.isArray(b.rules)) {
      st.rules = b.rules.map(r => {
        const rid = r.rule_id || `mr-${st.seq++}`
        st.revisions.set(rid, 1)
        if (r.trialed) {
          st.trials.set(rid, new Set([1]))
        }
        const { trialed: _t, ...rest } = r
        return {
          rule_id: rid,
          name: '未命名规则',
          object: 'stair',
          filter: {},
          metric: 'tread_mm',
          op: '≥',
          value: 300,
          unit: 'mm',
          when: {},
          uncovered: [],
          level: '问题',
          source: { type: '自定义要求', text: '楼梯踏步宽度不得小于300mm' },
          status: '待验收',
          global: false,
          ...rest,
        }
      })
    }
    if (b.projectRules && typeof b.projectRules === 'object') {
      for (const [pid, ids] of Object.entries(b.projectRules)) {
        st.projectRules.set(pid, new Set(ids))
      }
    }
    if (b.taskMyRules && typeof b.taskMyRules === 'object') {
      for (const [tid, val] of Object.entries(b.taskMyRules)) {
        if (val === null) st.taskResults.delete(tid)
        else if (val === 'auto') {
          const t = dstate.tasks.get(tid)
          if (t) {
            const built = buildTaskMyRules(t)
            if (built) st.taskResults.set(tid, built)
          }
        } else {
          st.taskResults.set(tid, clone(val))
        }
      }
    }
    if (Array.isArray(b.expiredTasks)) {
      for (const tid of b.expiredTasks) st.expiredTasks.add(tid)
    }
    return { ok: true, rules: clone(st.rules) }
  }

  const decorateResult = (t, own) => {
    const res = st.taskResults.get(t.id)
    if (res) own.my_rules = clone(res)
  }

  /** 评论轮次带 my_rule 回复卡片（任务 ② 产出形状的模拟）：只在图纸评论且命中线索词时触发，不影响其他评论用例。 */
  const decorateCommentChat = (fx, msg, anchor, taskId) => {
    if (!anchor || !msg) return
    if (!/(记录为我的规则|做成规则|加一条规则)/.test(msg)) return
    if (/窗地比|采光|日照|保温|材料/.test(msg)) {
      fx.answer = '图纸自查暂无该项数据，无法制定规则'
      fx.answer_mode = 'DRAWING'
      fx.structured = { kind: 'drawing', text: fx.answer }
      fx.my_rule = { result: 'unsupported', message: '图纸自查暂无该项数据，无法制定规则' }
      return
    }
    const linked = /GB 55038.*4\.2\.2/.test(msg)
    const existing = st.rules.find(r => r.name === '楼梯踏步宽度' && (r.source.type === '条文') === linked)
    let rule = existing
    if (!rule) {
      const rid = `mr-cm-${st.seq++}`
      rule = {
        rule_id: rid,
        name: '楼梯踏步宽度',
        object: 'stair',
        filter: {},
        metric: 'tread_mm',
        op: '≥',
        value: linked ? 260 : 300,
        unit: 'mm',
        when: {},
        uncovered: [],
        level: '问题',
        source: linked
          ? { type: '条文', standard_code: 'GB 55038', clause_id: '4.2.2', text: '公共楼梯踏步宽度不应小于0.26m。' }
          : { type: '自定义要求', text: msg },
        status: '待验收',
        global: false,
      }
      st.rules.push(rule)
      st.revisions.set(rid, 1)
      // 若图纸在项目里自动勾选
      const ses = [...state.sessions.values()].find(s => !s.deleted && s.drawingTask === taskId)
      if (ses?.projectId) {
        const set = st.projectRules.get(ses.projectId) || new Set()
        set.add(rid)
        st.projectRules.set(ses.projectId, set)
      }
    }
    fx.answer = '已收录到「我的规则」'
    fx.answer_mode = 'DRAWING'
    fx.structured = { kind: 'drawing', text: fx.answer }
    fx.my_rule = {
      result: 'saved',
      rule_id: rule.rule_id,
      name: rule.name,
      status: rule.status,
      source_label: sourceLabelOf(rule),
      summary: `踏步宽 ≥ ${rule.value} mm · 不满足时为「问题」`,
      trial: { counts: { 满足: 10, 需核对: 2, 读不出: 0, 问题: 0, 建议: 0 } },
      message: '官方规则 R5 也在查这一项',
    }
    if (linked) {
      const hint = '这条条文只适用于公共楼梯，建议在适用条件里把楼梯类型选为"公共"'
      fx.my_rule.scope_warnings = [hint]
      fx.my_rule.message += `\n${hint}`
    }
  }

  const routes = async (req, res, p) => {
    if (!p.startsWith('/api/my-rules')) return null

    if (p === '/api/my-rules' && req.method === 'GET') {
      return send(res, 200, { rules: clone(st.rules) })
    }
    if (p === '/api/my-rules/catalog' && req.method === 'GET') {
      return send(res, 200, { objects: clone(CATALOG), categories: [...PLAN_CATEGORIES] })
    }
    if (p === '/api/my-rules/validate' && req.method === 'POST') {
      st.log.validates += 1
      const b = await readBody(req)
      return send(res, 200, validateDraft(b))
    }
    if (p === '/api/my-rules' && req.method === 'POST') {
      st.log.saves += 1
      const b = await readBody(req)
      const checked = validateDraft(b)
      if (!checked.ok) return send(res, 422, { code: 'invalid_rule', detail: checked.errors.join('；') })
      const rid = `mr-${st.seq++}`
      const saved = { ...checked.rule, rule_id: rid }
      st.rules.push(saved)
      st.revisions.set(rid, 1)
      return send(res, 200, { ...checked, rule: clone(saved) })
    }

    const pm = p.match(/^\/api\/my-rules\/projects\/([^/]+)$/)
    if (pm) {
      const pid = decodeURIComponent(pm[1])
      const viewerUid = state.curViewer?.uid || 'U001'
      const proj = pjm.st.map.get(pid)
      if (!proj || proj.deleted) return send(res, 404, { code: 'project_not_found', detail: '项目不存在' })
      const isOwner = s5.isShared(pid) ? s5.isProjectOwner(pid, viewerUid) : true
      if (!isOwner) {
        return send(res, 403, { code: 'owner_only', detail: '只有项目所有者能管理我的规则' })
      }
      if (req.method === 'GET') {
        const ids = [...(st.projectRules.get(pid) || [])].sort()
        return send(res, 200, { rule_ids: ids, rules: clone(st.rules) })
      }
      if (req.method === 'PUT') {
        const b = await readBody(req)
        const list = b.rule_ids
        if (!Array.isArray(list)) return send(res, 422, { code: 'invalid_rules', detail: '规则编号应为列表' })
        for (const id of list) {
          if (!st.rules.some(r => r.rule_id === id)) return send(res, 403, { code: 'owner_only', detail: '只能勾选所有者自己的规则' })
        }
        st.projectRules.set(pid, new Set(list))
        st.log.projectPuts.push({ project_id: pid, rule_ids: [...list] })
        return send(res, 200, { rule_ids: [...new Set(list)].sort(), rules: clone(st.rules) })
      }
    }

    const rj = p.match(/^\/api\/my-rules\/tasks\/([^/]+)\/rejudge$/)
    if (rj && req.method === 'POST') {
      const tid = decodeURIComponent(rj[1])
      const t = dstate.tasks.get(tid)
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这份自己的图纸' })
      if (t.status !== 'done') return send(res, 409, { code: 'not_done', detail: '图纸检查尚未完成' })
      if (t.expired || t.filesExpired || st.expiredTasks.has(tid)) {
        return send(res, 409, { code: 'analysis_expired', detail: '读图数据已过期，请重新上传后试跑' })
      }
      const built = buildTaskMyRules(t)
      if (built) st.taskResults.set(tid, built)
      else st.taskResults.delete(tid)
      st.log.rejudges.push({ task_id: tid, active_count: built ? built.rules.length : 0 })
      return send(res, 200, taskPayload(t, t.latest, true).result)
    }

    const tr = p.match(/^\/api\/my-rules\/([^/]+)\/trial$/)
    if (tr && req.method === 'POST') {
      const rid = decodeURIComponent(tr[1])
      const rule = st.rules.find(r => r.rule_id === rid)
      if (!rule) return send(res, 404, { code: 'rule_not_found', detail: '没有这条规则' })
      const b = await readBody(req)
      const tid = b.task_id
      const t = dstate.tasks.get(tid)
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这份自己的图纸' })
      if (t.status !== 'done') return send(res, 409, { code: 'not_done', detail: '图纸检查尚未完成' })
      if (t.expired || t.filesExpired || st.expiredTasks.has(tid) || (!state.config.local && Date.now() / 1000 - t.created >= 86400)) {
        return send(res, 409, { code: 'analysis_expired', detail: '读图数据已过期，请重新上传后试跑' })
      }
      const rev = st.revisions.get(rid) || 1
      const set = st.trials.get(rid) || new Set()
      set.add(rev)
      st.trials.set(rid, set)
      const evalRes = evaluateRule(rule, tid)
      delete evalRes._taskId
      st.log.trials.push({ rule_id: rid, task_id: tid })
      return send(res, 200, evalRes)
    }

    const act = p.match(/^\/api\/my-rules\/([^/]+)\/(pause|resume|global|confirm)$/)
    if (act && req.method === 'POST') {
      const rid = decodeURIComponent(act[1])
      const op = act[2]
      const rule = st.rules.find(r => r.rule_id === rid)
      if (!rule) return send(res, 404, { code: 'rule_not_found', detail: '没有这条规则' })
      const b = await readBody(req)
      if (op === 'pause') {
        if (rule.status !== '已暂停') { rule.resume_status = rule.status; rule.status = '已暂停' }
      } else if (op === 'resume') {
        if (rule.pause_reason) return send(res, 409, { code: 'source_changed', detail: rule.pause_reason })
        rule.status = rule.resume_status || '待验收'
        delete rule.resume_status
      } else if (op === 'global') {
        if (typeof b.value !== 'boolean') return send(res, 422, { code: 'invalid_global', detail: '全局开关必须是布尔值' })
        rule.global = b.value
      } else if (op === 'confirm') {
        const rev = st.revisions.get(rid) || 1
        if (!(st.trials.get(rid)?.has(rev))) {
          return send(res, 409, { code: 'trial_required', detail: '请先在自己的图纸上试跑当前规则' })
        }
        if (rule.pause_reason) return send(res, 409, { code: 'source_changed', detail: rule.pause_reason })
        rule.status = '已验收'
        st.log.confirms.push({ rule_id: rid })
      }
      return send(res, 200, clone(rule))
    }

    const single = p.match(/^\/api\/my-rules\/([^/]+)$/)
    if (single) {
      const rid = decodeURIComponent(single[1])
      const idx = st.rules.findIndex(r => r.rule_id === rid)
      if (idx < 0) return send(res, 404, { code: 'rule_not_found', detail: '没有这条规则' })
      if (req.method === 'GET') return send(res, 200, clone(st.rules[idx]))
      if (req.method === 'DELETE') {
        st.rules.splice(idx, 1)
        for (const set of st.projectRules.values()) set.delete(rid)
        st.trials.delete(rid)
        return send(res, 200, { ok: true })
      }
      if (req.method === 'PUT') {
        const b = await readBody(req)
        const checked = validateDraft(b)
        if (!checked.ok) return send(res, 422, { code: 'invalid_rule', detail: checked.errors.join('；') })
        const old = st.rules[idx]
        const critical = ['object', 'metric', 'op', 'value', 'unit', 'filter', 'when', 'uncovered', 'source', 'level']
        const changed = critical.some(k => JSON.stringify(old[k]) !== JSON.stringify(checked.rule[k]))
        const updated = { ...checked.rule, rule_id: rid, global: old.global }
        if (!changed) {
          updated.status = old.status
          if (old.pause_reason) updated.pause_reason = old.pause_reason
          if (old.resume_status) updated.resume_status = old.resume_status
        } else {
          st.revisions.set(rid, (st.revisions.get(rid) || 1) + 1)
        }
        st.rules[idx] = updated
        return send(res, 200, { ...checked, rule: clone(updated) })
      }
    }

    return send(res, 404, { code: 'not_found', detail: '接口不存在' })
  }

  return { st, reset, seed, routes, decorateResult, decorateCommentChat }
}
