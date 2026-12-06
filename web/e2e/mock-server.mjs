// 模拟后端：界面开发与端到端测试用，不调用任何模型。
// 用 agent_smoke_20261020_1556.json 里的真实接口返回（经 scripts/make_ui_fixtures.py 补上第 5 步新增字段）作为回答；
// 条文附图直接读 retrieval_migration/v2/规范库/ 下的真实截图。
// 启动：node e2e/mock-server.mjs   （默认端口 8765；Vite 开发服务器用 API_TARGET=http://127.0.0.1:8765 转发到这里）
// 控制接口（仅测试用）：POST /__mock/config {stageDelayMs, hold, queue, limit}、POST /__mock/release、POST /__mock/reset、GET /__mock/state
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createLibrary } from './mock-library.mjs'
import { createProjects } from './mock-projects.mjs'
import { createStage3 } from './mock-stage3.mjs'
import { createStage4 } from './mock-stage4.mjs'
import { createStage5 } from './mock-stage5.mjs'
import { createStage6 } from './mock-stage6.mjs'
import { createMyRules } from './mock-my-rules.mjs'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '../..')
const PORT = Number(process.env.MOCK_PORT || 8765)
const smoke = JSON.parse(fs.readFileSync(path.join(here, 'fixtures/smoke.json'), 'utf-8'))
// 私有仓库读 retrieval_migration/v2/规范库/ 下的真实清单与截图；公开副本没有该目录，改读 fixtures/regulations/ 里的虚构清单与占位附图
const PRIVATE_FIG_DIR = path.join(root, 'retrieval_migration/v2/规范库')
const FIG_DIR = fs.existsSync(PRIVATE_FIG_DIR) ? PRIVATE_FIG_DIR : path.join(here, 'fixtures/regulations')
const catalog = JSON.parse(fs.readFileSync(path.join(FIG_DIR, '规范清单.json'), 'utf-8'))

const CODE = { ok: 'TEST-0001', disabled: 'DEAD-0000' }
const PRESET_SECQS = [
  '你第一份工作所在的设计院叫什么？',
  '你本科毕业设计的题目是什么？',
  '你小学班主任的姓氏是什么？',
]
const clone = o => JSON.parse(JSON.stringify(o))
const R = i => clone(smoke[i].response)

const state = { tokens: new Map(), users: new Map(), userSeq: 2, used: 0, limit: 50, turn: 100, feedback: [], projects: {}, holdWaiters: [], config: {}, sessions: new Map(), resolutionLog: [], reqs: new Map(), cancels: [] }
function resetUsers() {
  state.users = new Map([
    ['lin_arch', { uid: 'U001', username: 'lin_arch', password: 'lin-arch-2026', secq: PRESET_SECQS[0], secq_answer: '华东院', must_change: false, disabled: false }],
    ['temp_arch', { uid: 'U002', username: 'temp_arch', password: 'TEMP23456789', secq: null, secq_answer: null, must_change: true, disabled: false }],
  ])
  state.userSeq = 2
}
function emptyRegBuild() {
  return {
    boot_id: 'boot-1',
    status: 'idle',
    phase: 'idle',
    batch_id: '',
    files: [],
    started_at: null,
    finished_at: null,
    elapsed_s: 0,
    total: 0,
    current: 0,
    current_book: null,
    identified: [],
    catalog_total: 13,
    missing_books: [],
    books: [],
    reports: [],
    logs: [],
    error: '',
    can_auto_restart: true,
    restarting: false,
    mode: 'success',
    failError: '',
    polls: 0,
    restartPolls: 0,
  }
}
function emptyUpdate() {
  return {
    boot_id: 'upd-boot-1',
    runtime: 'release',
    checkMode: 'update', // 'update' | 'latest' | 'fail' | 'unknown'
    latestVersion: '0.1.1',
    tagName: 'v0.1.1',
    publishedAt: '2026-12-03T10:00:00Z',
    releaseNotes: '修复若干问题，提升稳定性。\n\nSHA-256：' + 'a'.repeat(64),
    startMode: 'success', // 'success' | 'fail' | 'hold' | 'rollback'
    failError: '',
    status: 'idle',
    phase: 'idle',
    target_version: '',
    downloaded_bytes: 0,
    total_bytes: 10 * 1024 * 1024,
    percent: 0,
    message: '',
    error: '',
    last_result: null,
    leftover_warning: '',
    polls: 0,
    restartPolls: 0,
    checkCalls: 0,
  }
}
function resetState() {
  Object.assign(state, { localSettings: {}, regbuild: emptyRegBuild(), update: emptyUpdate(), used: 0, limit: 50, turn: 100, feedback: [], projects: {}, holdWaiters: [], config: { stageDelayMs: 120, hold: false, queue: false, version: '0.1.0' }, sessions: new Map(), resolutionLog: [], reqs: new Map(), cancels: [] })
  resetUsers()
}
resetState()

const quota = () => state.config.local ? { daily_limit: null, used_today: state.used, remaining: null, reset_at: null } : ({ daily_limit: state.limit, used_today: state.used, remaining: Math.max(0, state.limit - state.used), reset_at: '2026-10-21T00:00:00+08:00' })

// ---------- 回答夹具 ----------
function pending() {   // 状态 f：待验证
  const r = R(1)
  r.answer_mode = 'LIMITED'
  r.structured.points[0].pending = ['待验证：部分依据未通过校对']
  r.structured.points[1].pending = ['待验证：要点中的数值未见于条文的非表格文字，请对照附图核对']
  return r
}
function fallback() {  // 状态 h：超出收录范围
  const r = R(1)
  Object.assign(r, { answer_mode: 'FALLBACK', citations: [], route: 'DIRECT_RETRIEVAL', answer: '【回答】\n\n当前检索到的规范 Evidence 不足以支持对该问题作出可靠结论，暂无法给出确定性的规范回答。' })
  r.structured = { kind: 'qa', prefix: '', points: [], folded_count: 0, plain: '当前检索到的规范 Evidence 不足以支持对该问题作出可靠结论，暂无法给出确定性的规范回答。',
    unconfirmed: { missing: [], failed: [], limited_note: false }, reasons: [], error: false }
  return r
}
function clauseMissing() {
  const r = R(9)
  r.answer_mode = 'NOT_FOUND'
  r.clause = { ...r.clause, status: '规范未收录', message: '没有找到规范“GB 99999”', text: '', replacements: [], figures: [], figure_urls: [], related_appendices: [], deprecation: { deprecated: false, scope: '', basis: '', date: '', note: '' } }
  return r
}
function tableClause() {   // 含表格的现行条文：要点写"具体数值见表X（见附图）"，引用卡片附原表截图
  const r = R(12)
  const c7 = r.citations.find(c => c.citation_id === 'c7')
  r.structured.points = r.structured.points.slice(0, 2).map((p, i) => i === 1 ? { ...p, text: '电子信息设备的供电方式具体数值见表8.1.7（见附图）。', cites: ['c7'] } : p)
  r.citations = [r.citations[0], c7]
  r.folded_groups = []; r.folded_items = []; r.structured.folded_count = 0; r.deprecation_notices = []
  return r
}
function fallbackSearch() {   // regulation_qa 出错后改用 search_clauses：顶部固定提示 + 条文列表
  const r = R(10)
  Object.assign(r, { notice: '完整回答暂时无法生成，以下是检索到的相关条文原文，未作结论，可稍后重试', fallback_from: 'regulation_qa', fallback_error: '超时' })
  r.answer = r.notice + '\n\n' + r.answer
  return r
}
function errorResult() {
  const r = fallback()
  r.structured.error = true
  r.structured.plain = '本次规范检索超出时间上限，暂无法给出确定性的规范回答，请稍后重试。'
  return r
}

function projectFailed() {   // 项目信息提取失败（GLM 429）：不记录项目信息，提示用户再说一次
  const r = R(11)
  Object.assign(r, { project_info: {}, project_updates: [], project_notice: '项目信息暂未记录成功，请再说一次' })
  r.answer = r.project_notice + '\n\n' + r.answer
  return r
}

function reverseClause() {   // 现行条文直查反向废止提示（kind = "reverse"）
  const r = R(9)
  r.answer_mode = 'GET_CLAUSE'
  r.clause = {
    status: '找到',
    message: '',
    standard_name: '住宅项目规范',
    standard_code: 'GB 55038-2025',
    standard_status: '现行有效',
    clause_id: '4.2.2',
    record_id: 'D11.C.4.2.2',
    text: '4.2.2 住宅建筑的公共楼梯设计应符合下列规定：……',
    page: '12',
    page_note: '',
    mandatory: '全部条文强制',
    deprecation: { deprecated: false, scope: '', basis: '', date: '', note: '' },
    replacements: [],
    replacement_note: '',
    figures: [],
    figure_urls: [],
    figure_info: [],
    related_appendices: [],
    tier: 'official',
    doc_id: '',
    tier_labels: [],
    deprecation_notices: [{
      kind: 'reverse',
      standard_code: 'GB 50096-2011',
      standard_name: '住宅设计规范',
      clause_ids: ['6.3.1'],
      scope: '全条',
      basis: 'GB 55038-2025',
      date: '2025-05-01',
      replacements: [{ standard_code: 'GB 55038-2025', standard_name: '住宅项目规范', clause_id: '4.2.2' }],
      no_direct_match: false,
      figures: [],
      replacement_figures: [],
      text: '原《住宅设计规范》GB 50096-2011 第 6.3.1 条已废止（依据 GB 55038-2025，自 2025-05-01 起），现由 GB 55038-2025 第 4.2.2 条替代。',
    }],
  }
  return r
}

function reverseQa() {   // 规范问答反向废止提示（kind = "reverse"）
  const r = R(1)
  r.deprecation_notices = [{
    kind: 'reverse',
    standard_code: 'GB 50096-2011',
    standard_name: '住宅设计规范',
    clause_ids: ['6.3.1'],
    scope: '全条',
    basis: 'GB 55038-2025',
    date: '2025-05-01',
    replacements: [{ standard_code: 'GB 55038-2025', standard_name: '住宅项目规范', clause_id: '4.2.2' }],
    no_direct_match: false,
    figures: [],
    replacement_figures: [],
    text: '原《住宅设计规范》GB 50096-2011 第 6.3.1 条已废止（依据 GB 55038-2025，自 2025-05-01 起），现由 GB 55038-2025 第 4.2.2 条替代。',
  }]
  return r
}

function pick(msg) {
  const m = msg.trim()
  if (m === '反向提示直查') return reverseClause()
  if (m === '反向提示问答') return reverseQa()
  if (m === '本地缺少替代规范') {
    const r = R(9)
    r.clause.replacements = [{ standard_code: 'GB 90003-2099', standard_name: '虚构丙规范', clause_id: '5.2.2', text: '',
      unavailable_note: '本地规范库未包含《虚构丙规范》（GB 90003-2099），原文请查阅该规范' }]
    return r
  }
  if (/^自建校验/.test(m)) {
    const r = R(m.includes('直查') ? 9 : m.includes('列表') ? 10 : 1)
    const note = '本条文字由机器识别，未逐字校对'
    if (r.clause) {
      if (m.includes('文字')) r.clause.verification_note = note
      else r.clause.verification_warning = '本条识别结果与校对版的数值或用词不一致，请对照 PDF 第 7 页核对'
    } else if (r.search) r.search.results.forEach(x => { x.verification_note = note })
    else r.citations.forEach(c => { c.verification_note = note })
    r.library_notice = '当前为示例规范库，只含《建筑设计防火规范》第 1–3 章，完整使用请按 regulations/README.md 生成规范库'
    return r
  }
  if (m === '本地缺本') {
    const r = clauseMissing()
    r.clause.status = '本地规范缺失'
    r.clause.message = '本地规范库未包含《虚构丙规范》（GB 90003-2099）：未提供该规范的 PDF，生成方法见 regulations/README.md'
    return r
  }
  if (/^__error__/.test(m)) return { error: true }
  if (/项目信息失败/.test(m)) return projectFailed()
  if (/降级/.test(m)) return fallbackSearch()
  if (/待验证/.test(m)) return pending()
  if (/超出范围|桥梁|隧道/.test(m)) return fallback()
  if (/未收录规范/.test(m)) return clauseMissing()
  if (/表格条文|供电方式/.test(m)) return tableClause()
  if (/防火间距/.test(m)) return R(13)
  if (/数据中心|供配电/.test(m)) return R(12)
  if (/列出|有哪些条文/.test(m)) return R(10)
  if (/GB\s*50096.*6\.3\.2|查一下|直查/.test(m)) return R(9)
  if (/你好|你是谁/.test(m)) return R(11)
  if (/改成\s*9\s*层/.test(m)) return R(7)
  if (/18\s*层住宅$|我在做/.test(m)) return R(4)
  if (/建筑防火有哪些要求/.test(m)) return R(2)
  if (/^(消防电梯前室|消防电梯)$/.test(m)) return R(1)
  if (/前室/.test(m)) return R(0)
  if (/安全疏散|^7[\s.]|基本规定|^\d+(\.\d+)?\s/.test(m)) return R(3)
  if (/楼梯/.test(m)) return R(state.sawProject ? 6 : 8)
  if (/电梯/.test(m)) return R(5)
  return R(1)
}

// ---------- 图纸自查（第 6 步）：按 docs/图纸自查接口示例/ 的真实返回模拟 ----------
// 用文件名选场景：含"格式不支持"/"读取不全"/"S1"（导出不完整）/"无问题"/"失败"/"超时"；其余是 D2（30 层，有 1 条问题的规则、35 项问题）。
// 含"过大"返回 413（示例 31）。每次 GET 推进一步：排队 → 处理中 → 完成（/__mock/config {drawingPolls, drawingHold} 可调整）。
const EXD = path.join(root, 'docs/图纸自查接口示例')
// 公开副本不分发真实图纸结果；缺少示例时仅提供固定缺数据响应。
const ex = f => fs.existsSync(path.join(EXD, f))
  ? JSON.parse(fs.readFileSync(path.join(EXD, f), 'utf-8'))
  : { versions: [], error: 'example_unavailable', message: '没有示例数据' }
const EX = {
  rules: ex('01_规则列表_GET_rules.json'), queued: ex('04_排队_GET_check.json'), running: ex('03_处理中_GET_check.json'), failed: ex('05_处理失败_GET_check.json'),
  d2: ex('10_完成_四档齐全_D2.json'), s1: ex('11_完成_导出不完整_S1.json'), unsupported: ex('12_完成_格式不支持.json'), partial: ex('13_完成_读取不全.json'),
  figExpired: ex('36_定位图_已过期_410.json'), limit: ex('30_额度用完_429.json'), notFound: ex('34_任务不存在_404.json'), expired: ex('35_重新检查_已过期_410.json'),
  nonResidential: ex('32_非住宅_422.json'), notDwg: ex('33_不是DWG_415.json'),
}
const HAS_DRAWING_RESULT = fs.existsSync(path.join(EXD, '10_完成_四档齐全_D2.json'))
const DRAW_LIMIT = 5
const DRAW_TTL = 24 * 3600

const dstate = { tasks: new Map(), seq: 0, opens: [], figs: [], plans: [] }
function resetDrawing() { s4.reset(); dstate.tasks.clear(); dstate.seq = 0; dstate.opens = []; dstate.figs = []; dstate.plans = []; state.rechecks = []; s3.st3.confirms.length = 0; s3.st3.skips.length = 0; s3.st3.tileReqs.length = 0 }

function scenarioOf(name) {
  if (/格式不支持/.test(name)) return 'unsupported'
  if (/读取不全/.test(name)) return 'partial'
  if (/S1|导出不完整/.test(name)) return 's1'
  if (/无问题/.test(name)) return 'clean'
  if (/失败/.test(name)) return 'failed'
  if (/超时/.test(name)) return 'timeout'
  return 'd2'
}
const nowS = () => Date.now() / 1000
const DEV_PRIVACY = '图纸保存在本服务器，开发测试版本：图纸暂不自动删除，可随时与助手核对识别信息并重新检查；检查结果暂不自动删除，供上传修改后的图纸时逐条对比'
const drawQuota = () => {
  if (state.config.drawingDev || state.config.local) return { daily_limit: 0, unlimited: true, used_today: 0, pending: 0, remaining: 9999, reset_at: '2026-10-22T00:00:00+08:00' }     // V0.5.1 开发期：额度关闭
  const limit = state.config.drawingLimit ?? DRAW_LIMIT
  const ts = [...dstate.tasks.values()].filter(t => t.owner === 'me' && !t.expired)
  const used = ts.filter(t => t.status === 'done' && t.counted).length
  const pend = ts.filter(t => t.status === 'queued' || t.status === 'running').length
  return { daily_limit: limit, used_today: used, pending: pend, remaining: Math.max(0, limit - used - pend), reset_at: '2026-10-22T00:00:00+08:00' }
}

function cleanResult(r) {     // "无问题"场景：D2 去掉问题与建议的项（问题清单为空）
  r.issues = []
  r.summary = { 问题: 0, 需核对: 6, 建议: 0, 未发现问题: 3 }
  r.issue_counts = { ...r.issue_counts, 问题: 0, 建议: 0 }
  r.issue_counts_merged = { ...r.issue_counts_merged, 问题: 0, 建议: 0 }
  r.overall = '需核对'
  Object.assign(r.building_info, { building_height_m: 88.55, building_height_source: '由标高推算（屋面 88.1 m − 室外地坪 -0.45 m）' })
  for (const rule of r.rules) {
    if (rule.id === 'R1') { rule.status = '未发现问题'; rule.items.forEach(i => { i.status = '未发现问题'; delete i.figures; i.finding = i.finding.replace(/，低于 3.00 m/, '') }); rule.counts = { ...rule.counts, 问题: 0, 未发现问题: rule.items.length } }
    if (['R4', 'R8', 'R11'].includes(rule.id)) { rule.items.forEach(i => { if (i.status === '建议') { i.status = '未发现问题'; delete i.figures } }); rule.counts = { ...rule.counts, 建议: 0, 未发现问题: (rule.counts.未发现问题 || 0) + (rule.counts.建议 || 0) } }
    if (rule.id === 'R11' && rule.status === '建议') rule.status = '未发现问题'
    // 其余规则的问题、建议也改为未发现问题（批注与问题清单由检查项生成，须与 issues = [] 一致）
    for (const i of rule.items) if (i.status === '问题' || i.status === '建议') { i.status = '未发现问题'; delete i.figures }
  }
  return r
}

function newTask(owner, name, premise, o = {}) {
  const id = o.id || ('t' + (++dstate.seq).toString(16).padStart(3, '0') + Math.random().toString(16).slice(2, 10))
  const sc = scenarioOf(name)
  const t = { id, owner, name, scenario: sc, premise, created: o.created ?? nowS(), status: o.status || 'queued', polls: 0, latest: o.recheck ? 1 : 0, vstates: o.recheck ? [{ heights: { 2: 3.0 }, elevs: {}, door: true, version: 1 }] : [],
    counted: !['s1', 'unsupported', 'partial', 'failed', 'timeout'].includes(sc), expired: !!o.expired, pending: null,
    explainLater: /说明后补/.test(name), explainPolls: 0,
    // 阶段 3：文件名含"待确认"的任务识别完成后停在待确认（并带五步 stage3_steps）；其余任务的确认状态为 skipped（与阶段 3 之前一致）
    s3: /待确认/.test(name) ? 'pending' : 'skipped', s3steps: /待确认/.test(name) || !!state.config.stage3,
    // V0.5 改后复查：图纸版本（第 N 版是另一个任务，同一份图纸 series 相同）
    revision: o.revision || 1, parent: o.parent || null, series: o.series || id, filesExpired: !!o.filesExpired, converted: !!o.converted }
  dstate.tasks.set(id, t)
  return t
}

/** 改后复查的结果字段（V0.5 / V0.5.1）：按 D2 结果的问题清单构造——第 1 条仍存在，第 2 条本次新增，另有已解决 2 条（其中 1 条对象类别已变化、按新类别判断）、
 *  无法对应 1 条，以及门窗表核对中消失、本次核对一致的 1 条（上一版为需核对，不计入问题与建议的摘要） */
function recheckOf(t, res) {
  const parent = dstate.tasks.get(t.parent)
  const prev = { task_id: t.parent, revision: parent ? parent.revision : t.revision - 1, file_name: parent ? parent.name : '', version: 0 }
  if (t.converted) return { available: false, converted: true, prev, message: '与上一版差异过大（120 / 130 个对象对应不上，超过 50%），已作为新的检查' }
  const iss = res.issues || []
  const [a, b] = iss
  const labels = {}
  const label = (iss, v) => { for (const id of [iss.object_id, ...(iss.members || []).map(m => m.object_id)]) labels[`${iss.rule_id}|${id}`] = v }
  if (a) label(a, '仍存在')
  if (b) label(b, '本次新增')
  const items = [
    { prev_key: 'R4|door-old|1', rule_id: 'R4', prev_object_id: 'door-old', item: '门 700 mm（卫生间 ↔ 起居室）', prev_status: '问题', prev_location: '标准层平面图 / 卫生间', new_key: 'R4|door-new|1', new_object_id: 'door-new', new_item: '门 800 mm（卫生间 ↔ 起居室）', new_status: '未发现问题', how: '位置与类别', why: '同一墙线', verdict: '已解决', note: '', values: '' },
    a && { prev_key: `${a.rule_id}|${a.object_id}|1`, rule_id: a.rule_id, prev_object_id: a.object_id, item: a.item, prev_status: a.status, prev_location: a.location?.text || '', new_key: `${a.rule_id}|${a.object_id}|1`, new_object_id: a.object_id, new_item: a.item, new_status: a.status, how: '位置与类别', why: '', verdict: '仍存在', note: '', values: '门宽 0.75 → 0.78 m' },
    { prev_key: 'R8|room-gone|1', rule_id: 'R8', prev_object_id: 'room-gone', item: '卫生间 2.10 m²', prev_status: '问题', prev_location: '标准层平面图', new_key: null, new_object_id: null, new_item: null, new_status: null, how: '无法对应', why: '最近的同类项：重叠不足', verdict: '无法对应', note: '', values: '' },
    { prev_key: 'R4|door-stair|1', rule_id: 'R4', prev_object_id: 'door-stair', item: '门 1000 mm（楼梯间 ↔ 合用前室）', prev_status: '建议', prev_location: '标准层平面图', new_key: null, new_object_id: 'door-stair', new_item: '门 1000 mm（储物间 ↔ 合用前室）', new_status: '未发现问题', how: '位置与类别', why: '', verdict: '已解决', note: '对象类别已变化：楼梯间、合用前室 → 储物间、合用前室，按新类别判断', values: '', category_changed: true },
    { prev_key: 'DW|door-m0821|1', rule_id: 'DW', prev_object_id: 'door-m0821', item: 'M0821', prev_status: '需核对', prev_location: '门窗表 M0821 行', new_key: null, new_object_id: null, new_item: null, new_status: null, how: '不再出现', why: '新版没有同类检查项', verdict: '已解决', note: '该项本次核对一致（新版门窗表 M0821 的数量与宽度与图上一致）', values: '', gone: true, discrepancy: true },
  ].filter(Boolean)
  const new_items = b ? [{ key: `${b.rule_id}|${b.object_id}|1`, rule_id: b.rule_id, object_id: b.object_id, item: b.item, status: b.status, location: b.location?.text || '', why: '上一版没有对应项' }] : []
  const probs = items.filter(x => x.prev_status !== '需核对').length
  const summary = { 已解决: 2, 仍存在: a ? 1 : 0, 档位变化: 0, 无法对应: 1, 本次新增: new_items.length, prev_problems: probs, prev_unknown: 1, unknown_settled: 0,
    consistency_prev: 1, consistency_resolved: 1, category_changed: 1 }
  return { available: true, prev, items, new_items, labels, offset: null, summary, match: { matchable: 130, unmatched: 1, ratio: 0.008, threshold: 0.5, too_different: false },
    summary_text: `上次 ${summary.prev_problems} 条问题与建议：已解决 2 条，仍存在 ${summary.仍存在} 条，档位变化 0 条，无法对应 1 条；本次新增 ${summary.本次新增} 条。上次需核对 1 条，其中 0 条这次有了确定结论。图纸一致性上次有出入 1 条，其中 1 条本次核对一致` }
}

function revisionsOf(t) {
  return [...dstate.tasks.values()].filter(x => x.series === t.series && !['failed', 'timeout'].includes(x.status)).sort((a, b) => a.revision - b.revision)
    .map(x => ({ task_id: x.id, revision: x.revision, status: x.status, created_at: x.created, overall: x.status === 'done' ? '问题' : null, summary: {},
      recheck: x.revision > 1 && x.status === 'done' ? { available: !x.converted, summary_text: x.converted ? '与上一版差异过大，已作为新的检查' : '上次 4 条问题与建议：已解决 1 条', converted: x.converted, offset: false } : null }))
}
function revisionHead(t) {
  const rs = revisionsOf(t)
  const latest = rs.filter(r => ['queued', 'running', 'done'].includes(r.status)).pop()
  return { revision: t.revision, series_id: t.series, parent_task_id: t.parent, revision_limit: 10, revisions: rs, latest_revision_task_id: latest ? latest.task_id : t.id,
    can_revise: t.status === 'done' && !t.expired && (latest ? latest.task_id === t.id : true) && t.revision < 10 }
}

function stepTask(t) {
  if (t.status !== 'queued' && t.status !== 'running') return
  t.polls++
  if (state.config.drawingHold) { t.status = t.polls > 1 ? 'running' : 'queued'; return }
  const need = state.config.drawingPolls ?? 2
  if (t.polls <= 1) t.status = 'queued'
  else if (t.polls <= need) t.status = 'running'
  else { t.status = t.scenario === 'failed' ? 'failed' : t.scenario === 'timeout' ? 'timeout' : 'done'; t.finished = nowS() }
}

/** 重新检查：每个版本是一份累计的修正状态 { heights, elevs, storeys, height_m, top, outdoor, door }，结果由原始结果（示例 10）按状态生成
 *  （结构与接口说明第 6 节一致；修正只改变输入信息，层高改到 3.0 m 及以上的楼层不再是问题）。 */
const FLOOR_ITEM = f => `floor-${f}`
function floorRange(fs) {
  const a = [...fs].sort((x, y) => x - y)
  if (!a.length) return ''
  const contiguous = a.every((x, i) => i === 0 || x === a[i - 1] + 1)
  return contiguous ? (a.length === 1 ? `${a[0]} 层` : `${a[0]}–${a[a.length - 1]} 层`) : a.join('、') + ' 层'
}
const m2 = v => (v == null ? '未识别' : `${Number(v).toFixed(2)} m`)
function applyState(res0, st) {
  const res = clone(res0)
  const corrections = []
  const bi = res.building_info
  const rule = id => res.rules.find(r => r.id === id)
  const move = (r, from, to) => { r.counts[from] -= 1; r.counts[to] = (r.counts[to] || 0) + 1 }
  const mark = f => { if (!bi.user_fields.includes(f)) bi.user_fields.push(f) }

  const hs = Object.entries(st.heights || {})
  if (hs.length) {
    const orig = {}, corr = {}
    const r1 = rule('R1')
    for (const [f, v] of hs) {
      orig[f] = (bi.storey_heights.find(h => h.floor === Number(f)) || {}).height_m ?? null
      corr[f] = v
      const h = bi.storey_heights.find(h => h.floor === Number(f))
      if (h) h.height_m = v; else bi.storey_heights.push({ floor: Number(f), height_m: v })
      const it = r1.items.find(i => i.object_id === FLOOR_ITEM(f))
      if (!it) continue
      const g = res.issues.find(i => i.rule_id === 'R1')
      if (v >= 3.0) {
        if (it.status === '问题') { move(r1, '问题', '未发现问题'); res.issue_counts['问题'] -= 1; if (g) g.members = g.members.filter(m => m.object_id !== FLOOR_ITEM(f)) }
        Object.assign(it, { status: '未发现问题', finding: `层高 ${v.toFixed(2)} m（依据用户提供的信息）`, user_provided: true })
        delete it.figures
      } else {
        Object.assign(it, { finding: `层高 ${v.toFixed(2)} m（标高差），低于 3.00 m（依据用户提供的信息）`, user_provided: true })
        const m = g && g.members.find(x => x.object_id === FLOOR_ITEM(f))
        if (m) m.finding = it.finding
      }
    }
    const g = res.issues.find(i => i.rule_id === 'R1')
    if (g) {
      g.count = g.members.length
      const fl = g.members.map(m => Number(m.object_id.replace('floor-', '')))
      g.item = floorRange(fl)
      g.location = { ...g.location, floors: fl, text: g.item }
    }
    corrections.push({ section: 'building', field: 'storey_heights', label: '层高', object_id: null, original: orig, corrected: corr,
      text: Object.keys(corr).map(f => `${f} 层层高：${m2(orig[f])} → ${m2(corr[f])}`).join('；') })
    mark('storey_heights')
  }
  const es = Object.entries(st.elevs || {})
  if (es.length) {
    const orig = {}, corr = {}
    for (const [f, v] of es) {
      const e = bi.floor_elevs.find(x => x.floor === Number(f))
      orig[f] = e ? e.elev_m : null; corr[f] = v
      if (e) e.elev_m = v; else bi.floor_elevs.push({ floor: Number(f), elev_m: v })
    }
    corrections.push({ section: 'building', field: 'floor_elevs', label: '楼面标高', object_id: null, original: orig, corrected: corr,
      text: Object.keys(corr).map(f => `${f} 层楼面标高：${m2(orig[f])} → ${m2(corr[f])}`).join('；') })
    mark('floor_elevs')
  }
  for (const [key, field, label] of [['storeys', 'storeys', '层数'], ['height_m', 'building_height_m', '建筑高度'], ['top', 'top_entry_elev_m', '最高入户层楼面标高'], ['outdoor', 'outdoor_elev_m', '室外地坪标高']]) {
    if (st[key] == null) continue
    corrections.push({ section: 'building', field, label, object_id: null, original: bi[field], corrected: st[key],
      text: field === 'storeys' ? `层数：${bi[field] == null ? '未识别' : `${bi[field]} 层`} → ${st[key]} 层` : `${label}：${m2(bi[field])} → ${m2(st[key])}` })
    bi[field] = st[key]
    mark(field)
    if (field === 'building_height_m') bi.building_height_source = '用户提供'
  }
  if (st.door) {
    corrections.push({ section: 'objects', field: 'category', label: '门的类别', object_id: 'door-8454a17f', object: 'JZ-102 / 二层平面图 / 2 层 / 厨房 ↔ 起居室', original: '厨房门', corrected: '卫生间门',
      text: '门类别（JZ-102 二层平面图 / 厨房 ↔ 起居室）：厨房门 → 卫生间门' })
    const r4 = rule('R4')
    const it = r4.items.find(i => i.object_id === 'door-8454a17f')
    delete it.figures
    Object.assign(it, { status: '未发现问题', category: '卫生间门', user_provided: true, finding: '类别：卫生间门；卫生间门 700 mm。按门块宽度判定，未扣除门框与门扇（依据用户提供的信息）' })
    move(r4, '建议', '未发现问题')
    const g = res.issues.find(i => i.rule_id === 'R4')
    g.members = g.members.filter(m => m.object_id !== 'door-8454a17f')
    g.count = g.members.length
    g.item = g.item.replace(/共 \d+ 樘/, `共 ${g.count} 樘`)
    res.issue_counts['建议'] -= 1
  }
  res.issues = res.issues.filter(i => (i.count ?? 1) > 0)
  Object.assign(res, { version: st.version, version_kind: '重新检查', corrections })
  return res
}
const mergeState = (prev, add) => ({ heights: { ...(prev?.heights || {}), ...(add.heights || {}) }, elevs: { ...(prev?.elevs || {}), ...(add.elevs || {}) },
  storeys: add.storeys ?? prev?.storeys, height_m: add.height_m ?? prev?.height_m, top: add.top ?? prev?.top, outdoor: add.outdoor ?? prev?.outdoor, door: !!(add.door || prev?.door) })
const stateCount = st => Object.keys(st.heights || {}).length + Object.keys(st.elevs || {}).length + ['storeys', 'height_m', 'top', 'outdoor'].filter(k => st[k] != null).length + (st.door ? 1 : 0)
/** 新增一个版本（累计前一版的修正） */
function addVersion(t, add) {
  const st = mergeState(t.vstates[t.vstates.length - 1], add)
  st.version = t.vstates.length + 1
  t.vstates.push(st)
  t.latest = t.vstates.length
  return st
}

function resultOf(t, v) {
  const baseKey = t.scenario === 'clean' ? 'd2' : t.scenario
  const d = clone(EX[baseKey])
  let res = d.result
  let versions = d.versions
  if (t.scenario === 'clean') cleanResult(res)
  if (baseKey === 'd2' && t.vstates.length) {
    versions = [...d.versions, ...t.vstates.map(st => ({ version: st.version, kind: (state.config.versionBy && String(st.kind || '').startsWith('依据你的确认') ? st.kind.replace('依据你的确认', `依据 ${state.config.versionBy} 的确认`) : st.kind) || '重新检查', created_at: t.created + 30 * st.version, overall: res.overall, summary: res.summary, corrections: stateCount(st) }))]
    if (v >= 1) res = applyState(res, t.vstates[v - 1])
  }
  return { res, versions }
}

/** 等待页的分步进度（前端打磨 11/08，与 agent/drawing_api.py progress_payload 一致）；/__mock/config {drawingStep: 0–3} 可指定当前步骤 */
const PROGRESS_STEPS = [['read', '读图'], ['plan', '识别房间与疏散'], ['rules', '规则判定'], ['annotate', '生成批注']]
const progressOf = cur => ({ steps: PROGRESS_STEPS.map(([key, label], i) => ({ key, label, status: i < cur ? 'done' : i === cur ? 'now' : 'todo' })),
  current: cur >= 0 ? PROGRESS_STEPS[cur][0] : null, typical_seconds: 45 })
function taskPayload(t, version, peek = false) {      // peek：批注接口取结果时不推进"说明后补"的轮询计数
  const head = { task_id: t.id, file_name: t.name, created_at: t.created, premise: t.premise, recheck_count: t.latest, recheck_limit: state.config.recheckLimit ?? 20, ...revisionHead(t) }
  if (t.expired) return { ...head, status: 'expired', stage: '', finished_at: null, seconds: null, counted: false, expires_at: t.created + DRAW_TTL, detail: '图纸与检查结果已超过保留时长（检查结果 7 天）被删除', quota: drawQuota() }
  if (t.status === 'queued') return { ...head, status: 'queued', stage: '排队中', progress: withS3(t, progressOf(-1), -1), finished_at: null, seconds: null, counted: false, expires_at: null, quota: drawQuota() }
  if (t.status === 'running') {
    const cur = state.config.drawingStep ?? (t.polls > 2 && !state.config.drawingHold ? 2 : 1)
    return { ...head, status: 'running', stage: PROGRESS_STEPS[cur][1], progress: withS3(t, progressOf(cur), cur), finished_at: null, seconds: null, counted: false, expires_at: null, quota: drawQuota() }
  }
  if (t.status === 'failed' || t.status === 'timeout') {
    return { ...head, status: t.status, stage: '', finished_at: t.finished, seconds: 0.5, counted: false, expires_at: null,
      error: t.status === 'timeout' ? '处理超过 120 秒，已停止，请换一份图纸或稍后重试' : EX.failed.error, quota: drawQuota() }
  }
  const v = version == null ? t.latest : version
  const { res, versions } = resultOf(t, v)
  res.premise = t.premise
  const own = JSON.parse(JSON.stringify(res).replace(/\/api\/drawing\/check\/[0-9a-f]+\/figures\//g, `/api/drawing/check/${t.id}/figures/`))
  if (t.explainLater) {          // V0.4.1：通俗说明后台补出——完成后的前几次 GET 为"生成中"（第二行是模板），之后为"已完成"（第二行是说明）
    if (!peek) t.explainPolls++
    const pending = explainPending(t)
    own.explain = { status: pending ? '生成中' : '已完成', pending: pending ? 3 : 0 }
    walkAnno(own, a => { if (pending) { a.line2 = a.line2_template; a.line2_source = '模板' } else { a.line2 = '通俗说明：' + a.line2_template; a.line2_source = 'AI' } })
  }
  if (t.revision > 1 || t.converted) own.recheck = recheckOf(t, own)
  own.header_info = headerInfo(own, t.premise)
  guessFields(own)
  // 阶段 3 任务 ③：确认之后的版本——一项检查结论注明"依据你确认的功能分区"（浮窗显示）；确认的那一版带与 version 0 的逐条对比（因你的确认而变化）
  if (t.deletedRooms?.length && t.confirmAt != null && v >= t.confirmAt) own.deleted_rooms = t.deletedRooms
  if (t.confirmAt != null && v >= t.confirmAt) {
    const it = (own.rules.find(r => r.id === 'R4')?.items ?? []).find(i => i.object_id === 'door-b6d93e54')
    if (it) it.finding += '（依据你确认的功能分区）'
  }
  if (t.confirmAt != null && v === t.confirmAt) {
    own.confirm_diff = { items: [
      { key: 'R4|door-b6d93e54|1', rule: 'R4', object: '门 700 mm（卫生间 ↔ 起居室）', before: '需核对', after: '建议', basis: '功能分区' },
      { key: 'R8|room-study|1', rule: 'R8', object: '书房 13.50 m²', before: '需核对', after: '未发现问题', basis: '功能分区' },
      { key: 'R9|room-bed|1', rule: 'R9', object: '卧室短边 2.00 m', before: '需核对', after: '未发现问题', basis: '功能分区' },
    ], summary: { 需核对: [6, 2], 问题: [1, 1], 建议: [1, 2], 未发现问题: [3, 6] } }
  }
  s4.decorateResult(t, own, v)          // 阶段 4：文件名含"口径"的任务才加工（R8 三项落到模拟布局的房间上；有口径时加 result.check_rules）
  myRules.decorateResult(t, own)        // 阶段 7：有我的规则结果时附 result.my_rules（无时不加任何字段）
  const dev = !!state.config.drawingDev          // V0.5.1 开发期：不自动删除，两个到期时刻为 null
  return { ...head, status: 'done', stage: '完成', finished_at: t.finished ?? t.created + 20, seconds: 22.69, counted: t.counted, expires_at: dev ? null : t.created + DRAW_TTL,
    results_expire_at: dev ? null : t.created + 7 * 86400, auto_delete: { files: !dev, results: !dev }, revise_quota: !dev, files_expired: t.filesExpired, revise_note: t.converted ? '与上一版差异过大（120 / 130 个对象对应不上，超过 50%），已作为新的检查' : '',
    versions, version: v, latest_version: t.latest, result: own, quota: drawQuota(), ...s3.payloadExtras(t), ...s4.taskExtras(t) }
}
/** 阶段 3：带五步的任务在运行中的 progress 里另给 stage3_steps（旧四步 steps 不变） */
const withS3 = (t, pg, cur) => (t.s3steps ? { ...pg, stage3_steps: s3.runningSteps(cur) } : pg)

const readRaw = req => new Promise(ok => { const a = []; req.on('data', c => a.push(c)); req.on('end', () => ok(Buffer.concat(a))) })
function parseMultipart(buf, ctype) {
  const m = /boundary=(.+)$/.exec(ctype || '')
  if (!m) return { fields: {}, file: null }
  const fields = {}
  let file = null
  for (const p of buf.toString('latin1').split('--' + m[1])) {
    const h = /name="([^"]+)"(?:; filename="([^"]*)")?/.exec(p)
    if (!h) continue
    const body = p.slice(p.indexOf('\r\n\r\n') + 4).replace(/\r\n$/, '')
    if (h[2] !== undefined) file = { name: Buffer.from(h[2], 'latin1').toString('utf8'), size: body.length }
    else fields[h[1]] = Buffer.from(body, 'latin1').toString('utf8')
  }
  return { fields, file }
}

/** 关联图纸的对话回答（answer_mode = DRAWING）：文字格式与 agent/drawing_tools.py 的排版一致（缩短），前端原样显示 */
const COUNT_KEYS = ['问题', '建议', '需核对']
function drawingAnswer(t, version) {
  const p = taskPayload(t, version)
  const r = p.result
  const lines = []
  if (r.version) {
    const prev = taskPayload(t, r.version - 1).result
    lines.push(`【重新检查结果（第 ${r.version} 版）】`)
    lines.push('本次修正项：\n' + r.corrections.map(c => `- ${c.text}`).join('\n'))
    lines.push('四档问题数（按检查项）：' + COUNT_KEYS.map(k => `${k} ${prev.issue_counts[k]} → ${r.issue_counts[k]}`).join('；'))
    const was = new Map(prev.rules.flatMap(x => x.items.map(i => [x.id + i.object_id, i.status])))
    const changed = r.rules.flatMap(x => x.items.filter(i => was.has(x.id + i.object_id) && was.get(x.id + i.object_id) !== i.status).map(i => `- [${x.id} ${x.name}] ${i.item}：${was.get(x.id + i.object_id)} → ${i.status}`))
    if (changed.length) lines.push('结论发生变化的检查项：\n' + changed.slice(0, 20).join('\n'))
    lines.push(`详细结果见左侧第 ${r.version} 次修正。`)
    return lines.join('\n')
  }
  lines.push(`【图纸自查结果：${t.name}】`)
  lines.push('四档问题数（按检查项）：' + COUNT_KEYS.map(k => `${k} ${r.issue_counts[k]}`).join('；'))
  if (r.issues.length) {
    lines.push(`问题清单（${r.issues.length} 项）：`)
    for (const i of r.issues.slice(0, 10)) lines.push(`- [${i.rule_id} ${i.status}] ${i.item}：${i.finding}`)
    if (r.issues.length > 10) lines.push(`……另有 ${r.issues.length - 10} 项，见左侧结果。`)
  }
  lines.push('各项定位与“需核对”的原因见左侧结果。')
  return lines.join('\n')
}

function mkDrawingFx(t, answer, d) {
  return Object.assign(R(11), { answer_mode: 'DRAWING', answer, lead: '', route: 'DRAWING', citations: [], clause: null, search: null, outline: [], folded_groups: [], folded_items: [],
    deprecation_notices: [], project_updates: [], project_notice: '', structured: { kind: 'drawing', text: answer }, drawing: { task_id: t.id, ...d } })
}

function drawingFx(body, ses, sid) {
  if (body.drawing_task_id) {
    const t = dstate.tasks.get(body.drawing_task_id)
    if (!t || t.owner !== 'me') return { status: 404, body: EX.notFound }
    ses.drawingTask = t.id
  }
  if (!ses.drawingTask) return null
  const t = dstate.tasks.get(ses.drawingTask)
  const msg = (body.message || '').trim()
  const mk = (answer, d) => mkDrawingFx(t, answer, d)
  // V0.5 改后复查：代码强制确认——先复述"作为第 N 版"，下一轮确认后给出上传入口
  if (ses.revisePending && /^(确认|确定|是的|好的|可以)$/.test(msg)) {
    ses.revisePending = null
    return mk(`好的，请在下方选择修改后的图纸（DWG）上传。系统会把它作为《${t.name}》的第 ${t.revision + 1} 版做完整检查，再与第 ${t.revision} 版逐条对比，告诉你上次的问题改好了没有。\n复查不计入每日图纸额度；与上一版差异过大时按新上传处理并计入额度。`,
      { tool: 'drawing_revise', status: 'upload', version: t.latest, awaiting_confirmation: false, upload: { task_id: t.id, revision: t.revision + 1 } })
  }
  ses.revisePending = null
  if (/改好了|复查/.test(msg)) {
    ses.revisePending = { task: t.id }
    return mk(`要上传修改后的图纸，作为《${t.name}》（第 ${t.revision} 版）的第 ${t.revision + 1} 版复查吗？确认请回复“确认”；如果要复查的是另一份图纸，请先从那份图纸的结果页进入对话。`,
      { tool: 'drawing_revise', status: 'confirm', version: t.latest, awaiting_confirmation: true })
  }
  if (ses.pending && /^(确认|确定|是的|好的|可以)$/.test(msg)) {
    const add = {}
    if (ses.pending.keys.includes('storey')) add.heights = { 2: 3.0 }
    if (ses.pending.keys.includes('door')) add.door = true
    ses.pending = null
    addVersion(t, add)
    return mk(drawingAnswer(t, t.latest), { tool: 'drawing_recheck', status: 'ok', version: t.latest, awaiting_confirmation: false })
  }
  ses.pending = null
  if (/层高|3\.0|门/.test(msg)) {
    // 复述只包含用户说过的修正：说到“层高”才有层高项，说到“门”才有门的类别项
    const keys = []
    if (/层高|3\.0/.test(msg)) keys.push('storey')
    if (/门/.test(msg)) keys.push('door')
    const say = { storey: '- 2 层层高：2.90 m → 3.00 m', door: '- 门类别（JZ-102 二层平面图 / 厨房 ↔ 起居室）：厨房门 → 卫生间门' }
    ses.pending = { keys }
    return mk('我将按以下修正重新检查这份图纸（原识别值 → 修正值）：\n' + keys.map(k => say[k]).join('\n') + '\n\n修正只改变用于判定的输入信息，不改变规范限值。确认无误请回复“确认”；如需调整请直接说明。',
      { tool: 'drawing_recheck', status: 'confirm', version: t.latest, awaiting_confirmation: true })
  }
  return mk(drawingAnswer(t, t.latest), { tool: 'drawing_result', status: 'ok', version: t.latest, awaiting_confirmation: false })
}

/** 定位图：示例目录里有的 figure_id 直接返回真实文件，其余按编号生成一张示意 SVG（局部图 900×900，全图 1600×1130） */
function figureSvg(fid) {
  const f = path.join(EXD, 'figures', fid + '.svg')
  if (/^[a-z0-9]+$/.test(fid) && fs.existsSync(f)) return fs.readFileSync(f)
  const sheet = fid.startsWith('s')
  const [w, h] = sheet ? [1600, 1130] : [900, 900]
  const mark = sheet ? `<rect x="560" y="380" width="260" height="260" fill="none" stroke="#e00000" stroke-width="6"/>` : `<rect x="330" y="360" width="240" height="180" fill="none" stroke="#e00000" stroke-width="8"/>`
  return Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><rect width="${w}" height="${h}" fill="#ffffff"/><path d="M0 ${h / 2}H${w}M${w / 2} 0V${h}" stroke="#bbb" stroke-width="2"/><rect x="20" y="20" width="${w - 40}" height="${h - 40}" fill="none" stroke="#999" stroke-width="3"/>${mark}<text x="40" y="70" font-size="40" fill="#555">${sheet ? '全图' : '局部图'} ${fid}</text></svg>`)
}

async function drawingRoutes(req, res, p, url) {
  const r4 = await s4.routes(req, res, p, url)       // 阶段 4：口径预览 / 保存 / 位置 / 暂停 / 撤销 / 排除
  if (r4 !== null) return r4
  const r3 = await s3.routes(req, res, p, url)       // 阶段 3：/canvas、/tiles、/layout、/confirm、/confirm/skip
  if (r3 !== null) return r3
  const fm = p.match(/^\/api\/drawing\/check\/([^/]+)\/figures\/([^/]+)\.svg$/)
  if (fm) {
    const t = dstate.tasks.get(fm[1])
    if (!t || t.owner !== 'me') return send(res, 404, EX.notFound)
    if (t.expired) return send(res, 410, EX.figExpired)
    if (t.status !== 'done') return send(res, 409, { code: 'not_done', detail: '图纸检查尚未完成', status: t.status })
    dstate.figs.push({ task: t.id, figure: fm[2] })
    const fail = state.config.figureFail
    if (fail === 'all' || (Array.isArray(fail) && fail.includes(fm[2]))) return send(res, 500, { code: 'figure_failed', detail: '定位图生成失败（示例），检查结论不受影响' })
    if (state.config.figureDelayMs) await sleep(state.config.figureDelayMs)
    res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; script-src 'none'", 'Cache-Control': 'private, max-age=3600' })
    return res.end(figureSvg(fm[2]))
  }
  const am = p.match(/^\/api\/drawing\/check\/([^/]+)\/annotations$/)
  if (am && req.method === 'GET') {
    const t = dstate.tasks.get(am[1])
    if (!t || t.owner !== 'me') return send(res, 404, EX.notFound)
    if (t.expired || t.filesExpired) return send(res, 410, { code: 'expired', detail: '图纸已超过保留时长（24 小时）被删除，批注图与修订清单不可用' })
    const v = url.searchParams.get('version')
    return send(res, 200, annotationsOf(t, v == null ? undefined : Number(v)))
  }
  const pm = p.match(/^\/api\/drawing\/check\/([^/]+)\/plan\/(v\d+)\.svg$/)
  if (pm) {      // 功能格局图（模拟）：几间着色的房间与门的连线
    const t = dstate.tasks.get(pm[1])
    if (!t || t.owner !== 'me') return send(res, 404, EX.notFound)
    if (t.expired || t.filesExpired) return send(res, 410, { code: 'expired', detail: '图纸文件已超过保留时长被删除' })
    dstate.plans.push({ task: t.id, plan: pm[2] })
    const W = Number(url.searchParams.get('w')) || 1400, H = Number(url.searchParams.get('h')) || 700
    const C = ['#8ecae6', '#b5e48c', '#ffd6a5', '#cdb4db', '#bde0fe']
    let g = ''
    for (let i = 0; i < 5; i++) {
      const x = 120 + i * 230
      g += `<rect x="${x}" y="${H / 2 - 120}" width="220" height="240" fill="${C[i]}" fill-opacity="0.8" stroke="#3a6ea5" stroke-width="1.2"/>`
      if (i) g += `<line x1="${x - 14}" y1="${H / 2 + 60}" x2="${x + 4}" y2="${H / 2 + 60}" stroke="#2a9d8f" stroke-width="2.4"/>`
    }
    res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'private, max-age=3600' })
    return res.end(`<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><rect width="${W}" height="${H}" fill="#fff"/>${g}</svg>`)
  }
  const abm = p.match(/^\/api\/drawing\/check\/([^/]+)\/annotations\/([^/]+)\.svg$/)
  if (abm) {
    const W = Number(url.searchParams.get('w')) || 1400, H = Number(url.searchParams.get('h')) || 700
    res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'private, max-age=3600' })
    let grid = ''
    for (let x = 80; x <= W - 80; x += 124) grid += `<path d="M${x} 60V${H - 60}" stroke="#bbb" stroke-width="1"/>`
    for (let y = 60; y <= H - 60; y += 124) grid += `<path d="M60 ${y}H${W - 60}" stroke="#bbb" stroke-width="1"/>`
    return res.end(`<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><rect width="${W}" height="${H}" fill="#fff"/>${grid}<path d="M60 60H${W - 60}V${H - 60}H60Z" fill="none" stroke="#333" stroke-width="3"/></svg>`)
  }
  const dm = p.match(/^\/api\/drawing\/check\/([^/]+)\/export\/([^/]+)$/)
  if (dm) {
    dstate.downloads = [...(dstate.downloads || []), dm[2]]
    res.writeHead(200, { 'Content-Type': 'application/octet-stream', 'Content-Disposition': `attachment; filename*=UTF-8''${encodeURIComponent('示例_' + dm[2])}` })
    return res.end('示例文件')
  }
  const fbm = p.match(/^\/api\/drawing\/check\/([^/]+)\/items\/(.+)\/feedback$/)
  if (fbm && req.method === 'POST') {
    const t = dstate.tasks.get(fbm[1])
    if (!t || t.owner !== 'me') return send(res, 404, EX.notFound)
    const b = await readBody(req)
    if (state.config.feedbackFail) return send(res, 500, { code: 'x', detail: '服务暂时不可用，请稍后重试' })
    const oid = decodeURIComponent(fbm[2])
    const key = `${b.rule_id}|${oid}|${b.nth || 1}`
    const note = String(b.note || '').trim()
    const hasCue = /按.{0,12}(?:处理|算|归类|检查|判定)|一律按|记为|设为|当作|当做|视为|算作|归为|都是|不检查|不查|不适用|忽略|不用管|免检/.test(note)
    let propFields = {}
    if (hasCue) {
      if (/没有识别|不懂|无法识别/.test(note)) {
        propFields = { proposal_status: 'none', proposal: null, proposal_message: '没有识别出口径' }
      } else if (String(b.rule_id || '').toUpperCase() === 'R4' && /柜体|衣柜|室外|阳台/.test(note)) {
        const cat = /衣柜|柜体/.test(note) ? '柜体' : /阳台/.test(note) ? '阳台/平台' : '室外'
        const understood_text = `将「标准层平面图 · 卧室 ↔ 未识别（${oid}）」不确定一侧记为「${cat}」，同类门均按此判定`
        propFields = {
          proposal_status: 'understood',
          proposal: { kind: 'door', source: 'model', task_id: t.id, object_id: oid, category: cat, label: '门', target_place: `标准层平面图 · 卧室 ↔ 未识别（${oid}）`, summary: note, understood_text, can_apply: true, reason: '' },
          proposal_message: '',
        }
      } else if (!/不检查|不查|不适用|忽略|不用管|免检/.test(note) && /管井|储物间|储藏室|厨房|卧室|客厅|起居室|卫生间|阳台/.test(note)) {
        const cat = /管井/.test(note) ? '设备/管井' : /储物间|储藏室/.test(note) ? '储藏' : /客厅|起居室/.test(note) ? '起居室/客厅' : /厨房/.test(note) ? '厨房' : /卫生间/.test(note) ? '卫生间' : /阳台/.test(note) ? '阳台' : '卧室'
        const label = oid === 'room-unk' ? 'U01 未识别房间' : oid === 'room-study' ? '书房' : oid === 'room-bed' ? '卧室' : oid
        const understood_text = `把「${label}」同类房间按「${cat}」处理`
        propFields = {
          proposal_status: 'understood',
          proposal: { kind: 'room', source: 'model', task_id: t.id, object_id: oid, category: cat, label, target_place: `标准层平面图 · ${label}（${oid}）`, summary: note, understood_text, can_apply: true, reason: '' },
          proposal_message: '',
        }
      } else {
        const rid = String(b.rule_id || 'R14').toUpperCase()
        const desc = oid === 'room-liv' ? '客厅（按起居室/客厅归类）' : oid === 'door-bed-bath' ? '卧室 ↔ 卫生间' : oid
        const isFail = oid === 'room-liv' || oid === 'door-bed-bath'
        const understood_text = `${rid} 对「${desc}」不检查（此类不适用）`
        propFields = {
          proposal_status: 'understood',
          proposal: { kind: 'waive', source: 'model', rule_id: rid, task_id: t.id, object_id: oid, category: rid, label: desc, target_desc: desc, target_place: `标准层平面图 · ${desc}（${oid}）`, text: `${rid} 对${desc}不检查`, original_status: isFail ? '问题' : '需核对', fail_count: isFail ? 1 : 0, ...(isFail ? { fail_warning: '将把 1 处强制性条文问题改为未发现问题' } : {}), summary: note, understood_text, can_apply: true, reason: '' },
          proposal_message: '',
        }
      }
    }
    const val = b.value === 'noted' && !note ? 'unresolved' : b.value
    const entry = { value: val, note, at: 1800000000, ...propFields }
    t.feedback = { ...(t.feedback || {}), [key]: entry }
    const counts = { resolved: 0, unresolved: 0, disagree: 0, noted: 0 }
    Object.values(t.feedback).forEach(f => { if (f.value in counts) counts[f.value] += 1 })
    return send(res, 200, { key, ...entry, counts })
  }
  if (p === '/api/drawing/rules') {
    const dev = !!state.config.drawingDev
    return send(res, 200, { ...clone(EX.rules), daily_limit: dev ? 0 : state.config.drawingLimit ?? DRAW_LIMIT, quota: drawQuota(),
      ...(dev ? { privacy: DEV_PRIVACY, retention_hours: 0, result_retention_days: 0, auto_delete: { files: false, results: false } } : {}) })
  }
  if (p === '/api/drawing/tasks') {
    const list = [...dstate.tasks.values()].filter(t => t.owner === 'me' && (!t.expired || state.config.listExpired))
      .sort((a, b) => b.created - a.created)
      .map(t => {
        const s = t.expired ? 'expired' : t.status
        const done = s === 'done' && HAS_DRAWING_RESULT ? taskPayload(t) : null
        return { task_id: t.id, filename: t.name, status: s, created_at: t.created, expires_at: t.created + DRAW_TTL, overall: done?.result?.overall ?? null, summary: done?.result?.summary ?? null }
      })
    return send(res, 200, { tasks: list })
  }
  if (p === '/api/drawing/open' && req.method === 'POST') {      // 开启图纸核对：新建（或关联）会话 + 代码排版的开场回答；不计问答额度
    const b = await readBody(req)
    const t = dstate.tasks.get(b.drawing_task_id)
    if (!t || t.owner !== 'me') return send(res, 404, EX.notFound)
    if (t.expired) return send(res, 410, { code: 'expired', detail: EX.expired.detail })
    if (t.status !== 'done') return send(res, 409, { code: 'not_done', detail: '图纸检查尚未完成，完成后再与助手核对', status: t.status })
    const sid = b.session_id || ('open' + Math.random().toString(16).slice(2, 12))
    const ses = state.sessions.get(sid) || { owner: 'me', deleted: false, turns: [] }
    state.sessions.set(sid, ses)
    ses.drawingTask = t.id
    ses.updated = nowS()
    const fx = mkDrawingFx(t, drawingAnswer(t, t.latest), { tool: 'drawing_result', status: 'ok', version: t.latest, awaiting_confirmation: false, opening: true })
    Object.assign(fx, { session_id: sid, turn_id: ++state.turn, original_question: '' })
  ses.turns.push({ turn_id: fx.turn_id, turn_index: ses.turns.length, created_at: ses.updated, user_message: `图纸核对：${t.name}`, answer: fx.answer, answer_mode: 'DRAWING', result: clone(fx), legacy: false, feedback: null })
    dstate.opens.push({ session_id: sid, task_id: t.id, used: state.used })
    return send(res, 200, fx)
  }
  const rk = p.match(/^\/api\/drawing\/check\/([^/]+)\/recheck$/)
  if (rk && req.method === 'POST') {
    const t = dstate.tasks.get(rk[1])
    if (!t || t.owner !== 'me') return send(res, 404, EX.notFound)
    if (t.expired) return send(res, 410, EX.expired)
    if (t.status !== 'done') return send(res, 409, { code: 'not_done', detail: '任务尚未完成，不能重新检查' })
    if (['unsupported', 'partial'].includes(t.scenario)) return send(res, 409, { code: 'not_recheckable', detail: '整图检查为“格式不支持”，没有可修正后重新判定的识别结果' })
    const limit = state.config.recheckLimit ?? 20
    if (t.latest >= limit) return send(res, 429, { code: 'recheck_limit', detail: `这份图纸已重新检查 ${t.latest} 次，达到上限（${limit} 次）` })
    const b = await readBody(req)
    state.rechecks = state.rechecks || []
    state.rechecks.push({ task: t.id, body: b })
    const bd = b.building || {}
    const objs = b.objects || []
    if (!Object.keys(bd).length && !(b.premise && Object.keys(b.premise).length) && !objs.length) return send(res, 422, { code: 'empty_correction', detail: '没有修正内容' })
    const known = ['storeys', 'storey_heights', 'floor_elevs', 'building_height_m', 'top_entry_elev_m', 'outdoor_elev_m', 'elevator_units']
    const bad = Object.keys(bd).filter(k => !known.includes(k))
    const errs = bad.map(k => `不支持的修正内容：${k}。只能修正输入信息（前提、建筑信息、对象属性），不能修改限值或直接改判结论`)
    if (bd.storeys != null && !(Number.isInteger(bd.storeys) && bd.storeys >= 1)) errs.push('层数必须是正整数')
    for (const [f, v] of Object.entries(bd.storey_heights || {})) if (!(typeof v === 'number' && v > 0 && v <= 30)) errs.push(`${f} 层层高必须大于 0 且不超过 30 m`)
    if (bd.building_height_m != null && !(bd.building_height_m > 0)) errs.push('建筑高度必须大于 0')
    if (bd.building_height_m != null && bd.building_height_m > 500) errs.push('建筑高度不合理：不超过 500 m（示例规则）')
    if (errs.length) return send(res, 422, { code: 'invalid_correction', detail: errs.join('；'), errors: errs })
    addVersion(t, { heights: bd.storey_heights, elevs: bd.floor_elevs, storeys: bd.storeys, height_m: bd.building_height_m, top: bd.top_entry_elev_m, outdoor: bd.outdoor_elev_m,
      door: objs.some(o => o.object_id === 'door-8454a17f' && o.category === '卫生间门') })
    return send(res, 200, taskPayload(t))
  }
  const rv = p.match(/^\/api\/drawing\/check\/([^/]+)\/revise$/)
  if (rv && req.method === 'POST') {               // V0.5 改后复查：不计额度；文件名含"差异过大"时模拟转为新检查
    const parent = dstate.tasks.get(rv[1])
    if (!parent || parent.owner !== 'me') return send(res, 404, EX.notFound)
    const { file, fields } = parseMultipart(await readRaw(req), req.headers['content-type'])
    if (!file) return send(res, 422, { code: 'no_file', detail: '请选择修改后的 DWG 文件' })
    const premise = fields.stair_type ? { stair_type: fields.stair_type, project: fields.project || '新建', urban: !['否', 'false', '0'].includes(fields.urban || '是'), building_type: '住宅',
      ...(fields.building_height_m ? { building_height_m: Number(fields.building_height_m) } : {}) } : parent.premise
    if (!/\.dwg$/i.test(file.name)) return send(res, 415, EX.notDwg)
    if (!revisionHead(parent).can_revise) return send(res, 409, { code: 'not_latest', detail: '这份图纸已有更新的一版，请在最新一版的结果页上传修改后的图纸' })
    const conv = /差异过大/.test(file.name)
    const t = newTask('me', file.name, premise, conv ? { converted: true } : { revision: parent.revision + 1, parent: parent.id, series: parent.series })
    if (conv) { t.parent = parent.id }
    t.counted = conv
    t.uploaded = { revise: parent.id, size: file.size, fields }
    return send(res, 200, { task_id: t.id, status: 'queued', stage: '排队中', revision: t.revision, parent_task_id: parent.id, series_id: t.series, quota: drawQuota() })
  }
  if (p === '/api/drawing/check' && req.method === 'POST') {
    const { fields, file } = parseMultipart(await readRaw(req), req.headers['content-type'])
    if (!file) return send(res, 422, { code: 'no_file', detail: '请选择要上传的 DWG 文件' })
    if ((fields.building_type || '住宅') !== '住宅') return send(res, 422, EX.nonResidential)
    if (!/\.dwg$/i.test(file.name)) return send(res, 415, EX.notDwg)
    if (/过大/.test(file.name)) return send(res, 413, { code: 'file_too_large', detail: '文件超过 20 MB 上限', max_mb: 20 })
    const q = drawQuota()
    if (q.remaining <= 0) return send(res, 429, { code: 'drawing_daily_limit', detail: `今天的图纸自查次数已用完（每个邀请码每天最多 ${q.daily_limit} 份），北京时间明天零点恢复。`, ...q })
    const premise = { stair_type: fields.stair_type || '不确定', project: fields.project || '新建', urban: !['否', 'false', '0'].includes(fields.urban || '是'), building_type: '住宅' }
    if (fields.building_height_m) {
      const h = Number(fields.building_height_m)
      if (!(h >= 1 && h <= 600)) return send(res, 422, { code: 'bad_premise', detail: '建筑高度应为 1–600 m 之间的数字，读不到可以不填' })
      premise.building_height_m = h
    }
    const t = newTask('me', file.name, premise)
    t.uploaded = { fields, size: file.size }
    const link = pjm.onDrawingCheck(fields, t)
    if (link.error) { dstate.tasks.delete(t.id); return send(res, link.error.status, link.error.body) }
    return send(res, 200, { task_id: t.id, status: 'queued', stage: '排队中', quota: drawQuota(), ...link })
  }
  const m = p.match(/^\/api\/drawing\/check\/([^/]+)$/)
  if (m && req.method === 'GET') {
    const t = dstate.tasks.get(m[1])
    if (!t || t.owner !== 'me') return send(res, 404, EX.notFound)
    stepTask(t)
    const v = url.searchParams.get('version')
    return send(res, 200, taskPayload(t, v == null ? undefined : Number(v)))
  }
  return null
}

const explainPending = t => t.explainPolls <= (state.config.explainPolls ?? 1)

/** 前端打磨第三轮 Q5（与 drawing/revise/annotate.py guess_text / guess_parts 一致）：推测的类别"电梯井?"写作"电梯井（推测）"，并给分段 */
const GUESS_Q = /((?:（[^（）]*）)|[^\s（）()↔、，；｜?？:：<≥>≤]+)[?？]/g
const GUESS_ANY = /((?:（[^（）]*）)|[^\s（）()↔、，；｜?？:：<≥>≤]+)(?:[?？]|（推测）)/g
const guessText = s => (s || '').replace(GUESS_Q, (_, a) => a + '（推测）')
function guessParts(s) {
  s = s || ''
  const out = []
  let pos = 0
  for (const m of s.matchAll(GUESS_ANY)) {
    if (m.index > pos) out.push({ text: s.slice(pos, m.index) })
    out.push({ text: m[1], guess: true })
    pos = m.index + m[0].length
  }
  if (pos < s.length) out.push({ text: s.slice(pos) })
  return out
}
/** 与 agent/drawing_api.py guess_fields 一致：issues[] 退回显示时的分段 */
function guessFields(res) {
  for (const iss of res.issues || []) {
    for (const o of [iss, ...(iss.members || [])]) {
      if (o.item) o.item_parts = guessParts(o.item)
      if (o.anno && o.anno.line1) { o.anno.line1 = guessText(o.anno.line1); o.anno.line1_parts = guessParts(o.anno.line1) }
    }
  }
}
/** 前端打磨第三轮 Q4（与 drawing/revise/export.py merge_marks 一致）：同一编号组、同一档位、相距很近（这里按页面坐标 60）的多处合成一个批注 */
const MERGE_GAP = 60
function mergeMarks(marks) {
  const cl = marks.map((m, i) => ({ key: m.group + '|' + m.status, box: [m.cx - 18, m.cy - 18, m.cx + 18, m.cy + 18], items: [{ ...m, order: i }] }))
  const gap = (a, b) => Math.hypot(Math.max(0, a[0] - b[2], b[0] - a[2]), Math.max(0, a[1] - b[3], b[1] - a[3]))
  let changed = true
  while (changed) {
    changed = false
    outer: for (let i = 0; i < cl.length; i++) for (let j = i + 1; j < cl.length; j++) {
      if (cl[i].key !== cl[j].key || gap(cl[i].box, cl[j].box) > MERGE_GAP) continue
      const a = cl[i].box, b = cl[j].box
      cl[i].box = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])]
      cl[i].items.push(...cl[j].items)
      cl.splice(j, 1)
      changed = true
      break outer
    }
  }
  return cl.flatMap(c => {
    if (c.items.length < 2) return c.items.map(({ order, group, ...m }) => m)
    const its = c.items.sort((a, b) => a.order - b.order)
    const [x0, y0, x1, y1] = c.box.map(v => Math.round(v))
    const f = its[0]
    return [{ code: f.group, status: f.status, rule_id: f.rule_id, d: `M${x0} ${y1}L${x0} ${y0}L${x1} ${y0}L${x1} ${y1}Z`, x: x1, y: y0, cx: (x0 + x1) / 2, cy: (y0 + y1) / 2,
      line1: f.line1, line1_parts: f.line1_parts, line2: f.line2, entities: its.flatMap(m => m.entities), label: `${f.group} 共 ${its.length} 处`, count: its.length,
      members: its.map(m => ({ code: m.code, line1: m.line1, line1_parts: m.line1_parts, d: m.d, x: m.x, y: m.y, cx: m.cx, cy: m.cy })) }]
  })
}
function walkAnno(res, fn) {
  for (const r of res.rules || []) for (const i of r.items || []) if (i.anno) fn(i.anno)
  for (const iss of res.issues || []) {
    if (iss.anno) fn(iss.anno)
    for (const m of iss.members || []) if (m.anno) fn(m.anno)
  }
}

/** 审图批注（GET .../annotations）：由该版本结果中带 anno 的检查项生成（与 drawing/revise/export.py build_rows / page_payload 的字段一致），
 *  图上位置按检查项 location 的世界坐标换算到每张平面一页（1400 宽）；没有坐标的（层高等）没有图上位置。批注框是直线矩形（前端打磨 11/08）。 */
const ANNO_STATUSES = ['问题', '建议', '需核对']
function annotationsOf(t, version) {
  const v = version == null ? t.latest : version
  const own = taskPayload(t, v, true).result
  const blocks = [
    ...(own.rules || []),
    ...((own.consistency && own.consistency.sections) || []),
    ...((own.my_rules && own.my_rules.rules) || []).map(mr => ({ ...mr, id: 'my-' + mr.rule_id, name: '我的规则 / ' + mr.name })),
  ]
  const rows = [], seen = {}, byView = new Map()
  for (const r of blocks) {
    for (const it of r.items || []) {
      if (!it.anno || !ANNO_STATUSES.includes(it.status)) continue
      const loc = it.location || {}
      const oid = it.object_id || ''
      const k0 = `${r.id}|${oid}`
      seen[k0] = (seen[k0] || 0) + 1
      const cl = it.clause || {}
      const sug = it.suggestion || {}
      const placed = loc.view && loc.x != null && loc.y != null
      const item = shortItem(it.item || '', loc.rooms || '')
      const line1 = guessText(it.anno.line1)
      const row = { ...(it.brief ? { brief: it.brief } : {}), ...(it.notes ? { notes: it.notes } : {}), key: `${k0}|${seen[k0]}`, code: it.anno.code, group: it.anno.group, rule_id: r.id, rule_name: r.name, object_id: oid, nth: seen[k0], status: it.status,
        view: loc.view || '其他图面', floors: loc.floors || [], location: guessText(loc.text || ''), object: guessText(loc.rooms || it.item || ''), item: guessText(item), item_parts: guessParts(item),
        place: placeOf(loc.view || '其他图面', loc, loc.rooms || it.item || ''),
        line1, line1_parts: guessParts(line1), line2: it.anno.line2, line2_source: it.anno.line2_source, basis: cl.clause_id ? `${cl.standard_code} 第 ${cl.clause_id} 条` : '',
        clause_text: cl.text || '', suggestion: sug.available ? '有：' + sug.schemes.map(x => x.summary).join('；') : '无：' + (sug.reason || '未给出图形建议'), has_suggestion: !!sug.available,
        page_id: placed ? 'p' + Buffer.from(loc.view).toString('hex').slice(0, 10) : null }
      rows.push(row)
      if (placed) { if (!byView.has(loc.view)) byView.set(loc.view, []); byView.get(loc.view).push({ row, x: loc.x, y: loc.y, sug }) }
    }
  }
  let pageSeq = 0
  const pages = [...byView.entries()].map(([title, ms]) => {
    const xs = ms.map(m => m.x), ys = ms.map(m => m.y)
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys)
    const span = Math.max(x1 - x0, y1 - y0, 1), W = 1400, H = Math.round(Math.max(420, Math.min(1000, ((y1 - y0) / span) * 1240 + 160)))
    // 阶段 3 任务 ③：页面的世界坐标范围 box 与 scale（世界 mm → 页面像素）；第 k 页放在整套图画布上 x = k × 7500 起、宽 7000 mm 的位置（画布范围内）
    const pk = pageSeq++, pscale = W / 7000, pbox = [pk * 7500, 0, pk * 7500 + 7000, Math.round(H / pscale)]
    const X = x => 80 + ((x - x0) / span) * 1240, Y = y => H - 80 - ((y - y0) / span) * 1240
    const floors = [...new Set(ms.flatMap(m => m.row.floors))].sort((a, b) => a - b)
    const marks = ms.map(({ row, x, y, sug }) => {
      const cx = Math.round(X(x)), cy = Math.round(Y(y)), h = 18
      const ents = sug.available ? [{ d: `M${cx - h} ${cy + h + 8}L${cx + h} ${cy + h + 8}`, scheme: 1, text: '+100', x: cx - h, y: cy + h + 20 }] : []
      return { ...(row.brief ? { brief: row.brief } : {}), ...(row.notes ? { notes: row.notes } : {}), code: row.code, group: row.group, status: row.status, rule_id: row.rule_id, d: `M${cx - h} ${cy + h}L${cx - h} ${cy - h}L${cx + h} ${cy - h}L${cx + h} ${cy + h}Z`,
        x: cx + h, y: cy - h, cx, cy, line1: row.line1, line1_parts: row.line1_parts, line2: row.line2, entities: ents, label: row.code }
    })
    const merged = state.config.merge ? mergeMarks(marks) : marks.map(({ group, ...m }) => m)     // 合成显示（Q4）由 /__mock/config {merge: true} 打开，旧用例按逐处批注
    return { page_id: ms[0].row.page_id, title, floors, width: W, height: H, box: pbox, scale: pscale, base_url: `/api/drawing/check/${t.id}/annotations/${ms[0].row.page_id}.svg?w=${W}&h=${H}`, marks: merged }
  })
  const fb = t.feedback || {}
  const counts = { resolved: 0, unresolved: 0, disagree: 0, noted: 0 }
  Object.values(fb).forEach(f => { if (f.value in counts) counts[f.value] += 1 })
  const base = `/api/drawing/check/${t.id}`
  return { task_id: t.id, version: v, disclaimer: 'AI 可能会犯错，结果仅供参考。', unplaced: rows.filter(r => !r.page_id).length, explain: own.explain || {},
    plan_ai: { used: true, note: '本次使用了 AI 辅助识别（共 3 间房间）' }, feedback_counts: counts,
    downloads: Object.fromEntries(['annotations.pdf', 'annotations.dxf', 'checklist.xlsx', 'checklist.pdf'].map(k => [k, `${base}/export/${k}?version=${v}`])),
    rows: rows.map(r => ({ ...r, feedback: fb[r.key] || null })), pages, plan_views: planViewsOf(t, own, pages, v) }
}

/** 问题清单第二行的精简位置（与 drawing/revise/export.py place_of 一致）：占位图名不写；房间名后的"?"拆成 guess */
function floorText(fl) {
  if (!fl || !fl.length) return ''
  const a = [...fl].sort((x, y) => x - y)
  if (a.length === 1) return a[0] > 0 ? `${a[0]} 层` : `地下 ${-a[0]} 层`
  const runs = []
  let st = a[0]
  for (let i = 0; i < a.length; i++) { if (a[i + 1] !== a[i] + 1) { runs.push(a[i] !== st ? `${st}–${a[i]}` : `${st}`); st = a[i + 1] } }
  return runs.join('、') + ' 层'
}
/** 检查对象末尾括号里的房间与位置重复时去掉（与 drawing/revise/export.py short_item 一致） */
function shortItem(item, rooms) {
  const m = /^(.*\S)\s*（([^（）]*)）$/.exec(item || '')
  return m && rooms && m[2].replace(/\s/g, '') === rooms.replace(/\s/g, '') ? m[1] : item
}
const ROOM_SEP = /(\s*↔\s*|、|，|；)/
function placeOf(view, loc, obj) {
  const v = view && view !== '其他图面' && view !== '（全图，未识别视图图名）' ? view : ''
  const rooms = []
  for (const tok of (loc.rooms || '').split(ROOM_SEP)) {
    if (!tok) continue
    if (new RegExp('^' + ROOM_SEP.source + '$').test(tok)) rooms.push({ sep: tok.trim() || tok })
    else { const s = tok.trim(); rooms.push({ text: s.replace(/[?？]+$/, ''), guess: /[?？]$/.test(s) }) }
  }
  const out = { view: v, sheet: '', floors: floorText(loc.floors), rooms, axis: loc.axis || '' }
  if (!v && !out.floors && !rooms.length && !out.axis) out.rooms = obj ? [{ text: obj, guess: false }] : []
  return out
}

/** 平面功能格局图（前端打磨第二轮 P5，与 drawing/plan/layout.py views_payload 字段一致）：每张平面一项，图幅与同名批注页一致 */
const PLAN_LEGEND = [{ color: '#3a6ea5', text: '房间（确定）' }, { color: '#f4a261', text: '房间 / 门（推测）' }, { color: '#e63946', text: '未识别' }, { color: '#2a9d8f', text: '门（确定）' }]
function planViewsOf(t, own, pages, v) {
  const views = (own.overview && own.overview.views) || []
  return views.map((ov, i) => {
    const pg = pages.find(p => p.title === ov.title)
    const ok = ov.status === '可处理'
    const W = pg ? pg.width : 1400, H = pg ? pg.height : 700
    return { plan_id: `v${i + 1}`, title: ov.title, title_known: ov.title !== '（全图，未识别视图图名）', floors: ov.floors || [], status: ov.status, reason: ov.reason || '',
      page_id: pg ? pg.page_id : null, width: W, height: H, url: ok ? `/api/drawing/check/${t.id}/plan/v${i + 1}.svg?version=${v}&w=${W}&h=${H}` : null, legend: ok ? PLAN_LEGEND : [],
      // 前端打磨第三轮 Q3：房间名与面积（页面坐标），与模拟功能格局图的 5 间房间对应
      labels: ok ? [0, 1, 2, 3, 4].map(k => ({ x: 120 + k * 230 + 110, y: H / 2, name: k === 4 ? '卫生间' : `房间${k + 1}`, tag: k === 4 ? '（推测）' : '', area: `${(12.5 + k).toFixed(1)} m²`, color: k === 4 ? '#9c4a00' : '#1d3557' })) : [] }
  })
}

/** 标题行右侧的建筑信息小表（与 agent/drawing_api.py header_info 一致） */
function headerInfo(res, premise) {
  const bi = res.building_info || {}
  const eg = ((res.overview || {}).egress || {}).height || {}
  const SRC = { 用户提供: '用户提供', 文字: '图上读到', 图中文字: '图上读到', 推算: '推算' }
  let bh = null, src = '未识别', basis = ''
  if (bi.building_height_m != null && bi.building_height_source === '用户提供') { bh = bi.building_height_m; src = '用户提供'; basis = '已按你提供的信息修正' }
  else if (eg.value_m != null) { bh = eg.value_m; src = SRC[eg.source] || '图上读到'; basis = eg.basis || '' }
  else if (bi.building_height_m != null) { const s = bi.building_height_source || ''; bh = bi.building_height_m; src = s.startsWith('由标高推算') ? '推算' : (SRC[s] || '图上读到'); basis = s }
  const stair = (premise || {}).stair_type || ''
  const pa = { used: true, note: '本次使用了 AI 辅助识别（共 3 间房间）' }      // 与本模拟的 annotations.plan_ai 一致
  return { rows: [
    { key: 'storeys', label: '层数', value: bi.storeys != null ? `${bi.storeys} 层` : '未识别', source: '', user: (bi.user_fields || []).includes('storeys') },
    { key: 'building_height_m', label: '建筑高度', value: bh != null ? `${bh.toFixed(2)} m` : '未识别', source: src, basis, user: src === '用户提供' },
    { key: 'building_type', label: '建筑类型', value: (premise || {}).building_type || '住宅', source: '' },
    { key: 'stair_type', label: '楼梯类型', value: stair === '套内' || stair === '公共' ? `${stair}楼梯` : '不确定', source: '' },
    { key: 'plan_ai', label: 'AI 辅助识别', value: pa.used ? '已使用' : '未使用', source: '', basis: pa.note || '' },
  ] }
}

// ---------- HTTP ----------
const send = (res, status, body, headers = {}) => {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', ...headers })
  res.end(JSON.stringify(body))
}
const readBody = req => (req._bodyP ??= new Promise(ok => { let b = ''; req.on('data', c => (b += c)); req.on('end', () => { try { ok(b ? JSON.parse(b) : {}) } catch { ok({}) } }) }))      // 同一个请求读几次都返回同一份（阶段 5 的冲突检查先读一遍）
const cookieOf = req => Object.fromEntries((req.headers.cookie || '').split(';').map(s => s.trim().split('=')).filter(a => a[0]))
const sse = (event, data) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
const sleep = ms => new Promise(r => setTimeout(r, ms))

// 阶段 2：左栏、项目与窗口
const pjm = createProjects({ state, send, readBody, readRaw, clone })
const s3 = createStage3({ state, send, readBody, addVersion, dstate, taskPayload })
// 阶段 4：核对口径（只对文件名含"口径"的任务生效）
const s4 = createStage4({ state, send, readBody, dstate, addVersion, taskPayload })
const s5 = createStage5({ state, send, readBody, pjm, dstate, addVersion, viewer: () => state.curViewer || { uid: 'U001', username: 'lin_arch' } })
pjm.st.ext = s5.ext
pjm.st.canRenameDrawing = (pid, uploader) => {
  const me = state.curViewer || { uid: 'U001', username: 'lin_arch' }
  return s5.isProjectOwner(pid, me.uid) || !uploader || uploader === me.username
}
pjm.st.isTaskRunning = taskId => ['queued', 'running'].includes(dstate.tasks.get(taskId)?.status)
pjm.st.createDemoTask = () => {
  const t = newTask('me', '测试图纸.dwg', { stair_type: '公共', project: '新建', urban: true, building_type: '住宅' }, { status: 'done' })
  t.finished = t.created + 20
  return t.id
}
// 个人规范库（docs/个人规范库接口示例/）
const library = createLibrary({
  root, figDir: FIG_DIR, state, send, readBody, readRaw, parseMultipart, clone,
  getProjects: () => [...pjm.st.map.values()],
  getProjectRole: pid => s5.st5.projects.get(pid)?.viewerRole || 'owner',
  isAliveProject: pid => !!pjm.alive(pid),
})
// 阶段 6：规范时效（后台抓取状态与公告、/api/standards 的 notice、回答的 reg_notices）
const s6 = createStage6({ state, send, readBody, cookieOf })
// 阶段 7：我的规则（默认空，不改变任何既有接口）
const myRules = createMyRules({ state, dstate, pjm, s5, taskPayload, send, readBody })
s4.hooks.rule = s5.ruleExt
s4.hooks.note = s5.noteExt
Object.assign(s3.hooks, { layout: s4.decorateLayout, onConfirm: s4.onConfirm, onSkip: s4.onSkip })
{ const prev = s3.hooks.layout; s3.hooks.layout = (t, lay, v) => { prev?.(t, lay, v); s5.layoutHook(t, lay) } }       // 阶段 5：/layout 的 confirmed_by（接在阶段 4 的加工之后）

const STAGES = [['understand', '理解问题'], ['retrieve', '检索条文'], ['verify', '核对原文'], ['compose', '生成回答']]

const REQ_ID_RE = /^[A-Za-z0-9_-]{8,64}$/

async function chatStream(req, res, body) {
  if (body.request_id !== undefined && body.request_id !== null && !REQ_ID_RE.test(String(body.request_id))) {
    return send(res, 400, { code: 'invalid_request_id', detail: 'request_id 格式不合法' })
  }
  if (body.request_id && state.reqs.has(body.request_id)) {
    return send(res, 409, { code: 'duplicate_request', detail: '同一请求正在处理或已提交，请勿重复提交' })
  }
  const sid = body.session_id || 'mocksession'
  const msgText = String(body.message || '').trim()
  let free = false
  if (body.regenerate_of) {
    const prev = state.reqs.get(body.regenerate_of)
    if (prev && prev.owner === 'me' && prev.session_id === sid && prev.message === msgText && prev.cancelled && !prev.used) {
      prev.used = true
      free = true
    }
  }
  // 阶段 3 任务 ④：评论位置（只有图纸窗口接受；回复必须是本窗口里已有评论的第一轮；图纸已到期时按 410 提示）。校验在扣额度之前，与后端一致
  let anchor = null
  if (body.anchor) {
    const s0 = state.sessions.get(sid)
    const taskId = body.drawing_task_id || s0?.drawingTask
    const a = body.anchor
    if (!taskId) return send(res, 400, { code: 'anchor_not_allowed', detail: '只有图纸窗口里的评论才能带图上位置' })
    if (a.thread_id != null) {
      const root = s0?.turns.find(t => t.turn_id === a.thread_id && t.anchor && !t.anchor.thread_id)
      if (!root) return send(res, 400, { code: 'bad_thread', detail: '要回复的评论不存在，或不在这个窗口里' })
      anchor = { ...root.anchor, thread_id: a.thread_id }
    } else {
      const tk = dstate.tasks.get(taskId)
      if (tk?.expired || tk?.filesExpired) return send(res, 410, { code: 'expired', detail: '图纸文件已超过保留时长（24 小时）被删除，确认页面不可用' })
      if (a.view_id && !s3.viewIds().includes(a.view_id)) return send(res, 400, { code: 'bad_anchor', detail: '评论位置所在的视图不在这份图纸里' })
      if (a.kind === 'stroke' && (!Array.isArray(a.stroke) || a.stroke.length < 2 || a.stroke.length > 500)) return send(res, 400, { code: 'bad_anchor', detail: '画笔标注至少要有两个点，最多 500 个点' })
      const loc = s3.locate(a)
      anchor = { view_id: a.view_id ?? null, x: a.x, y: a.y, kind: a.kind || 'point', ...(a.stroke ? { stroke: a.stroke } : {}), object: loc.object, view_title: loc.view_title }
    }
  }
  if (!free && !state.config.local && state.used >= state.limit) return send(res, 429, { code: 'daily_limit', detail: `今天的提问次数已用完（每个邀请码每天最多 ${state.limit} 条），北京时间明天零点恢复。`, ...quota() })
  if (body.drawing_task_id && dstate.tasks.get(body.drawing_task_id)?.owner !== 'me') return send(res, 404, EX.notFound)
  if (!free) state.used += 1
  const reqEntry = body.request_id ? { owner: 'me', session_id: sid, message: msgText, cancelled: false, used: false, done: false } : null
  if (reqEntry) state.reqs.set(body.request_id, reqEntry)
  let closed = false
  req.on('close', () => { closed = true })
  res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no' })
  res.write(sse('accepted', { session_id: sid, ...quota() }))
  const cfg = state.config
  if (anchor && cfg.commentFail) { if (reqEntry) reqEntry.done = true; res.write(sse('error', { code: 'server_error', message: '这一轮处理出错，请稍后重试' })); return res.end() }
  if (cfg.queue) {
    res.write(sse('queued', { position: 1, message: '当前使用人数较多，请稍候' }))
    await sleep(900)
    res.write(sse('started', {}))
  }
  const ses0 = state.sessions.get(sid) || { owner: 'me', deleted: false, turns: [] }
  state.sessions.set(sid, ses0)
  const dfx = drawingFx(body, ses0, sid)
  state.chats = state.chats || []
  state.chats.push({ message: body.message, scope: body.scope ?? null, session_id: body.session_id, project_id: body.project_id ?? null, request_id: body.request_id ?? null, regenerate_of: body.regenerate_of ?? null, drawing_task_id: body.drawing_task_id ?? null, anchor: body.anchor ?? null })
  const fx = dfx || library.chatFx(body, pick, clauseMissing)
  if (fx.error) { if (reqEntry) reqEntry.done = true; res.write(sse('error', { code: 'server_error', message: '这一轮处理出错，请稍后重试' })); return res.end() }
  let committed = false
  const commitTurn = () => {
    if (committed) return
    committed = true
    fx.session_id = sid
    fx.turn_id = ++state.turn
    fx.original_question = body.message
    if (fx.project_info && Object.keys(fx.project_info).length) { state.sawProject = true; state.projects[sid] = fx.project_info }
    const ses = state.sessions.get(sid) || { owner: 'me', deleted: false, turns: [] }
    state.sessions.set(sid, ses)
    ses.updated = Date.now() / 1000
    pjm.onChat(sid, body, ses.turns.length > 0)
    pjm.decorateChat(fx, sid)
    s6.decorateChat(fx)
    const chgRes = anchor && !fx.error ? s4.applyFor(dstate.tasks.get(body.drawing_task_id || ses.drawingTask), anchor, body.message) : null
    if (chgRes) {
      fx.answer = chgRes.answer
      fx.answer_mode = 'DRAWING'
      fx.drawing = { task_id: body.drawing_task_id || ses.drawingTask, tool: 'drawing_apply_change', status: 'ok', version: chgRes.applied_change.version, awaiting_confirmation: false }
      fx.structured = { kind: 'drawing', text: chgRes.answer, ...fx.drawing }
      fx.applied_change = chgRes.applied_change
    }
    if (anchor && !fx.error && !chgRes) {
      myRules.decorateCommentChat(fx, body.message, anchor, body.drawing_task_id || ses.drawingTask)
    }
    ses.turns.push({ turn_id: fx.turn_id, turn_index: ses.turns.length, created_at: ses.updated, user_message: body.message, answer: fx.answer, answer_mode: fx.answer_mode, result: clone(fx), legacy: false, feedback: null, ...(anchor ? { anchor } : {}), _authorUid: state.curViewer?.uid || 'U001' })
  }
  if (reqEntry) reqEntry.commit = commitTurn
  const skip = fx.answer_mode === 'CLARIFY' || fx.answer_mode === 'CHAT' || fx.answer_mode === 'OUTLINE' ? ['verify'] : []
  const t0 = Date.now()
  const emit = (i, status) => res.write(sse('stage', { stage: STAGES[i][0], label: STAGES[i][1], status, elapsed_s: Math.round((Date.now() - t0) / 100) / 10 }))
  for (let i = 0; i < 4 && !closed && !reqEntry?.cancelled; i++) {
    if (skip.includes(STAGES[i][0]) || (fx.answer_mode === 'GET_CLAUSE' && STAGES[i][0] === 'verify')) { emit(i, 'skipped'); continue }
    emit(i, 'start')
    if (cfg.hold && i === 1) await new Promise(r => state.holdWaiters.push(r))      // 测试"等待中 / 停止生成"：停在第 2 阶段，直到 /__mock/release 或客户端断开
    if (closed || reqEntry?.cancelled) { if (reqEntry) reqEntry.done = true; return }
    await sleep(cfg.stageDelayMs ?? 120)
    emit(i, 'done')
  }
  if (closed || reqEntry?.cancelled) { if (reqEntry) reqEntry.done = true; return }
  commitTurn()
  if (reqEntry) reqEntry.done = true
  if (anchor) fx.anchor = anchor
  res.write(sse('result', fx))
  res.end()
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host}`)
  const p = url.pathname
  try {
    if (!HAS_DRAWING_RESULT && (/^\/api\/drawing\/(?:check\/|window\/)/.test(p) || p === '/api/drawing/open')) return send(res, 404, { code: 'example_unavailable', detail: '公开副本没有图纸检查结果示例数据' })
    // 控制接口
    if (p === '/__mock/library' && req.method === 'POST') return send(res, 200, library.seed(await readBody(req)))
    if (p === '/__mock/library-share' && req.method === 'POST') return send(res, 200, library.seedShare(await readBody(req)))
    if (p === '/__mock/project' && req.method === 'POST') return send(res, 200, pjm.seed(await readBody(req)))
    if (p === '/__mock/demo' && req.method === 'POST') {
      const b = await readBody(req)
      if ('unavailable' in b) pjm.st.demoUnavailable = !!b.unavailable
      if ('resetDelayMs' in b) pjm.st.demoResetDelayMs = Number(b.resetDelayMs) || 0
      if ('template' in b) pjm.st.demoTemplate = b.template
      return send(res, 200, { ok: true })
    }
    if (p === '/__mock/stage5' && req.method === 'POST') return send(res, 200, s5.seed(await readBody(req)))      // 阶段 5：成员、操作记录、确认人、给出人的播种
    if (p === '/__mock/stage6' && req.method === 'POST') return send(res, 200, s6.seed(await readBody(req)))      // 阶段 6：播种抓取状态、公告、最近核对时间、回答里的提示
    if (p === '/__mock/stage6' && req.method === 'GET') return send(res, 200, s6.st.log)
    if (p === '/__mock/my-rules' && req.method === 'POST') return send(res, 200, myRules.seed(await readBody(req))) // 阶段 7：播种我的规则、项目勾选、结果与过期任务
    if (p === '/__mock/my-rules' && req.method === 'GET') return send(res, 200, myRules.st.log)
    if (p === '/__mock/stale' && req.method === 'POST') return send(res, 200, s5.arm(await readBody(req)))      // 阶段 5：让下一次提交返回 409 stale_version
    if (p === '/__mock/rules' && req.method === 'POST') return send(res, 200, s4.seed(await readBody(req)))      // 阶段 4：播种核对口径
    if (p === '/__mock/memory' && req.method === 'POST') return send(res, 200, pjm.seedMem(await readBody(req)))
    if (p === '/__mock/chat-effects' && req.method === 'POST') return send(res, 200, pjm.setChatEffects(await readBody(req)))
    if (p === '/__mock/reset') { resetState(); resetDrawing(); library.reset(); pjm.reset(); s5.reset(); s6.reset(); myRules.reset(); state.chats = []; state.tokens.clear(); state.sawProject = false; return send(res, 200, { ok: true }) }
    if (p === '/__mock/regbuild' && req.method === 'POST') { Object.assign(state.regbuild, await readBody(req)); return send(res, 200, state.regbuild) }
    if (p === '/__mock/update' && req.method === 'POST') { Object.assign(state.update, await readBody(req)); return send(res, 200, state.update) }
    if (p === '/__mock/update' && req.method === 'GET') return send(res, 200, state.update)
    if (p === '/__mock/config') { Object.assign(state.config, await readBody(req)); if (state.config.limit != null) state.limit = state.config.limit; return send(res, 200, state.config) }
    if (p === '/__mock/release') { state.holdWaiters.splice(0).forEach(r => r()); return send(res, 200, { ok: true }) }
    if (p === '/__mock/drawing' && req.method === 'POST') {      // 测试用：播种任务 { name, status, created_ago_s, owner, recheck, expired, premise } 或 { expire: id } / { release: true }
      const b = await readBody(req)
      if (b.expire) { const t = dstate.tasks.get(b.expire); if (t) t.expired = true; return send(res, 200, { ok: true }) }
      const t = newTask(b.owner || 'me', b.name || 'seed.dwg', b.premise || { stair_type: '公共', project: '新建', urban: true, building_type: '住宅' },
        { id: b.id, status: b.status || 'done', created: nowS() - (b.created_ago_s || 0), recheck: !!b.recheck, expired: !!b.expired, filesExpired: !!b.files_expired })
      t.finished = t.created + 20
      return send(res, 200, { task_id: t.id })
    }
    if (p === '/__mock/state') return send(res, 200, { chats: state.chats || [], cancels: state.cancels || [], library: { uploads: library.state.uploads, patches: library.state.patches, confirms: library.state.confirms, retries: library.state.retries, reocrs: library.state.reocrs, deletes: library.state.deletes, figs: library.state.figs, shareSaves: library.state.shareSaves, docs: [...library.state.docs.values()].map(d => ({ id: d.id, name: d.name, template: d.template, confirmed: d.confirmed, info: d.info })) }, feedback: state.feedback, used: state.used, projects: state.projects, resolutions: state.resolutionLog, rechecks: state.rechecks || [], opens: dstate.opens, figs: dstate.figs, plans: dstate.plans, s3: s3.st3, s4: s4.st4, drawing: [...dstate.tasks.values()].map(t => ({ id: t.id, name: t.name, status: t.status, scenario: t.scenario, premise: t.premise, uploaded: t.uploaded, latest: t.latest })), sessions: [...state.sessions.entries()].map(([id, v]) => ({ id, drawingTask: v.drawingTask || null, projectId: v.projectId || null, kind: v.kind || 'qa', deleted: !!v.deleted })), s5: s5.st5.log, s6: s6.st.log, pj: { moves: pjm.st.moves, deletes: pjm.st.deletes, resets: pjm.st.resets, memOps: pjm.st.memOps, exports: pjm.st.exports } })

    const local = !!state.config.local
    const providers = { qwen: 'QWEN', deepseek: 'DEEPSEEK', glm: 'GLM' }
    const keysRequired = state.config.keysRequired || ['deepseek', 'glm']
    const keysReady = Object.fromEntries(Object.entries(providers).map(([name, prefix]) => [name, !!state.localSettings[prefix + '_API_KEY']]))
    if (p === '/api/health') {
      const rb = state.regbuild
      if (local && rb.restarting) {
        rb.restartPolls += 1
        if (rb.restartPolls === 1) return send(res, 502, { code: 'restarting', detail: '服务重启中' })
        rb.restarting = false
        rb.status = 'idle'
        rb.phase = 'idle'
        rb.boot_id = 'boot-' + (rb.restartPolls + 1)
        state.config.regulations = {
          source: '本地生成',
          books_total: 13,
          books_ready: 1,
          missing: ['GB 55035-2023'],
          missing_names: ['城乡历史文化保护利用项目规范'],
          grades: {},
        }
      }
      const upd = state.update
      if (local && upd.status === 'restarting') {
        upd.restartPolls += 1
        if (upd.restartPolls === 1) return send(res, 502, { code: 'restarting', detail: '服务重启中' })
        upd.boot_id = 'upd-boot-' + (upd.restartPolls + 1)
        if (upd.startMode === 'rollback') {
          upd.status = 'idle'
          upd.phase = 'idle'
          upd.last_result = { ok: false, restored_version: state.config.version || '0.1.0', message: `更新失败，已恢复为 ${state.config.version || '0.1.0'}`, detail: '模拟替换失败' }
        } else {
          state.config.version = upd.target_version || upd.latestVersion || '0.1.1'
          upd.status = 'idle'
          upd.phase = 'idle'
          upd.last_result = null
        }
      }
      return send(res, 200, { status: 'ok', version: state.config.version || '0.1.0', mock: true, mode: local ? 'local' : 'online', keys_required: keysRequired, keys_ready: keysReady,
        regulations: state.config.regulations || { source: '内部已校对', books_total: 13, books_ready: 13, missing: [], missing_names: [], grades: {} } })
    }
    const updateStepsFor = (rt, isLocal) => {
      if (!isLocal) {
        if (rt === 'docker') {
          return { command: 'git pull\ndocker compose up -d --build', steps: ['在服务器项目目录执行 git pull（或重新下载新版代码解压，保留 .env 与 data/）', '执行 docker compose up -d --build 重新构建并启动', '数据与规范库保存在 data/ 目录中不会丢失，更新前建议先备份数据库'] }
        }
        return { command: 'git pull\n.venv/bin/python -m pip install -r requirements.txt\ncd web && npm ci && npm run build', steps: ['在项目目录执行 git pull 拉取最新代码', '安装更新后的依赖', '在 web/ 目录重新构建前端', '重启后端服务'] }
      }
      if (rt === 'release') return { command: '', steps: ['点击下方“一键更新”按钮，程序会自动下载、校验 SHA-256、备份旧版并替换后重启'] }
      if (rt === 'docker') return { command: 'docker compose -f docker-compose.local.yml pull\ndocker compose -f docker-compose.local.yml up -d', steps: ['在项目目录执行 git pull（或重新下载新版代码解压，保留原有 data/ 目录）', '执行 docker compose -f docker-compose.local.yml up -d --build 重新构建并启动', '数据与规范库在 data/ 目录中不会丢失'] }
      return { command: '', steps: ['关闭程序后运行根目录的 更新.bat（macOS / Linux：./update.sh）', '更新脚本会自动更新代码、补装依赖并重建前端，agent_data/ 与 data/ 中的数据不受影响'] }
    }
    if (p === '/api/update/check' && req.method === 'GET') {
      if (!local) {
        const adm = s6.adminInfo(req)
        if (adm) {
          if (adm.role !== 'owner') return send(res, 403, { code: 'owner_only', detail: '仅主管理员可操作' })
        } else {
          const hasUser = !!state.tokens.get(cookieOf(req).session_token)
          if (hasUser) return send(res, 404, { code: 'not_found', detail: '接口不存在' })
          return send(res, 401, { code: 'unauthorized', detail: '请先登录管理后台' })
        }
      }
      const u = state.update
      u.checkCalls += 1
      const curVer = state.config.version || '0.1.0'
      const rt = local ? u.runtime : (u.runtime === 'release' ? 'docker' : u.runtime)
      const canAuto = local && (rt === 'release' || (rt === 'docker' && u.dockerAuto))
      if (local && rt === 'docker' && u.dockerAuto && ['failed', 'completed'].includes(u.status)) {
        Object.assign(u, { status: 'idle', phase: 'idle', target_version: '', error: '', message: '', last_result: null })
      }
      const steps = updateStepsFor(rt, local)
      if (u.checkMode === 'fail') {
        return send(res, 200, { ok: false, message: '检查失败，请稍后再试，或到 GitHub Releases 页面查看', current_version: curVer, runtime: rt, can_auto_update: canAuto, release_url: 'https://github.com/barrywellsallen-max/ArchProof/releases', update_steps: steps })
      }
      if (u.checkMode === 'latest') {
        return send(res, 200, { ok: true, current_version: curVer, latest_version: curVer, tag_name: 'v' + curVer, has_update: false, version_status: 'up_to_date', published_at: u.publishedAt, release_notes: '', release_url: `https://github.com/barrywellsallen-max/ArchProof/releases/tag/v${curVer}`, asset: null, runtime: rt, can_auto_update: canAuto, update_steps: steps })
      }
      if (u.checkMode === 'unknown') {
        return send(res, 200, { ok: true, current_version: curVer, latest_version: 'nightly', tag_name: 'nightly', has_update: null, version_status: 'unknown', published_at: u.publishedAt, release_notes: '', release_url: 'https://github.com/barrywellsallen-max/ArchProof/releases/tag/nightly', asset: null, runtime: rt, can_auto_update: canAuto, update_steps: steps })
      }
      return send(res, 200, {
        ok: true,
        current_version: curVer,
        latest_version: u.latestVersion,
        tag_name: u.tagName || ('v' + u.latestVersion),
        has_update: curVer !== u.latestVersion,
        version_status: curVer !== u.latestVersion ? 'update_available' : 'up_to_date',
        published_at: u.publishedAt,
        release_notes: u.releaseNotes,
        release_url: `https://github.com/barrywellsallen-max/ArchProof/releases/tag/${u.tagName || ('v' + u.latestVersion)}`,
        asset: { name: `archproof-local-${u.latestVersion}-win64.zip`, download_url: `https://github.com/barrywellsallen-max/ArchProof/releases/download/v${u.latestVersion}/archproof-local-${u.latestVersion}-win64.zip`, size: u.total_bytes, sha256: 'a'.repeat(64) },
        runtime: rt,
        can_auto_update: canAuto,
        update_steps: steps,
      })
    }
    if (p.startsWith('/api/local/update')) {
      if (!local) return send(res, 404, { code: 'not_local_mode', detail: '仅本地模式提供一键更新' })
      const u = state.update
      const curVer = state.config.version || '0.1.0'
      const snap = () => ({
        boot_id: u.boot_id,
        current_version: curVer,
        runtime: u.runtime,
        can_auto_update: (u.runtime === 'release' || (u.runtime === 'docker' && u.dockerAuto)),
        status: u.status,
        phase: u.phase,
        target_version: u.target_version,
        downloaded_bytes: u.downloaded_bytes,
        total_bytes: u.total_bytes,
        percent: u.percent,
        message: u.message,
        error: u.error,
        last_result: u.last_result,
        leftover_warning: u.leftover_warning || '',
        update_steps: updateStepsFor(u.runtime, true),
      })
      if (p === '/api/local/update/status' && req.method === 'GET') {
        if (u.runtime === 'docker' && u.status === 'completed' && u.target_version === curVer) {
          return send(res, 200, { ...snap(), status: 'idle', phase: 'idle', target_version: '', error: '', message: '', last_result: null })
        }
        if (['downloading', 'verifying', 'preparing'].includes(u.status)) {
          u.polls += 1
          if (u.startMode === 'fail' && u.polls >= 1) {
            u.status = 'failed'
            u.phase = 'failed'
            u.error = u.failError || '安装包 SHA-256 校验不一致，已中止更新，请到 GitHub Releases 页面手动下载'
            u.message = ''
          } else if (u.startMode !== 'hold') {
            if (u.polls === 1) {
              u.status = 'verifying'
              u.phase = 'verifying'
              u.downloaded_bytes = u.total_bytes
              u.percent = 100
              u.message = '正在校验安装包 SHA-256…'
            } else if (u.polls === 2) {
              u.status = 'preparing'
              u.phase = 'preparing'
              u.message = '正在解压并校验更新包结构…'
            } else if (u.polls >= 3) {
              u.status = 'restarting'
              u.phase = 'restarting'
              u.message = `更新包 v${u.target_version} 已准备就绪，程序正在重启…`
            }
          }
        }
        return send(res, 200, snap())
      }
      if (p === '/api/local/update/start' && req.method === 'POST') {
        if (u.runtime !== 'release' && !(u.runtime === 'docker' && u.dockerAuto)) return send(res, 400, { code: 'not_release_runtime', detail: '仅发布包运行方式支持一键更新' })
        u.status = 'downloading'
        u.phase = 'downloading'
        u.target_version = u.latestVersion
        u.downloaded_bytes = Math.floor(u.total_bytes * 0.4)
        u.percent = 40
        u.message = `正在下载 v${u.latestVersion}…`
        u.error = ''
        u.last_result = null
        u.polls = 0
        u.restartPolls = 0
        return send(res, 200, snap())
      }
      if (p === '/api/local/update/cancel' && req.method === 'POST') {
        u.status = 'cancelled'
        u.phase = 'cancelled'
        u.message = '已取消更新'
        u.error = ''
        return send(res, 200, { ok: true, ...snap() })
      }
      return send(res, 404, { code: 'not_found' })
    }
    if (p.startsWith('/api/local/regbuild')) {
      if (!local) return send(res, 404, { code: 'not_local_mode' })
      const rb = state.regbuild
      const snap = () => ({
        boot_id: rb.boot_id,
        status: rb.status,
        phase: rb.phase,
        batch_id: rb.batch_id,
        started_at: rb.started_at,
        finished_at: rb.finished_at,
        elapsed_s: rb.started_at ? Math.max(1, Math.round((rb.finished_at || nowS()) - rb.started_at)) : 0,
        total: rb.total,
        current: rb.current,
        current_book: rb.current_book,
        identified: rb.identified,
        catalog_total: rb.catalog_total,
        missing_books: rb.missing_books,
        books: rb.books,
        reports: rb.reports,
        logs: rb.logs,
        error: rb.error,
        can_auto_restart: rb.can_auto_restart,
        restarting: rb.restarting,
      })
      if (p === '/api/local/regbuild/upload' && req.method === 'POST') {
        if (rb.status === 'running') return send(res, 409, { code: 'regbuild_running', detail: '规范库正在生成中' })
        const chunks = []
        for await (const c of req) chunks.push(c)
        const raw = Buffer.concat(chunks).toString('utf-8')
        const names = [...raw.matchAll(/filename="([^"]+)"/g)].map(m => m[1])
        if (!rb.batch_id) rb.batch_id = 'batch_mock_01'
        for (const n of names) {
          if (/\.pdf$/i.test(n) && !rb.files.some(f => f.name === n)) rb.files.push({ name: n, size: 1024 * 120 })
        }
        return send(res, 200, { batch_id: rb.batch_id, files: rb.files, total_size: rb.files.reduce((a, b) => a + b.size, 0), skipped: [] })
      }
      if (p === '/api/local/regbuild/start' && req.method === 'POST') {
        if (!keysReady.glm) return send(res, 400, { code: 'keys_missing', detail: '请先在设置中填写智谱 API Key' })
        if (rb.status === 'running') return send(res, 409, { code: 'regbuild_running', detail: '规范库正在生成中' })
        rb.status = 'running'
        rb.phase = 'building'
        rb.started_at = nowS()
        rb.finished_at = null
        rb.polls = 0
        rb.restartPolls = 0
        rb.restarting = false
        rb.error = ''
        rb.books = []
        rb.reports = []
        rb.identified = []
        let matchedName = ''
        for (const f of rb.files) {
          if (/旧版/.test(f.name)) {
            rb.identified.push({ file: f.name, status: 'skipped', dirname: '', code: '', name: '', how: '', reason: '版次与配方不同（配方为 2018 年版），请换对应版次的 PDF，或用个人规范库上传' })
          } else if (/未知/.test(f.name)) {
            rb.identified.push({ file: f.name, status: 'skipped', dirname: '', code: '', name: '', how: '', reason: '不在 13 本清单内，请用个人规范库上传' })
          } else if (!matchedName) {
            matchedName = f.name
            rb.identified.push({ file: f.name, status: 'matched', dirname: 'GB50016-2014', code: 'GB 50016-2014（2018年版）', name: '建筑设计防火规范', how: '封面编号', reason: '' })
          } else {
            rb.identified.push({ file: f.name, status: 'duplicate', dirname: 'GB50016-2014', code: 'GB 50016-2014（2018年版）', name: '建筑设计防火规范', how: '封面编号', reason: '同一本规范有多份 PDF，只使用第一份' })
          }
        }
        if (!matchedName) {
          matchedName = '随便起的名字.pdf'
          rb.identified.push({ file: matchedName, status: 'matched', dirname: 'GB50016-2014', code: 'GB 50016-2014（2018年版）', name: '建筑设计防火规范', how: '封面编号', reason: '' })
        }
        rb.missing_books = [
          { dirname: 'GB55035-2023', code: 'GB 55035-2023', name: '城乡历史文化保护利用项目规范', optional: false },
          { dirname: 'GB50340-2016', code: 'GB 50340-2016', name: '老年人居住建筑设计规范', optional: true },
        ]
        rb.total = 1
        rb.current = 1
        rb.current_book = { dirname: 'GB50016-2014', code: 'GB 50016-2014（2018年版）', name: '建筑设计防火规范', stage: '识别中' }
        rb.logs = ['[识别] 开始识别 PDF 文件', `[识别] ${matchedName} -> GB50016-2014 《建筑设计防火规范》`, '[进度] 1/1 GB50016-2014 识别中']
        return send(res, 200, snap())
      }
      if (p === '/api/local/regbuild/status' && req.method === 'GET') {
        if (rb.status === 'running') {
          rb.polls += 1
          if (rb.mode === 'fail' && rb.polls >= 1) {
            rb.status = 'failed'
            rb.phase = 'failed'
            rb.finished_at = nowS()
            rb.current_book = null
            rb.error = rb.failError || '建索引失败（TimeoutError），可重跑续建'
            rb.logs.push('[失败] 建索引超时，已保留缓存')
          } else if (rb.mode === 'success' && rb.polls >= 2) {
            rb.status = 'done'
            rb.phase = 'done'
            rb.finished_at = nowS()
            rb.current_book = null
            rb.books = [{
              dirname: 'GB50016-2014',
              code: 'GB 50016-2014（2018年版）',
              name: '建筑设计防火规范',
              how: '封面编号',
              clause_count: 10,
              grades: { 一致: 8, 数值一致: 1, 数值不一致: 0, 缺失: 1 },
            }]
            rb.reports = ['生成报告_mock.md', '生成报告_mock.xlsx']
            rb.logs.push('[完成] 1/1 GB50016-2014 一致 8 / 数值一致 1 / 数值不一致 0 / 缺失 1', '[进度] 正在建索引')
            rb.restarting = !!rb.can_auto_restart
          }
        }
        return send(res, 200, snap())
      }
      if (p === '/api/local/regbuild/cancel' && req.method === 'POST') {
        rb.status = 'cancelled'
        rb.phase = 'cancelled'
        rb.finished_at = nowS()
        rb.current_book = null
        rb.restarting = false
        rb.logs.push('[取消] 用户取消了生成任务')
        return send(res, 200, { ok: true, ...snap() })
      }
      return send(res, 404, { code: 'not_found' })
    }
    if (p.startsWith('/api/local/')) {
      if (!local) return send(res, 404, { code: 'not_local_mode' })
      if (p.endsWith('/test')) return send(res, 200, Object.fromEntries(Object.keys(providers).map(name => [name, { ok: keysReady[name], error: '', skipped: !keysReady[name] }])))
      if (req.method === 'PUT') {
        Object.assign(state.localSettings, await readBody(req))
      }
      const defaults = { QWEN_BASE_URL: 'https://dashscope.aliyuncs.com/compatible-mode/v1', DEEPSEEK_BASE_URL: 'https://api.deepseek.com', GLM_BASE_URL: 'https://open.bigmodel.cn/api/paas/v4' }
      const items = {}
      for (const prefix of Object.values(providers)) for (const suffix of ['_API_KEY', '_BASE_URL']) {
        const name = prefix + suffix, value = state.localSettings[name] || defaults[name] || ''
        items[name] = { set: !!value, hint: suffix === '_API_KEY' && value ? '…' + value.slice(-4) : '', source: state.localSettings[name] ? 'settings' : defaults[name] ? 'default' : 'none', editable: true, ...(suffix === '_BASE_URL' ? { value } : {}) }
      }
      return send(res, 200, { mode: 'local', file: 'C:/Users/demo/local_settings.json', items })
    }
    if (local && (p === '/api/login' || p === '/api/logout' || p.startsWith('/api/auth/') || p.startsWith('/api/admin/'))) return send(res, 404, { code: 'local_mode' })
    if (local && req.method === 'POST' && ['/api/chat', '/api/chat/stream', '/api/drawing/check'].includes(p) && keysRequired.some(name => !keysReady[name])) return send(res, 400, { code: 'keys_missing', detail: '请先在设置中填写 API Key' })
    const normUser = s => String(s || '').trim().normalize('NFKC').toLowerCase()
    const issueMockToken = uid => {
      const token = 'mock-' + Math.random().toString(36).slice(2)
      state.tokens.set(token, uid)
      return token
    }
    if (p === '/api/auth/login' && req.method === 'POST') {
      const b = await readBody(req)
      const u = normUser(b.username)
      const pw = String(b.password || '')
      const existing = state.users.get(u)
      // 阶段 5 任务 ①：登录只登录已有账号，不再自动注册；用户名不存在与密码错误同一返回
      if (!existing || pw !== existing.password) {
        return send(res, 401, { code: 'wrong_credentials', detail: '用户名或密码不正确' })
      }
      if (existing.disabled) {
        return send(res, 403, { code: 'account_disabled', detail: '账号已停用，请联系管理员。' })
      }
      const token = issueMockToken(existing.uid)
      return send(res, 200, {
        ok: true, created: false, need_secq: !existing.secq_answer, must_change: !!existing.must_change,
        uid: existing.uid, username: existing.username, ...quota(),
      }, { 'Set-Cookie': `session_token=${token}; HttpOnly; Path=/; SameSite=Lax` })
    }
    if (p === '/api/auth/register' && req.method === 'POST') {
      const b = await readBody(req)
      const u = normUser(b.username)
      const pw = String(b.password || '')
      if (!u || !/^[A-Za-z0-9_\u4e00-\u9fff]{3,20}$/.test(u)) {
        return send(res, 400, { code: 'invalid_input', detail: '用户名需为 3–20 位字母、数字、下划线或中文' })
      }
      if (['local', 'admin'].includes(u)) {
        return send(res, 400, { code: 'invalid_input', detail: '该用户名不可注册，请换一个用户名' })
      }
      if (pw.length < 8) {
        return send(res, 400, { code: 'invalid_input', detail: '密码至少 8 位' })
      }
      const taken = state.users.get(u)
      if (taken) return send(res, 409, { code: 'username_taken', detail: `用户名「${taken.username}」已被使用，请换一个` })
      const uid = 'U' + String(++state.userSeq).padStart(3, '0')
      const user = { uid, username: u, password: pw, secq: null, secq_answer: null, must_change: false, disabled: false }
      state.users.set(u, user)
      const token = issueMockToken(uid)
      return send(res, 200, {
        ok: true, created: true, need_secq: true, must_change: false,
        uid, username: u, ...quota(),
      }, { 'Set-Cookie': `session_token=${token}; HttpOnly; Path=/; SameSite=Lax` })
    }
    if (p === '/api/auth/secq' && req.method === 'GET') {
      const u = normUser(url.searchParams.get('username'))
      if (!u) return send(res, 400, { code: 'invalid_username', detail: '请输入用户名' })
      const user = state.users.get(u)
      if (user && user.secq && user.secq_answer) return send(res, 200, { question: user.secq })
      const idx = [...u].reduce((acc, ch) => (acc * 31 + ch.charCodeAt(0)) >>> 0, 7) % PRESET_SECQS.length
      return send(res, 200, { question: PRESET_SECQS[idx] })
    }
    if (p === '/api/auth/reset' && req.method === 'POST') {
      const b = await readBody(req)
      const u = normUser(b.username)
      const ans = normUser(b.answer)
      const npw = String(b.new_password || '')
      const user = state.users.get(u)
      if (!user || !user.secq_answer || user.secq_answer !== ans) {
        return send(res, 401, { code: 'reset_failed', detail: '用户名或答案不正确。' })
      }
      if (user.disabled) return send(res, 403, { code: 'account_disabled', detail: '账号已停用，请联系管理员。' })
      if (npw.length < 8) return send(res, 400, { code: 'invalid_password', detail: '密码至少 8 位' })
      user.password = npw
      user.must_change = false
      for (const [tk, ownerUid] of [...state.tokens.entries()]) if (ownerUid === user.uid) state.tokens.delete(tk)
      const token = issueMockToken(user.uid)
      return send(res, 200, {
        ok: true, uid: user.uid, username: user.username, need_secq: false, must_change: false, ...quota(),
      }, { 'Set-Cookie': `session_token=${token}; HttpOnly; Path=/; SameSite=Lax` })
    }
    if (p === '/api/logout' || p === '/api/auth/logout') {
      state.tokens.delete(cookieOf(req).session_token)
      return send(res, 200, { ok: true }, { 'Set-Cookie': 'session_token=; Max-Age=0; Path=/' })
    }

    { const r = await s6.adminRoutes(req, res, p, url); if (r !== null) return r }      // 阶段 6：后台（独立的管理员 Cookie，不走用户登录）
    const curToken = cookieOf(req).session_token
    const authedUid = state.tokens.get(curToken)
    const authedUser = authedUid ? [...state.users.values()].find(x => x.uid === authedUid && !x.disabled) : null
    const authed = local || !!authedUser
    state.curViewer = authedUser ? { uid: authedUser.uid, username: authedUser.username } : null
    if ((p.startsWith('/api/') || p.startsWith('/figures/')) && !authed) return send(res, 401, { code: 'unauthorized', detail: '未登录或登录已过期，请重新登录。' })

    if (!local && authedUser) {
      if (p === '/api/auth/password' && req.method === 'POST') {
        const b = await readBody(req)
        const oldPw = String(b.old_password || '')
        const newPw = String(b.new_password || '')
        if (!authedUser.must_change && oldPw !== authedUser.password) {
          return send(res, 401, { code: 'wrong_password', detail: '当前密码不正确。' })
        }
        if (newPw.length < 8) return send(res, 400, { code: 'invalid_password', detail: '密码至少 8 位' })
        authedUser.password = newPw
        authedUser.must_change = false
        for (const [tk, ownerUid] of [...state.tokens.entries()]) if (ownerUid === authedUser.uid && tk !== curToken) state.tokens.delete(tk)
        return send(res, 200, { ok: true, uid: authedUser.uid, username: authedUser.username, must_change: false, need_secq: !authedUser.secq_answer })
      }
      if (p === '/api/auth/secq' && req.method === 'POST') {
        if (authedUser.must_change) return send(res, 428, { code: 'must_change', detail: '请先完成账号设置。' })
        const b = await readBody(req)
        const q = String(b.question || '').trim()
        const a = normUser(b.answer)
        if (!q || q.length > 50) return send(res, 400, { code: 'invalid_secq', detail: '密保问题需为 1–50 个字' })
        if (!a) return send(res, 400, { code: 'invalid_secq', detail: '密保答案不能为空' })
        authedUser.secq = q
        authedUser.secq_answer = a
        return send(res, 200, { ok: true })
      }
      if (p !== '/api/me' && !p.startsWith('/api/auth/')) {
        if (authedUser.must_change) return send(res, 428, { code: 'must_change', detail: '请先完成账号设置。' })
        if (!authedUser.secq_answer) return send(res, 428, { code: 'need_secq', detail: '请先完成账号设置。' })
      }
    }

    if (p === '/figures/' || p.startsWith('/figures/')) {
      const f = path.join(FIG_DIR, decodeURIComponent(p.slice('/figures/'.length)))
      if (f.startsWith(FIG_DIR) && fs.existsSync(f)) { res.writeHead(200, { 'Content-Type': 'image/png' }); return res.end(fs.readFileSync(f)) }
      return send(res, 404, { detail: 'not found' })
    }
    if (p.startsWith('/api/library/')) { const r = await library.routes(req, res, p, url); if (r !== null) return r }
    if (p === '/api/me/appearance' && req.method === 'PUT') {
      const body = await readBody(req)
      const target = local ? state.config : authedUser
      target.appearance = body
      return send(res, 200, body)
    }
    if (p === '/api/me') {
      const appearance = (local ? state.config : authedUser).appearance || { palette: 'xuanzhi', mode: 'light' }
      if (local) return send(res, 200, { uid: 'U001', username: null, mode: 'local', appearance, ...quota() })
      return send(res, 200, { uid: authedUser.uid, username: authedUser.username, must_change: !!authedUser.must_change, need_secq: !authedUser.secq_answer, appearance, ...quota() })
    }
    { const r = await s6.userRoutes(req, res, p); if (r !== null) return r }      // 阶段 6：本地版 POST /api/reg-notices/{id}/dismiss
    { const r = await myRules.routes(req, res, p); if (r !== null) return r }     // 阶段 7：我的规则接口
    if (p === '/api/standards') {
      const list = catalog.map(c => {
        const dep = c['废止信息'] || {}
        const whole = c['状态'] === '已废止' || dep['范围'] === '整本'
        return { code: c['规范编号'], name: c['规范名称'], status: c['状态'], effective_date: c['实施日期'] || '', whole_abolished: whole, qa_enabled: !!c['是否参与问答检索'],
          partial_deprecation: whole || !Object.keys(dep).length ? null : { by: dep['被哪本规范废止'] || '', since: dep['自何日起'] || '', count: dep['废止条款数'] || 0 } }
      })
      return send(res, 200, s6.decorateStandards({ count: list.length, standards: list }))
    }
    if (p === '/api/chat/cancel' && req.method === 'POST') {
      const b = await readBody(req)
      const rid = String(b.request_id || '')
      state.cancels.push({ request_id: rid })
      const entry = state.reqs.get(rid)
      if (!entry || entry.owner !== 'me') return send(res, 404, { code: 'request_not_found', detail: '请求不存在或不属于当前用户' })
      if (state.config.finishOnCancel && !entry.done) {
        entry.commit?.()
        entry.done = true
        state.holdWaiters.splice(0).forEach(r => r())
      }
      if (entry.done) return send(res, 409, { code: 'already_done', detail: '回答已生成' })
      entry.cancelled = true
      return send(res, 200, { ok: true, request_id: rid, cancelled: true })
    }
    if (p === '/api/chat/stream' && req.method === 'POST') return chatStream(req, res, await readBody(req))
    if (p === '/api/chat' && req.method === 'POST') {
      const b = await readBody(req)
      if (!state.config.local && state.used >= state.limit) return send(res, 429, { code: 'daily_limit', detail: '今天的提问次数已用完', ...quota() })
      state.used += 1
      const fx = pick(b.message || '')
      fx.session_id = b.session_id || 'mocksession'; fx.turn_id = ++state.turn
      s6.decorateChat(fx)
      if (b.anchor) myRules.decorateCommentChat(fx, b.message || '', b.anchor, b.drawing_task_id)
      return send(res, 200, fx)
    }
    const mp = p.match(/^\/api\/session\/([^/]+)\/project$/)
    if (mp) {
      const sid = mp[1]
      if (req.method === 'GET') return state.projects[sid] ? send(res, 200, { session_id: sid, project_info: state.projects[sid] }) : send(res, 404, { detail: '会话不存在' })
      if (req.method === 'PATCH') {
        const { base_updated_at: baseUpdatedAt, ...b } = await readBody(req)       // 阶段 5：冲突检查用，不是项目信息字段
        { const ap = state.sessions.get(sid)?.projectId; const g = s5.infoGate(res, baseUpdatedAt === undefined ? {} : { base_updated_at: baseUpdatedAt }, ap || null); if (g !== null) return g }
        if (!state.sessions.has(sid)) state.sessions.set(sid, { owner: 'me', deleted: false, updated: Date.now() / 1000, turns: [] })      // 与后端一致：会话还不存在时先建一个
        let info = state.projects[sid] || {}
        const updates = []
        if (b.clear) { for (const k of Object.keys(info)) updates.push({ 字段: k, 原值: info[k], 新值: null }); info = {} }
        else for (const [k, v] of Object.entries(b)) {
          if (v === null) { if (k in info) { updates.push({ 字段: k, 原值: info[k], 新值: null }); delete info[k] } }
          else { const nv = /^\d+$/.test(String(v)) && ['层数', '建筑高度'].includes(k) ? Number(v) : v; updates.push({ 字段: k, 原值: info[k] ?? null, 新值: nv }); info[k] = nv }
        }
        state.projects[sid] = info
        return send(res, 200, { session_id: sid, project_info: info, project_updates: updates })
      }
    }
    { const g = await s5.drawingGate(req, res, p); if (g !== null) return g }       // 阶段 5：提交体里的 base_version、冲突检查（要在阶段 4 的口径接口之前）
    { const r = await s4.routes(req, res, p, url); if (r !== null) return r }      // 阶段 4：项目的核对口径列表
    { const r = await s5.routes(req, res, p, url); if (r !== null) return r }      // 阶段 5：成员与操作记录
    if (req.method === 'PATCH' && /^\/api\/projects\/[^/]+$/.test(p)) { const b = await readBody(req); const g = s5.infoGate(res, 'info' in b ? b : {}, p.split('/')[3]); if (g !== null) return g }       // 阶段 5：改项目信息的冲突检查
    { const r = await pjm.routes(req, res, p); if (r !== null) return r }
    if (p === '/api/sessions') {
      const list = [...state.sessions.entries()].filter(([, v]) => v.owner === 'me' && !v.deleted && v.turns.length)
        .sort((a, b) => b[1].updated - a[1].updated).map(([id, v]) => ({ id, title: v.turns[0].user_message.slice(0, 30), updated_at: v.updated, turns: v.turns.length, resolution: v.resolution || null, drawing_task_id: v.drawingTask || null }))
      return send(res, 200, { sessions: list })
    }
    if (p === '/__mock/seed' && req.method === 'POST') {      // 测试用：写入早期记录（没有完整结果）等会话
      const b = await readBody(req)
      for (const x of b.sessions || []) state.sessions.set(x.id, { owner: x.owner || 'me', deleted: false, updated: x.updated || Date.now() / 1000, turns: x.turns })
      return send(res, 200, { ok: true })
    }
    const ts = p.match(/^\/api\/session\/([^/]+)\/turns$/)
    if (ts) {
      const ses = state.sessions.get(ts[1])
      if (ts[1] === 'others-session' || (ses && ses.owner !== 'me')) return send(res, 403, { code: 'forbidden_session', detail: '这个会话不属于当前邀请码' })
      if (!ses || ses.deleted) return send(res, 404, { detail: '会话不存在' })
      const live = ses.turns.filter(t => !t.deleted)
      return send(res, 200, { session_id: ts[1], project_info: state.projects[ts[1]] || {}, turns: s5.decorateTurns(ses, library.markDeleted(live)), resolution: ses.resolution || null })
    }
    // 阶段 3 任务 ④ + V0.10 第五节：图纸窗口的评论串与删除整条评论串
    const delCs = p.match(/^\/api\/session\/([^/]+)\/comments\/([^/]+)$/)
    if (delCs && req.method === 'DELETE') {
      const ses = state.sessions.get(delCs[1])
      if (delCs[1] === 'others-session' || (ses && ses.owner !== 'me')) return send(res, 403, { code: 'forbidden_session', detail: '这个会话不属于当前邀请码' })
      if (!ses || ses.deleted) return send(res, 404, { code: 'session_not_found', detail: '窗口不存在' })
      const tid = String(delCs[2])
      const root = ses.turns.find(t => !t.deleted && String(t.turn_id) === tid && t.anchor && !t.anchor.thread_id)
      if (!root) return send(res, 404, { code: 'comment_not_found', detail: '没有找到这条评论' })
      const viewerUid = state.curViewer?.uid || 'U001'
      const rootAuthor = root.author?.uid || root._authorUid || viewerUid
      const isProjOwner = ses.projectId ? s5.isProjectOwner(ses.projectId, viewerUid) : false
      if (rootAuthor && rootAuthor !== viewerUid && !isProjOwner) {
        return send(res, 403, { code: 'owner_only', detail: '只有评论作者或项目所有者可以删除评论' })
      }
      for (const t of ses.turns) {
        if (String(t.turn_id) === tid || String(t.anchor?.thread_id) === tid) t.deleted = true
      }
      return send(res, 200, { ok: true, thread_id: Number(tid) || tid })
    }
    const cs = p.match(/^\/api\/session\/([^/]+)\/comments$/)
    if (cs && req.method === 'GET') {
      const ses = state.sessions.get(cs[1])
      if (cs[1] === 'others-session' || (ses && ses.owner !== 'me')) return send(res, 403, { code: 'forbidden_session', detail: '这个会话不属于当前邀请码' })
      if (!ses || ses.deleted) return send(res, 404, { detail: '会话不存在' })
      const live = ses.turns.filter(t => !t.deleted)
      const threads = live.filter(t => t.anchor && !t.anchor.thread_id).map(root => ({
        thread_id: root.turn_id, anchor: root.anchor, created_at: root.created_at,
        turns: s5.decorateTurns(ses, live).filter(t => t.anchor && (t.turn_id === root.turn_id || t.anchor.thread_id === root.turn_id)).map(({ anchor: _a, _authorUid: _au, ...t }) => t),
      }))
      return send(res, 200, { session_id: cs[1], threads: s4.decorateComments(ses, threads) })
    }
    const dw = p.match(/^\/api\/drawing\/window\/([^/]+)$/)
    if (dw && req.method === 'GET') {
      const t = dstate.tasks.get(dw[1])
      if (!t || t.owner !== 'me') return send(res, 404, { code: 'task_not_found', detail: '没有这个图纸任务，或任务不属于当前邀请码' })
      const hit = [...state.sessions.entries()].find(([, v]) => v.owner === 'me' && !v.deleted && v.drawingTask && dstate.tasks.get(v.drawingTask)?.series === t.series)
      return send(res, 200, { task_id: t.id, session_id: hit ? hit[0] : null })
    }
    const rs = p.match(/^\/api\/session\/([^/]+)\/resolution$/)
    if (rs && req.method === 'POST') {
      const b = await readBody(req)
      const ses = state.sessions.get(rs[1])
      if (rs[1] === 'others-session' || (ses && ses.owner !== 'me')) return send(res, 403, { code: 'forbidden_session', detail: '这个会话不属于当前邀请码' })
      if (!['resolved', 'partial', 'unresolved', 'skipped'].includes(b.value)) return send(res, 422, { detail: 'value 不合法' })
      if (!ses || !ses.turns.length) return send(res, 409, { code: 'no_answer', detail: '这个对话还没有回答，无需确认' })
      ses.resolution = b.value
      state.resolutionLog.push({ session_id: rs[1], value: b.value })
      return send(res, 200, { ok: true, resolution: b.value, resolution_at: Date.now() / 1000 })
    }
    const ds = p.match(/^\/api\/session\/([^/]+)$/)
    if (ds && req.method === 'DELETE') {
      const ses = state.sessions.get(ds[1])
      if (ds[1] === 'others-session' || (ses && ses.owner !== 'me')) return send(res, 403, { code: 'forbidden_session', detail: '这个会话不属于当前邀请码' })
      if (!ses) return send(res, 404, { detail: '会话不存在' })
      if (ses.running) return send(res, 409, { code: 'drawing_running', detail: '这份图纸正在排队或检查，请等检查完成后再删除。' })
      ses.deleted = true
      return send(res, 200, { ok: true })
    }
    if (p === '/api/feedback' && req.method === 'POST') { const b = await readBody(req); state.feedback.push(b); const ses = state.sessions.get(b.session_id); const t = ses && ses.turns.find(x => x.turn_id === b.turn_id); if (t) t.feedback = { rating: b.rating, reason: b.reason || '' }; return send(res, 200, { ok: true, feedback_id: state.feedback.length }) }
    if (p.startsWith('/api/drawing/')) { const r = await drawingRoutes(req, res, p, url); if (r !== null) return r }
    const dl = p.match(/^\/api\/session\/([^/]+)\/drawing$/)
    if (dl) {
      const sid = dl[1]
      const ses = state.sessions.get(sid)
      if (sid === 'others-session' || (ses && ses.owner !== 'me')) return send(res, 403, { code: 'forbidden_session', detail: '这个会话不属于当前邀请码' })
      if (req.method === 'PATCH') {
        const b = await readBody(req)
        if (b.drawing_task_id && !(dstate.tasks.get(b.drawing_task_id)?.owner === 'me')) return send(res, 404, EX.notFound)
        const s2 = ses || { owner: 'me', deleted: false, turns: [] }
        state.sessions.set(sid, s2)
        s2.drawingTask = b.drawing_task_id || null
        return send(res, 200, { session_id: sid, drawing_task_id: s2.drawingTask })
      }
      return send(res, 200, { session_id: sid, drawing_task_id: ses?.drawingTask || null })
    }
    return send(res, 404, { detail: 'not found' })
  } catch (e) {
    console.error(e)
    if (!res.headersSent) send(res, 500, { detail: String(e) })
  }
})
server.listen(PORT, '127.0.0.1', () => console.log(`模拟后端已启动：http://127.0.0.1:${PORT}`))
