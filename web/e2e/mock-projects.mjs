// 模拟后端：阶段 2 左栏、项目与窗口接口（docs/检索模块设计.md 第 7.9 节）。数据放内存，不调用任何模型。
// 接口：GET /api/sidebar、POST /api/projects、GET/PATCH/DELETE /api/projects/{id}、PATCH /api/session/{sid}（移入项目，含 409 info_mismatch）、
// DELETE /api/session/{sid} 的 409 drawing_running；控制接口 POST /__mock/project 播种项目与窗口。
// 阶段 2 任务 ⑤ 起还有记忆接口（docs/检索模块设计.md 第 7.10 节）：项目 / 窗口记忆的列表、添加（类别、2–60 字、去重 409、上限 409）、编辑、忘记、导出、导入预览与确认；
// 控制接口 POST /__mock/memory 播种记忆与设置上限、POST /__mock/chat-effects 让下一轮对话带上 memory_notice / memory_updates / project_conflicts。
const FIELDS = ['建筑类型', '建筑高度', '层数', '用地性质', '所在地区', '耐火等级']
const NUM = ['建筑高度', '层数']

const MEM_CATS = ['项目事实', '检查范围', '回答偏好']
const normText = t => String(t ?? '').normalize('NFKC').replace(/[\s\p{P}\p{S}]/gu, '').toLowerCase()

const CRC_TABLE = (() => {
  const t = new Uint32Array(256)
  for (let i = 0; i < 256; i++) {
    let c = i
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1)
    t[i] = c >>> 0
  }
  return t
})()
function crc32(buf) {
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}
function buildZip(files) {
  const locals = []
  const centrals = []
  let offset = 0
  for (const { name, data } of files) {
    const nb = Buffer.from(name, 'utf-8')
    const crc = crc32(data)
    const lh = Buffer.alloc(30)
    lh.writeUInt32LE(0x04034b50, 0)
    lh.writeUInt16LE(20, 4)
    lh.writeUInt16LE(0x0800, 6)
    lh.writeUInt16LE(0, 8)
    lh.writeUInt16LE(0, 10)
    lh.writeUInt16LE(0x5421, 12)
    lh.writeUInt32LE(crc, 14)
    lh.writeUInt32LE(data.length, 18)
    lh.writeUInt32LE(data.length, 22)
    lh.writeUInt16LE(nb.length, 26)
    lh.writeUInt16LE(0, 28)
    locals.push(lh, nb, data)

    const ch = Buffer.alloc(46)
    ch.writeUInt32LE(0x02014b50, 0)
    ch.writeUInt16LE(20, 4)
    ch.writeUInt16LE(20, 6)
    ch.writeUInt16LE(0x0800, 8)
    ch.writeUInt16LE(0, 10)
    ch.writeUInt16LE(0, 12)
    ch.writeUInt16LE(0x5421, 14)
    ch.writeUInt32LE(crc, 16)
    ch.writeUInt32LE(data.length, 20)
    ch.writeUInt32LE(data.length, 24)
    ch.writeUInt16LE(nb.length, 28)
    ch.writeUInt16LE(0, 30)
    ch.writeUInt16LE(0, 32)
    ch.writeUInt16LE(0, 34)
    ch.writeUInt16LE(0, 36)
    ch.writeUInt32LE(0, 38)
    ch.writeUInt32LE(offset, 42)
    centrals.push(ch, nb)
    offset += lh.length + nb.length + data.length
  }
  const cdBuf = Buffer.concat(centrals)
  const eocd = Buffer.alloc(22)
  eocd.writeUInt32LE(0x06054b50, 0)
  eocd.writeUInt16LE(0, 4)
  eocd.writeUInt16LE(0, 6)
  eocd.writeUInt16LE(files.length, 8)
  eocd.writeUInt16LE(files.length, 10)
  eocd.writeUInt32LE(cdBuf.length, 12)
  eocd.writeUInt32LE(offset, 16)
  eocd.writeUInt16LE(0, 20)
  return Buffer.concat([...locals, cdBuf, eocd])
}

export function createProjects({ state, send, readBody, readRaw, clone }) {
  const st = { hidden: new Set(), ext: null, canRenameDrawing: null, isTaskRunning: null, createDemoTask: null, demoUnavailable: false, demoResetDelayMs: 0, demoTemplate: null, map: new Map(), seq: 0, moves: [], deletes: [], resets: [], mem: new Map(), memSeq: 0, memLimit: { project: 50, window: 20 }, nextChat: null, imports: new Map(), exports: [], memOps: [] }
  const nowS = () => Date.now() / 1000
  const reset = () => { st.hidden.clear(); st.demoUnavailable = false; st.demoResetDelayMs = 0; st.demoTemplate = null; st.map.clear(); st.seq = 0; st.moves = []; st.deletes = []; st.resets = []; st.mem.clear(); st.memSeq = 0; st.memLimit = { project: 50, window: 20 }; st.nextChat = null; st.imports.clear(); st.exports = []; st.memOps = [] }

  const normInfo = raw => {
    const out = {}
    for (const f of FIELDS) {
      const v = raw?.[f]
      if (v === null || v === undefined || String(v).trim() === '') continue
      out[f] = NUM.includes(f) && /^\d+(\.\d+)?$/.test(String(v).trim()) ? Number(v) : String(v).trim()
    }
    return out
  }
  const alive = id => { const p = st.map.get(id); return p && !p.deleted && !st.hidden.has(id) ? p : null }       // hidden：阶段 5 退出项目后对本人不可见
  const winTitle = s => s.title || s.autoTitle || (s.turns[0]?.user_message || '').slice(0, 30)
  /** 左栏里的窗口：本人、未删除、至少有一轮对话或是图纸窗口 */
  const windows = projectId => [...state.sessions.entries()]
    .filter(([, s]) => s.owner === 'me' && !s.deleted && (s.turns.length || s.kind === 'drawing') && (projectId ? s.projectId === projectId : !s.projectId))
    .sort((a, b) => (b[1].updated || 0) - (a[1].updated || 0))
    .map(([id, s]) => ({ id, kind: s.kind || 'qa', title: winTitle(s), ...(s.customTitle ? { custom: true } : {}), updated_at: s.updated || 0, info_mismatch: !!s.mismatch, ...(s.kind === 'drawing' && state.isPendingConfirm?.(s.drawingTask) ? { pending_confirm: true } : {}), ...(s.kind === 'drawing' && s.uploader !== undefined && projectId && st.ext?.(projectId).shared ? { uploader: { uid: 'U-' + s.uploader, username: s.uploader } } : {}) }))
  const detail = p => {
    const ws = windows(p.id)
    return {
      id: p.id, name: p.name, description: p.description, info: p.info, created_at: p.created, updated_at: p.updated, windows: ws, ...(p.demo && !state.config.local ? { demo: true } : {}), ...(st.ext ? st.ext(p.id) : {}),
      drawings: ws.filter(w => w.kind === 'drawing').map(w => ({ series_id: state.sessions.get(w.id).drawingTask || w.id, title: w.title, revision: 1, task_id: state.sessions.get(w.id).drawingTask || '', status: 'done', ...(w.pending_confirm ? { pending_confirm: true } : {}) })),
      memories: memList('p:' + p.id).slice(0, 5).map(memOut), memories_total: memList('p:' + p.id).length,
    }
  }
  /* ---------- 记忆 ---------- */
  const memList = scopeKey => [...st.mem.values()].filter(m => m.scope === scopeKey && !m.forgotten).sort((a, b) => b.updated - a.updated)
  const memOut = m => ({ id: m.id, category: m.category, text: m.text, origin: m.origin, source: m.source, uses: m.uses, created_at: m.created, updated_at: m.updated })
  const addMem = (scope, o) => {
    const t = nowS() + (++st.memSeq) / 1000
    const m = { id: 'mem' + st.memSeq.toString(16).padStart(3, '0'), scope, category: o.category, text: o.text, origin: o.origin || 'manual', source: o.source || {}, uses: o.uses ?? 0, created: o.created ?? t, updated: o.updated ?? o.created ?? t, forgotten: false }
    st.mem.set(m.id, m)
    return m
  }
  /** 校验：类别、2–60 字、去重、上限；返回错误响应或 null */
  const memCheck = (scopeKey, isProject, b, selfId) => {
    if (!MEM_CATS.includes(b.category)) return { status: 400, body: { code: 'invalid_input', detail: '类别只能是 项目事实 / 检查范围 / 回答偏好' } }
    const text = String(b.text ?? '').trim()
    if (text.length < 2 || text.length > 60) return { status: 400, body: { code: 'invalid_input', detail: '记忆内容需为 2–60 个字' } }
    if (memList(scopeKey).some(m => m.id !== selfId && normText(m.text) === normText(text))) return { status: 409, body: { code: 'duplicate_memory', detail: '已有相同的记忆' } }
    if (!selfId && memList(scopeKey).length >= (isProject ? st.memLimit.project : st.memLimit.window)) {
      const n = isProject ? st.memLimit.project : st.memLimit.window
      return { status: 409, body: { code: 'memory_limit', detail: `${isProject ? '项目记忆' : '窗口记忆'}已达 ${n} 条上限，请先忘记一些再添加。` } }
    }
    return null
  }
  const sessionInProject = s => !!(s && s.projectId && alive(s.projectId))
  const ymd = () => { const d = new Date(); return `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}${String(d.getDate()).padStart(2, '0')}` }
  const exportMd = pr => {
    const rows = memList('p:' + pr.id).map(m => `| ${m.category} | ${m.text} | ${m.source?.window_title || (m.origin === 'manual' ? '手动添加' : '')} |`)
    return `<!-- format=1; exported_by=lin_arch; date=${ymd()} -->\n# ${pr.name}\n\n| 类别 | 内容 | 来源 |\n| --- | --- | --- |\n${rows.join('\n')}\n`
  }
  const parseMd = text => {
    const head = /^<!--\s*format=1;\s*exported_by=([^;]*);\s*date=(\d{8})\s*-->/.exec(text)
    if (!head) return null
    const items = []
    for (const line of text.split('\n')) {
      const c = /^\|\s*(项目事实|检查范围|回答偏好)\s*\|\s*(.+?)\s*\|\s*(.*?)\s*\|$/.exec(line)
      if (c) items.push({ idx: items.length, category: c[1], text: c[2], source: c[3] })
    }
    const title = (/^#\s+(.+)$/m.exec(text) || [])[1]
    if (!title || !/\|\s*类别\s*\|\s*内容\s*\|\s*来源\s*\|/.test(text)) return null
    const d = head[2]
    return { title, exported_by: head[1].trim(), exported_at: `${d.slice(4, 6)}/${d.slice(6, 8)}`, items }
  }
  /** 上传文件的文本内容（共用的 parseMultipart 只给文件名与大小，这里单独取内容） */
  const multipartFile = (buf, ctype) => {
    const m = /boundary=(.+)$/.exec(ctype || '')
    if (!m) return null
    for (const part of buf.toString('latin1').split('--' + m[1])) {
      const h = /name="([^"]+)"; filename="([^"]*)"/.exec(part)
      if (!h) continue
      const body = part.slice(part.indexOf('\r\n\r\n') + 4).replace(/\r\n$/, '')
      return { name: Buffer.from(h[2], 'latin1').toString('utf8'), text: Buffer.from(body, 'latin1').toString('utf8') }
    }
    return null
  }
  const checkName = (name, selfId) => {
    const n = String(name ?? '').trim()
    if (!n || n.length > 40) return { code: 'invalid_input', detail: '项目名称需为 1–40 个字' }
    for (const p of st.map.values()) if (!p.deleted && p.id !== selfId && p.name === n) return { code: 'duplicate_name', detail: '已有同名项目，请换一个名称' }
    return null
  }
  const addProject = (name, description, info, id, demo = false) => {
    const t = nowS()
    const p = { id: id || 'p' + (++st.seq).toString(16).padStart(3, '0'), name, description: description || '', info: normInfo(info), created: t, updated: t, deleted: false, demo: !!demo }
    st.map.set(p.id, p)
    return p
  }

  /** 播种：{ projects: [{id?, name, description?, info?, demo?}], windows: [{id, kind?, title?, auto_title?, message?, project_id?, info?, drawing_task_id?, running?, mismatch?, updated?}] } */
  const seed = b => {
    const ids = []
    for (const [i, x] of (b.projects || []).entries()) { const p = addProject(x.name, x.description, x.info, x.id, !!x.demo); p.updated = x.updated ?? nowS() - i; ids.push(p.id) }      // 先列出的项目更新更近，左栏里排在前面
    let n = 0
    for (const w of b.windows || []) {
      const turns = w.turns ? w.turns : w.kind === 'drawing' ? [] : [{ turn_id: ++state.turn, turn_index: 0, created_at: nowS(), user_message: w.message || w.title || '问题', answer: '', answer_mode: 'GET_CLAUSE', result: null, legacy: true, feedback: null }]
      state.sessions.set(w.id, { owner: 'me', deleted: false, updated: w.updated ?? nowS() - (++n), turns, kind: w.kind || 'qa', title: w.title || '', autoTitle: w.kind === 'drawing' ? (w.auto_title ?? (w.title || '')) : '', customTitle: !!w.custom, projectId: w.project_id || null,
        mismatch: !!w.mismatch, running: !!w.running, drawingTask: w.drawing_task_id || null, ...(w.uploader !== undefined ? { uploader: w.uploader } : {}) })
      if (w.info) state.projects[w.id] = w.info
    }
    return { ok: true, ids }
  }

  /** 控制接口 POST /__mock/memory：{ memories: [{ project_id | session_id, category, text, origin?, window_title?, uses?, created? }], limit: { project?, window? } } */
  const seedMem = b => {
    if (b.limit) Object.assign(st.memLimit, b.limit)
    const ids = []
    for (const x of b.memories || []) {
      const m = addMem(x.project_id ? 'p:' + x.project_id : 'w:' + x.session_id, { category: x.category || '项目事实', text: x.text, origin: x.origin || 'auto', uses: x.uses, created: x.created,
        source: x.origin === 'import' ? { file_name: x.file_name || '导入文件.md', exported_by: x.exported_by || '' } : { session_id: x.source_session || null, window_title: x.window_title || null } })
      ids.push(m.id)
    }
    return { ok: true, ids }
  }
  /** 控制接口 POST /__mock/chat-effects：下一轮对话带上 { memory_notice, memory_updates, project_conflicts }；memory 非空时同时写入一条自动记忆 */
  const setChatEffects = b => { st.nextChat = b; return { ok: true } }
  /** 对话结果补字段：没有设置时与后端一致（空列表 / 空串） */
  const decorateChat = (fx, sid) => {
    const eff = st.nextChat; st.nextChat = null
    fx.project_conflicts = eff?.project_conflicts ?? []
    fx.memory_updates = eff?.memory_updates ?? []
    fx.memory_notice = eff?.memory_notice ?? ''
    if (eff?.memory) {
      const s = state.sessions.get(sid)
      addMem(sessionInProject(s) ? 'p:' + s.projectId : 'w:' + sid, { category: eff.memory.category || '项目事实', text: eff.memory.text, origin: 'auto', source: { session_id: sid, window_title: winTitle(s || { turns: [] }) } })
    }
  }

  /** 第一条消息带 project_id：只在会话首次创建时生效 */
  const onChat = (sid, body, existed) => {
    const s = state.sessions.get(sid)
    if (s && !existed && body.project_id && alive(body.project_id)) { s.projectId = body.project_id; s.kind = 'qa'; alive(body.project_id).updated = nowS() }
  }
  /** 上传图纸带 session_id / project_id：建出图纸窗口 */
  const onDrawingCheck = (fields, task) => {
    const title = String(task.name).replace(/\.[^.]+$/, '') + ' · 第 1 版'
    if (fields.session_id) {
      const s = state.sessions.get(fields.session_id)
      if (!s || s.deleted) return { error: { status: 404, body: { code: 'session_not_found', detail: '窗口不存在' } } }
      Object.assign(s, { kind: 'drawing', ...(s.customTitle ? {} : { title }), autoTitle: title, drawingTask: task.id, updated: nowS() })
      return { session_id: fields.session_id }
    }
    if (fields.project_id) {
      const p = alive(fields.project_id)
      if (!p) return { error: { status: 404, body: { code: 'project_not_found', detail: '项目不存在' } } }
      const sid = 'dw' + (++st.seq).toString(16).padStart(3, '0')
      state.sessions.set(sid, { owner: 'me', deleted: false, updated: nowS(), turns: [], kind: 'drawing', title, autoTitle: title, projectId: p.id, drawingTask: task.id })
      p.updated = nowS()
      return { session_id: sid }
    }
    return {}
  }

  async function memRoutes(req, res, p) {
    if (p === '/api/memories/export-all' && req.method === 'GET') {
      const projs = [...st.map.values()].filter(x => !x.deleted && memList('p:' + x.id).length > 0).sort((a, b) => b.updated - a.updated)
      if (!projs.length) return send(res, 404, { code: 'no_memories', detail: '还没有可导出的项目记忆' })
      const used = new Set()
      const files = projs.map(pr => {
        const safe = (pr.name || '').replace(/[\\/:*?"<>|\r\n]+/g, '_') || '项目'
        const base = `${safe}_项目记忆_${ymd()}`
        let name = `${base}.md`
        let n = 2
        while (used.has(name.toLowerCase())) name = `${base}_${n++}.md`
        used.add(name.toLowerCase())
        return { name, data: Buffer.from(exportMd(pr), 'utf-8') }
      })
      const zipName = `全部项目记忆_${ymd()}.zip`
      st.exports.push({ all: true, count: files.length, name: zipName })
      res.writeHead(200, { 'Content-Type': 'application/zip', 'Content-Disposition': `attachment; filename=memories.zip; filename*=UTF-8''${encodeURIComponent(zipName)}` })
      return res.end(buildZip(files))
    }
    let m = p.match(/^\/api\/projects\/([^/]+)\/memories(\/export)?$/)
    if (m) {
      const pr = alive(m[1])
      if (!pr) return send(res, 404, { code: 'project_not_found', detail: '项目不存在' })
      if (m[2] && req.method === 'GET') {
        const name = `${pr.name}_项目记忆_${ymd()}.md`
        st.exports.push({ project: pr.id, name })
        res.writeHead(200, { 'Content-Type': 'text/markdown; charset=utf-8', 'Content-Disposition': `attachment; filename*=UTF-8''${encodeURIComponent(name)}` })
        return res.end(exportMd(pr))
      }
      if (req.method === 'GET') return send(res, 200, { memories: memList('p:' + pr.id).map(memOut) })
      if (req.method === 'POST') {
        const b = await readBody(req)
        const bad = memCheck('p:' + pr.id, true, b)
        if (bad) return send(res, bad.status, bad.body)
        const mem = addMem('p:' + pr.id, { category: b.category, text: String(b.text).trim(), origin: 'manual' })
        st.memOps.push({ op: 'add', scope: 'p:' + pr.id, text: mem.text })
        return send(res, 200, memOut(mem))
      }
    }
    m = p.match(/^\/api\/session\/([^/]+)\/memories$/)
    if (m) {
      const s = state.sessions.get(m[1])
      if (!s || s.owner !== 'me' || s.deleted) return send(res, 404, { code: 'session_not_found', detail: '窗口不存在' })
      if (sessionInProject(s)) return send(res, 409, { code: 'in_project', detail: '这个窗口已在项目里，请使用项目记忆' })
      if (req.method === 'GET') return send(res, 200, { memories: memList('w:' + m[1]).map(memOut) })
      if (req.method === 'POST') {
        const b = await readBody(req)
        const bad = memCheck('w:' + m[1], false, b)
        if (bad) return send(res, bad.status, bad.body)
        const mem = addMem('w:' + m[1], { category: b.category, text: String(b.text).trim(), origin: 'manual' })
        st.memOps.push({ op: 'add', scope: 'w:' + m[1], text: mem.text })
        return send(res, 200, memOut(mem))
      }
    }
    m = p.match(/^\/api\/memories\/([^/]+)$/)
    if (m && m[1] !== 'import') {
      const mem = st.mem.get(m[1])
      if (!mem) return send(res, 404, { code: 'memory_not_found', detail: '记忆不存在' })
      if (req.method === 'PATCH') {
        if (mem.forgotten) return send(res, 409, { code: 'memory_forgotten', detail: '这条记忆已经忘记，不能再编辑' })
        const b = await readBody(req)
        const bad = memCheck(mem.scope, mem.scope.startsWith('p:'), { category: b.category ?? mem.category, text: b.text ?? mem.text }, mem.id)
        if (bad) return send(res, bad.status, bad.body)
        if (b.category) mem.category = b.category
        if (b.text !== undefined) mem.text = String(b.text).trim()
        mem.updated = nowS() + (++st.memSeq) / 1000
        st.memOps.push({ op: 'edit', id: mem.id, text: mem.text, category: mem.category })
        return send(res, 200, memOut(mem))
      }
      if (req.method === 'DELETE') { mem.forgotten = true; st.memOps.push({ op: 'forget', id: mem.id }); return send(res, 200, { ok: true }) }
    }
    if (p === '/api/memories/import' && req.method === 'POST') {
      const f = multipartFile(await readRaw(req), req.headers['content-type'])
      const parsed = f && parseMd(f.text)
      if (!parsed) return send(res, 400, { code: 'invalid_memory_file', detail: '这不是项目记忆导出文件：请选择从本产品导出的 .md 文件（首行应有格式标记 format=1）。' })
      const token = 'imp' + (st.imports.size + 1)
      st.imports.set(token, { ...parsed, file_name: f.name })
      return send(res, 200, { token, title: parsed.title, file_name: f.name, exported_by: parsed.exported_by, exported_at: parsed.exported_at, items: parsed.items })
    }
    if (p === '/api/memories/import/confirm' && req.method === 'POST') {
      const b = await readBody(req)
      const pr = alive(b.project_id)
      const parsed = st.imports.get(b.token)
      if (!pr) return send(res, 404, { code: 'project_not_found', detail: '项目不存在' })
      if (!parsed) return send(res, 400, { code: 'import_expired', detail: '导入预览已过期，请重新选择文件' })
      let imported = 0
      const skipped = []
      for (const it of parsed.items.filter(x => (b.ids || []).includes(x.idx))) {
        const bad = memCheck('p:' + pr.id, true, it)
        if (bad) { skipped.push({ idx: it.idx, reason: bad.body.code === 'duplicate_memory' ? '重复' : bad.body.code === 'memory_limit' ? '已达上限' : '格式不符' }); continue }
        addMem('p:' + pr.id, { category: it.category, text: it.text, origin: 'import', source: { file_name: parsed.file_name, exported_by: parsed.exported_by } })
        imported++
      }
      pr.updated = nowS()
      st.memOps.push({ op: 'import', project: pr.id, imported, skipped: skipped.length })
      return send(res, 200, { imported, skipped })
    }
    return null
  }

  async function routes(req, res, p) {
    { const r = await memRoutes(req, res, p); if (r !== null) return r }
    if (p === '/api/sidebar' && req.method === 'GET') {
      const projects = [...st.map.values()].filter(x => !x.deleted && !st.hidden.has(x.id)).sort((a, b) => b.updated - a.updated)
        .map(x => ({ id: x.id, name: x.name, updated_at: x.updated, windows: windows(x.id), ...(x.demo && !state.config.local ? { demo: true } : {}), ...(st.ext ? st.ext(x.id) : {}) }))
      return send(res, 200, { projects, windows: windows(null) })
    }
    const dr = p.match(/^\/api\/projects\/([^/]+)\/demo\/reset$/)
    if (dr && req.method === 'POST') {
      if (state.config.local) return send(res, 404, { code: 'not_available', detail: '本地模式不支持示例项目' })
      if (st.demoUnavailable) return send(res, 409, { code: 'demo_unavailable', detail: '当前环境没有示例数据包' })
      const pr = alive(dr[1])
      if (!pr || !pr.demo) return send(res, 404, { code: 'not_found', detail: '示例项目不存在' })
      const b = await readBody(req)
      if (b.confirm !== true) return send(res, 400, { code: 'confirm_required', detail: '请确认重置示例项目' })
      const ws = windows(pr.id)
      if (ws.some(w => {
        const ses = state.sessions.get(w.id)
        return ses?.running || (ses?.drawingTask && st.isTaskRunning?.(ses.drawingTask))
      })) {
        return send(res, 409, { code: 'drawing_running', detail: '示例里有图纸正在检查，请等检查结束后再重置' })
      }
      if (st.demoResetDelayMs) await new Promise(r => setTimeout(r, st.demoResetDelayMs))
      pr.deleted = true
      for (const w of ws) state.sessions.get(w.id).deleted = true
      const newId = 'demo_' + (++st.seq).toString(16).padStart(3, '0')
      const tmpl = st.demoTemplate || {
        name: '示例项目',
        description: '系统自动生成的示例，可随意试用；点「重置示例」可恢复初始状态。',
        info: { 建筑类型: '住宅', 建筑高度: 54, 层数: 18, 用地性质: '居住用地', 所在地区: '杭州', 耐火等级: '二级' },
        windows: [
          { kind: 'drawing', title: '测试图纸', auto_title: '测试图纸 · 第 1 版' },
          { kind: 'qa', title: '消防电梯前室面积要求', message: '消防电梯前室面积要求' },
          { kind: 'qa', title: '剪刀楼梯间设置条件', message: '剪刀楼梯间设置条件' },
        ],
        memories: [
          { category: '项目事实', text: '本示例项目为 18 层一类高层住宅' },
        ],
      }
      const np = addProject(tmpl.name, tmpl.description, tmpl.info, newId, true)
      let idx = 0
      for (const w of tmpl.windows || []) {
        idx++
        const wid = `${newId}_w${idx}`
        const taskId = w.kind === 'drawing' ? (st.createDemoTask?.() ?? null) : null
        state.sessions.set(wid, {
          owner: 'me', deleted: false, updated: nowS() - idx,
          turns: w.kind === 'drawing' ? [] : [{ turn_id: ++state.turn, turn_index: 0, created_at: nowS(), user_message: w.message || w.title || '示例问题', answer: '', answer_mode: 'GET_CLAUSE', result: null, legacy: true, feedback: null }],
          kind: w.kind || 'qa',
          title: w.title || '',
          autoTitle: w.auto_title || w.title || '',
          customTitle: w.kind === 'drawing' && !!w.title,
          projectId: np.id,
          mismatch: false,
          running: false,
          drawingTask: taskId,
        })
      }
      for (const m of tmpl.memories || []) {
        addMem('p:' + np.id, { category: m.category || '项目事实', text: m.text, origin: 'auto' })
      }
      st.resets.push({ old_id: pr.id, new_id: np.id })
      return send(res, 200, { ok: true, project_id: np.id })
    }
    if (p === '/api/projects' && req.method === 'POST') {
      const b = await readBody(req)
      const bad = checkName(b.name)
      if (bad) return send(res, 400, bad)
      return send(res, 200, detail(addProject(String(b.name).trim(), b.description, b.info)))
    }
    const m = p.match(/^\/api\/projects\/([^/]+)$/)
    if (m) {
      const pr = alive(m[1])
      if (!pr) return send(res, 404, { code: 'project_not_found', detail: '项目不存在' })
      if (req.method === 'GET') return send(res, 200, detail(pr))
      if (req.method === 'PATCH') {
        const b = await readBody(req)
        if ('name' in b) { const bad = checkName(b.name, pr.id); if (bad) return send(res, 400, bad); pr.name = String(b.name).trim() }
        if ('description' in b) pr.description = String(b.description || '')
        if ('info' in b && b.info) pr.info = normInfo(b.info)         // 整体替换
        pr.updated = nowS()
        st.moves.push({ patch: pr.id, body: b })
        return send(res, 200, detail(pr))
      }
      if (req.method === 'DELETE') {
        const ws = windows(pr.id)
        if (ws.some(w => state.sessions.get(w.id).running)) return send(res, 409, { code: 'drawing_running', detail: '项目里有图纸正在排队或检查，请等检查完成后再删除。' })
        pr.deleted = true
        for (const w of ws) state.sessions.get(w.id).deleted = true
        st.deletes.push({ project: pr.id, windows: ws.length })
        return send(res, 200, { ok: true, deleted_windows: ws.length, purged_drawings: ws.filter(w => w.kind === 'drawing').length })
      }
    }
    const mt = p.match(/^\/api\/session\/([^/]+)\/title$/)
    if (mt && req.method === 'PATCH') {
      const sid = mt[1]
      const s = state.sessions.get(sid)
      if (!s || s.owner !== 'me' || s.deleted) return send(res, 404, { code: 'not_found', detail: '窗口不存在' })
      if (s.kind === 'drawing' && s.projectId && st.ext?.(s.projectId).shared && st.canRenameDrawing && !st.canRenameDrawing(s.projectId, s.uploader)) {
        return send(res, 403, { code: 'owner_only', detail: '只有项目所有者或第 1 版上传人可以重命名这个图纸窗口' })
      }
      const b = await readBody(req)
      const raw = String(b.title ?? '').trim()
      if (raw.length > 40) return send(res, 400, { code: 'title_too_long', detail: '窗口名称不能超过 40 个字' })
      if (!raw) {
        s.customTitle = false
        s.title = s.kind === 'drawing' ? (s.autoTitle || '') : ''
        return send(res, 200, { id: sid, title: winTitle(s), custom: false })
      }
      s.customTitle = true
      s.title = raw
      return send(res, 200, { id: sid, title: raw, custom: true })
    }
    const mv = p.match(/^\/api\/session\/([^/]+)$/)
    if (mv && req.method === 'PATCH') {
      const b = await readBody(req)
      const s = state.sessions.get(mv[1])
      if (!s || s.owner !== 'me' || s.deleted) return send(res, 404, { code: 'session_not_found', detail: '窗口不存在' })
      const pr = alive(b.project_id)
      if (!pr) return send(res, 404, { code: 'project_not_found', detail: '项目不存在' })
      if (s.projectId) return send(res, 409, { code: 'already_in_project', detail: '这个窗口已经在项目里了' })
      const win = state.projects[mv[1]] || {}
      const diffs = FIELDS.filter(f => win[f] != null && pr.info[f] != null && String(win[f]) !== String(pr.info[f]))
        .map(f => ({ field: f, window_value: win[f], project_value: pr.info[f] }))
      if (diffs.length && !b.info_choice) return send(res, 409, { code: 'info_mismatch', detail: '窗口里的项目信息与项目里的不一致', diffs })
      s.projectId = pr.id
      s.mismatch = diffs.length > 0 && b.info_choice === 'keep'
      if (b.info_choice === 'use_project') state.projects[mv[1]] = { ...pr.info }
      pr.updated = nowS()
      st.moves.push({ session: mv[1], project: pr.id, info_choice: b.info_choice ?? null })
      return send(res, 200, { ok: true, session_id: mv[1], project_id: pr.id, info_mismatch: s.mismatch })
    }
    return null
  }

  return { st, reset, routes, seed, seedMem, setChatEffects, decorateChat, onChat, onDrawingCheck, alive }
}
