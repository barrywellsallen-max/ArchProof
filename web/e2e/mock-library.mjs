// 模拟后端的个人规范库部分：按 docs/个人规范库接口示例/ 的真实返回模拟（结构与线上相同，条文内容来自后端替身）。
// 文件状态：上传后 queued → processing（已处理页数逐次增加）→ 终态；每次读取该文件（单个或列表）推进一步，/__mock/config {libPolls} 可调整步数。
// 用文件名选场景：含"官方同版"（已收录于官方库）/"其他年版"（官方收录的是其他年版且整本废止）/"失败"/"中断"/"无编号"（编号未识别，必须填写才能确认）/"页数超限"（413）；其余是待确认。
// 控制接口（仅测试用）：POST /__mock/library { docs: [{ name, scenario, confirmed, info, id }] } 直接播种文件（终态，不经处理过程）；
// /__mock/config {libMaxDocs, libMaxMb, libPolls, libClauseTotal, libInfoFail}。
import fs from 'node:fs'
import path from 'node:path'

export function createLibrary({ root, figDir, state, send, readBody, readRaw, parseMultipart, clone, getProjects, getProjectRole, isAliveProject }) {
  const EXL = path.join(root, 'docs/个人规范库接口示例')
  const names = fs.readdirSync(EXL)
  const ex = prefix => JSON.parse(fs.readFileSync(path.join(EXL, names.find(n => n.startsWith(prefix))), 'utf-8'))
  const E = {
    info: ex('01_'), processing: ex('03_'), pending: ex('04_'), clauses: ex('05_'), clause6: ex('06_'), ready: ex('09_'), inOfficial: ex('10_'), otherEd: ex('11_'),
    failed: ex('12_'), interrupted: ex('13_'), noCode: ex('16_'), agreement: ex('20_'), full: ex('24_'), pageLimit: ex('23_'),
    chatAll: ex('30_'), chatOfficial: ex('31_'), chatPersonal: ex('32_'), clausePersonal: ex('33_'), turnsDeleted: ex('51_'),
  }
  // 带疑似识别异常页的待确认文件（在示例 04 的基础上补 suspect_pages）
  E.suspect = clone(E.pending)
  E.suspect.review.suspect_pages = [{ page: 2, reasons: ['文字过少', '乱码比例高'] }, { page: 4, reasons: ['条文号不连续（2.1.2 之后是 2.1.4）'] }]
  E.suspect.suspect_count = 2
  // 识别不完整的待确认文件（11/06）：目次核对缺第 3 章与附录 B，第 5 页没有识别出文字，可单页重新识别
  E.incomplete = clone(E.pending)
  Object.assign(E.incomplete.review, {
    suspect_pages: [
      { page: 5, reasons: ['这一页没有识别出文字'], kinds: ['ocr_failed'] },
      { page: 6, reasons: ['2.1.3 之后直接是 2.1.8，中间 4 条可能漏识别'], kinds: ['gap'] },
    ],
    toc_check: {
      has_toc: true, toc_pages: [2],
      missing: [
        { kind: '章', id: '3', title: '建筑节能设计一般规定', toc_page: 3, page_est: 5, text: '目次有第 3 章（建筑节能设计一般规定），正文未识别，大约在第 5 页' },
        { kind: '附录', id: 'B', title: '典型外墙构造的热工性能指标', toc_page: 9, page_est: 11, text: '目次有附录 B（典型外墙构造的热工性能指标），正文未识别，大约在第 11 页' },
      ],
      title_mismatch: [],
      per_chapter: [
        { id: '1', kind: '章', title: '总则', clauses: 3, in_body: true },
        { id: '2', kind: '章', title: '基本规定', clauses: 6, in_body: true },
        { id: '3', kind: '章', title: '建筑节能设计一般规定', clauses: 0, in_body: false },
        { id: 'B', kind: '附录', title: '典型外墙构造的热工性能指标', clauses: 0, in_body: false },
      ],
    },
    incomplete: ['第 3 章', '附录 B'], incomplete_text: '识别不完整：缺第 3 章、附录 B',
    reocr: { used: 0, limit: 10, remaining: 10, history: [] },
  })
  E.incomplete.suspect_count = 2
  const TEMPLATE = { incomplete: E.incomplete, suspect: E.suspect, pending: E.pending, noCode: E.noCode, otherEd: E.otherEd, inOfficial: E.inOfficial, failed: E.failed, interrupted: E.interrupted }
  const TPL_ID = Object.fromEntries(Object.entries(TEMPLATE).map(([k, v]) => [k, v.doc_id]))
  const LABEL = E.info.texts.status_labels

  // 条文截图：与条文内容一致的表格图（表 2.1.2 测试用房最小使用面积）与公式图（2.2.1），由 fixtures/ 下的 PNG 提供
  const FX = path.join(root, 'web/e2e/fixtures')
  const PNG_TABLE = path.join(FX, 'personal_table_2_1_2.png')
  const PNG_FORMULA = path.join(FX, 'personal_formula_2_2_1.png')
  // 冲突示例的素材：官方条文取自校对库 v2 的 GB 55038-2025 第 4.2.2 条，个人库条文是替身 PDF 里的 2.2.2（与后端替身一致）
  const CF = JSON.parse(fs.readFileSync(path.join(FX, 'conflict.json'), 'utf-8'))

  const lib = { docs: new Map(), seq: 0, deleted: new Set(), uploads: [], patches: [], confirms: [], retries: [], deletes: [], figs: [], reocrs: [], shares: new Map(), sharedToMe: [], shareSaves: [], lastInfoFail: false }
  const reset = () => { lib.docs.clear(); lib.seq = 0; lib.deleted = new Set(); lib.uploads = []; lib.patches = []; lib.confirms = []; lib.retries = []; lib.deletes = []; lib.figs = []; lib.reocrs = []; lib.shares.clear(); lib.sharedToMe = []; lib.shareSaves = [] }

  const maxDocs = () => state.config.libMaxDocs ?? E.info.max_docs
  const maxMb = () => state.config.libMaxMb ?? E.info.max_mb
  const polls = () => state.config.libPolls ?? 3
  const nowS = () => Date.now() / 1000

  function scenarioOf(name) {
    if (/官方同版/.test(name)) return 'inOfficial'
    if (/其他年版/.test(name)) return 'otherEd'
    if (/中断/.test(name)) return 'interrupted'
    if (/失败/.test(name)) return 'failed'
    if (/无编号/.test(name)) return 'noCode'
    if (/疑似/.test(name)) return 'suspect'
    if (/不完整/.test(name)) return 'incomplete'
    return 'pending'
  }

  function newDoc(name, o = {}) {
    const template = o.scenario || scenarioOf(name)
    const base = TEMPLATE[template]
    const id = o.id || ('d' + (++lib.seq).toString(16).padStart(2, '0') + Math.random().toString(16).slice(2, 12))
    const d = {
      id, name, template, size: o.size ?? 20307544, pages: o.pages ?? 6, created: o.created ?? nowS(),
      info: { ...(base.info || { name: '', code: '', implement_date: '' }), ...(o.info || {}) },
      confirmed: !!o.confirmed, phase: o.done ? 'done' : 'queued', polls: 0, rebuild: false,
    }
    lib.docs.set(id, d)
    return d
  }

  function step(d) {
    if (d.phase === 'done') return
    d.polls++
    if (d.polls >= polls()) d.phase = 'done'
    else d.phase = 'processing'
  }

  const needsCode = d => !String(d.info.code || '').trim()
  const hasReview = d => ['pending', 'suspect', 'incomplete', 'noCode', 'otherEd'].includes(d.template)

  function payload(d) {
    const base = JSON.parse(JSON.stringify(TEMPLATE[d.template]).split(TPL_ID[d.template]).join(d.id))
    delete base._note
    Object.assign(base, { doc_id: d.id, file_name: d.name, size: d.size, pages: d.pages, created_at: d.created })
    if (d.phase !== 'done') {
      const processing = d.phase === 'processing'
      const done = processing ? Math.min(d.pages - 1, d.polls * 2) : d.rebuild ? d.pages : 0
      return {
        ...base, status: d.phase, status_label: LABEL[d.phase], stage: processing ? '识别文字' : d.rebuild ? '排队中（重建索引）' : '排队中',
        progress: { done, total: d.pages, percent: Math.round((100 * done) / d.pages) }, finished_at: null, error: null,
        info: d.rebuild ? { ...d.info } : { name: '', code: '', implement_date: '' }, info_guess: null, clause_count: d.rebuild ? 9 : 0,
        needs_code: false, notices: processing || d.rebuild ? base.notices : [], relation: processing || d.rebuild ? base.relation : null,
        actions: { confirm: false, edit: false, retry: false, view: false }, review: null, usage: {},
      }
    }
    base.info = { ...d.info }
    if (hasReview(d)) {
      base.needs_code = needsCode(d)
      base.relation = base.relation ? { ...base.relation, code_recognized: !needsCode(d) } : base.relation
      if (d.confirmed) {
        Object.assign(base, { status: 'ready', status_label: LABEL.ready, confirmed_at: nowS() })
        base.actions = { confirm: false, edit: true, retry: false, view: true }
      } else {
        base.actions = { confirm: !base.needs_code, edit: true, retry: false, view: true }
      }
      // 单页重新识别（11/06）：重识别过的页从疑似异常页中去掉，记入历史；第 5 页补出第 3 章
      const rv = base.review
      if (rv && rv.reocr) {
        const done = d.reocrPages || []
        rv.reocr = { used: done.length, limit: rv.reocr.limit, remaining: rv.reocr.limit - done.length,
          history: done.map(pg => ({ page: pg, before: 0, after: 512, adopted: true, verdict: 'ok', reasons: ['这一页没有识别出文字'], time: '2026-11-06 15:00:00' })) }
        rv.suspect_pages = rv.suspect_pages.filter(x => !done.includes(x.page))
        if (done.includes(5)) {
          rv.toc_check.missing = rv.toc_check.missing.filter(m => m.id !== '3')
          rv.toc_check.per_chapter = rv.toc_check.per_chapter.map(c => (c.id === '3' ? { ...c, clauses: 3, in_body: true } : c))
          rv.incomplete = rv.incomplete.filter(x => x !== '第 3 章')
          rv.incomplete_text = rv.incomplete.length ? '识别不完整：缺' + rv.incomplete.join('、') : ''
        }
        base.suspect_count = rv.suspect_pages.length
        base.actions.reocr = rv.reocr.remaining > 0
      }
    }
    return base
  }

  const finalStatus = d => (d.phase === 'done' ? payload(d).status : d.phase)
  const used = () => [...lib.docs.values()].filter(d => !(d.phase === 'done' && ['failed', 'interrupted'].includes(d.template))).length
  const readyCount = () => [...lib.docs.values()].filter(d => d.phase === 'done' && hasReview(d) && d.confirmed).length

  const projectList = () => (getProjects ? getProjects() : [])
  const aliveProj = pid => (isAliveProject ? isAliveProject(pid) : false)
  const shareCandidates = () => projectList().filter(p => aliveProj(p.id)).map(p => ({
    project_id: p.id, name: p.name, role: getProjectRole ? getProjectRole(p.id) : 'owner',
  }))
  const docShares = docId => {
    const ids = lib.shares.get(docId)
    if (!ids || !ids.size) return []
    const byId = new Map(projectList().filter(p => aliveProj(p.id)).map(p => [p.id, p]))
    return [...ids].map(pid => byId.get(pid)).filter(Boolean).map(p => ({ project_id: p.id, name: p.name }))
  }
  const findSharedToMe = docId => {
    if (state.config.local) return null
    for (const grp of lib.sharedToMe) {
      const hit = (grp.docs || []).find(d => d.doc_id === docId)
      if (hit) return hit
    }
    return null
  }

  function infoPayload() {
    const i = clone(E.info)
    i.max_docs = maxDocs(); i.max_mb = maxMb(); i.used = used(); i.has_ready_docs = readyCount() > 0
    if (!state.config.local) {
      const ag = '文件仅供你本人及你共享的项目成员检索使用；请确认你有权使用该文件；系统自动识别，可能存在识别错误，引用前请核对原文。'
      i.agreement = ag
      i.texts.agreement = ag
    }
    return i
  }

  // 条文浏览：与后端替身 PDF 的 13 条记录一致（4 个章节标题 + 9 条条文，文字与示例 04 的预览相同），libClauseTotal 大于 13 时其后按需生成（用来测试"显示更多"）
  function clauseList(d) {
    const total = state.config.libClauseTotal ?? 13
    const fig = n => `/api/library/docs/${d.id}/figures/P${d.id}.C.${n}_1.png`
    const R = (type, cid, pages, text, figures = []) => ({ record_id: type === '章节标题' ? `P${d.id}.HEADING.${pages}_${text}` : `P${d.id}.C.${cid}`, type, clause_id: cid, pages, text, layout: figures.length ? '需结合原页' : '普通文字', figures })
    const out = [
      R('章节标题', null, '3', '1总则'),
      R('规范条文', '1.0.1', '3', '1.0.1为统一测试建筑的设计要求，保证安全与卫生，制定本规范。'),
      R('规范条文', '1.0.2', '3', '1.0.2本规范适用于新建测试建筑的设计。'),
      R('规范条文', '1.0.3', '3', '1.0.3示例对象应满足虚构的示例设置要求。'),
      R('章节标题', null, '3', '2基本规定'),
      R('章节标题', null, '3', '2.1一般规定'),
      R('规范条文', '2.1.1', '3', '2.1.1测试建筑的层高不应低于3.00m。'),
      R('规范条文', '2.1.2', '3', '2.1.2测试用房的最小使用面积应符合表2.1.2的规定。\n表2.1.2测试用房最小使用面积\n房间|面积（m²）\n卧室| 9.0\n厨房| 5.0', [fig('2.1.2')]),
      R('规范条文', '2.1.3', '3', '2.1.3栏杆高度不应小于1.10m。'),
      R('章节标题', null, '4', '2.2计算规定'),
      R('规范条文', '2.2.1', '4', '2.2.1通风开口面积应按下式计算：\nA = S × 0.05\n式中：A——通风开口面积；S——地板面积。', [fig('2.2.1')]),
      R('规范条文', '2.2.2', CF.personal_page, `2.2.2${CF.personal_quote}`),
      R('规范条文', '2.2.3', '4', '2.2.3测试建筑的外窗应设置防护措施。'),
    ]
    for (let i = out.length; i < total; i++) {
      const cid = `${3 + Math.floor((i - 13) / 10)}.0.${((i - 13) % 10) + 1}`
      out.push(R('规范条文', cid, String(5 + Math.floor((i - 13) / 10)), `${cid}测试条文第 ${i + 1} 条。`))
    }
    return out.slice(0, total)
  }

  const find = (id, res) => {
    const d = lib.docs.get(id)
    if (!d) { send(res, 404, { code: 'doc_not_found', detail: '没有这个文件，或文件不属于当前账号' }); return null }
    return d
  }

  async function routes(req, res, p, url) {
    if (p === '/api/library/info') {
      if (state.config.libInfoFail) return send(res, 500, { detail: '服务暂时不可用' })
      return send(res, 200, infoPayload())
    }
    if (p === '/api/library/upload' && req.method === 'POST') {
      const { fields, file } = parseMultipart(await readRaw(req), req.headers['content-type'])
      lib.uploads.push({ name: file?.name ?? null, size: file?.size ?? 0, agree: fields.agree })
      if (fields.agree !== 'true') return send(res, 422, clone(E.agreement))
      if (!file) return send(res, 422, { code: 'no_file', detail: '请选择要上传的 PDF 文件' })
      if (!/\.pdf$/i.test(file.name)) return send(res, 415, { code: 'not_pdf', detail: '只接受 PDF 文件' })
      if (/页数超限/.test(file.name)) return send(res, 413, { code: 'too_many_pages', detail: `文件共 400 页，超过单本 ${E.info.max_pages} 页上限`, pages: 400, max_pages: E.info.max_pages })
      if (file.size > maxMb() * 1024 * 1024) return send(res, 413, { code: 'file_too_large', detail: `文件超过 ${maxMb()} MB 上限`, max_mb: maxMb() })
      if (used() >= maxDocs()) return send(res, 429, { code: 'library_full', detail: `个人规范库最多 ${maxDocs()} 本，已达上限`, max_docs: maxDocs() })
      const d = newDoc(file.name, { size: file.size })
      return send(res, 200, payload(d))
    }
    if (p === '/api/library/docs' && req.method === 'GET') {
      const list = [...lib.docs.values()].sort((a, b) => b.created - a.created)
      list.forEach(step)
      return send(res, 200, { docs: list.map(d => {
        const x = payload(d); delete x.review; delete x.usage; delete x.info_guess
        if (!state.config.local) {
          const sp = docShares(d.id)
          if (sp.length) x.shared_projects = sp
        }
        return x
      }) })
    }
    if (p === '/api/library/shared' && req.method === 'GET') {
      if (state.config.local) return send(res, 404, { code: 'not_available', detail: '本地模式不支持规范共享' })
      return send(res, 200, {
        projects: lib.sharedToMe.map(g => ({
          project_id: g.project_id,
          name: g.name,
          docs: (g.docs || []).map(d => ({
            doc_id: d.doc_id,
            title: d.title,
            code: d.code || '',
            uploader: d.uploader,
            shared_at: d.shared_at,
          })),
        })),
      })
    }
    const sm = p.match(/^\/api\/library\/docs\/([^/]+)\/shares$/)
    if (sm) {
      if (state.config.local) return send(res, 404, { code: 'not_available', detail: '本地模式不支持规范共享' })
      const d = find(sm[1], res); if (!d) return
      if (req.method === 'GET') {
        return send(res, 200, { shares: docShares(d.id), candidates: shareCandidates() })
      }
      if (req.method === 'PUT') {
        const b = await readBody(req)
        lib.shareSaves.push({ doc_id: d.id, project_ids: b.project_ids || [], confirm: b.confirm })
        const forced = state.config.libShareError
        if (forced === 'doc_not_found') return send(res, 404, { code: 'doc_not_found', detail: '没有这个文件，或文件不属于当前账号' })
        if (forced === 'doc_not_ready' || finalStatus(d) !== 'ready') return send(res, 409, { code: 'doc_not_ready', detail: '只有可用状态的文件可以共享' })
        if (forced === 'confirm_required') return send(res, 400, { code: 'confirm_required', detail: '新增共享项目必须勾选确认' })
        if (forced === 'not_member') return send(res, 400, { code: 'not_member', detail: '你不是该项目的成员' })
        const prev = new Set(docShares(d.id).map(s => s.project_id))
        const nextIds = Array.isArray(b.project_ids) ? b.project_ids : []
        const hasAdded = nextIds.some(pid => !prev.has(pid))
        if (hasAdded && b.confirm !== true) return send(res, 400, { code: 'confirm_required', detail: '新增共享项目必须勾选确认' })
        const candidates = shareCandidates()
        const candSet = new Set(candidates.map(c => c.project_id))
        if (nextIds.some(pid => !candSet.has(pid))) return send(res, 400, { code: 'not_member', detail: '你不是该项目的成员' })
        lib.shares.set(d.id, new Set(nextIds))
        return send(res, 200, { shares: docShares(d.id), candidates })
      }
    }
    const fm = p.match(/^\/api\/library\/docs\/([^/]+)\/figures\/([^/]+)$/)
    if (fm) {
      const d = find(fm[1], res); if (!d) return
      lib.figs.push({ doc: d.id, name: decodeURIComponent(fm[2]) })
      const png = /\.C\.2\.2\.1_/.test(fm[2]) ? PNG_FORMULA : PNG_TABLE
      res.writeHead(200, { 'Content-Type': 'image/png', 'Cache-Control': 'private, max-age=3600' })
      return res.end(fs.readFileSync(png))
    }
    const cm = p.match(/^\/api\/library\/docs\/([^/]+)\/clauses$/)
    if (cm && req.method === 'GET') {
      const sd = !lib.docs.has(cm[1]) ? findSharedToMe(cm[1]) : null
      if (sd) {
        const all = clauseList({ id: sd.doc_id }).map(c => ({ ...c, figures: [] }))
        const q = url.searchParams.get('clause_id')
        if (q) {
          const items = all.filter(c => c.clause_id === q)
          return items.length ? send(res, 200, { items, total: items.length }) : send(res, 404, { code: 'clause_not_found', detail: `该文件中没有条文 ${q}` })
        }
        const offset = Number(url.searchParams.get('offset') || 0)
        const limit = Math.min(200, Number(url.searchParams.get('limit') || 50))
        return send(res, 200, { items: all.slice(offset, offset + limit), total: all.length, offset, limit })
      }
      const d = find(cm[1], res); if (!d) return
      if (d.phase !== 'done' || !hasReview(d)) return send(res, 409, { code: 'not_processed', detail: '文件还没有处理完成' })
      const all = clauseList(d)
      const q = url.searchParams.get('clause_id')
      if (q) {
        const items = all.filter(c => c.clause_id === q)
        return items.length ? send(res, 200, { items, total: items.length }) : send(res, 404, { code: 'clause_not_found', detail: `该文件中没有条文 ${q}` })
      }
      const offset = Number(url.searchParams.get('offset') || 0)
      const limit = Math.min(200, Number(url.searchParams.get('limit') || 50))
      return send(res, 200, { items: all.slice(offset, offset + limit), total: all.length, offset, limit })
    }
    const rm = p.match(/^\/api\/library\/docs\/([^/]+)\/pages\/(\d+)\/reocr$/)
    if (rm && req.method === 'POST') {
      const d = find(rm[1], res); if (!d) return
      const page = Number(rm[2])
      lib.reocrs.push({ doc: d.id, page })
      if (d.phase !== 'done' || !hasReview(d)) return send(res, 409, { code: 'not_reviewable', detail: '文件处理完成后才能重新识别单页' })
      if (page < 1 || page > d.pages) return send(res, 422, { code: 'invalid_page', detail: `页码应在 1–${d.pages} 之间` })
      d.reocrPages = [...(d.reocrPages || []), page]
      d.phase = 'queued'; d.polls = 0; d.rebuild = true      // 重新识别：回到排队中，处理完回到原状态
      return send(res, 200, payload(d))
    }
    const dm = p.match(/^\/api\/library\/docs\/([^/]+)(?:\/(confirm|retry))?$/)
    if (dm) {
      if (!dm[2] && req.method === 'GET' && !lib.docs.has(dm[1])) {
        const sd = findSharedToMe(dm[1])
        if (sd) {
          return send(res, 200, {
            doc_id: sd.doc_id,
            status: 'ready',
            status_label: LABEL.ready,
            info: { name: sd.title, code: sd.code || '', implement_date: sd.implement_date || '' },
            clause_count: sd.clause_count ?? 13,
            readonly: true,
            uploader: sd.uploader,
            actions: { confirm: false, edit: false, retry: false, view: true, reocr: false },
          })
        }
      }
      const d = find(dm[1], res); if (!d) return
      const act = dm[2]
      if (!act && req.method === 'GET') { step(d); return send(res, 200, payload(d)) }
      if (!act && req.method === 'DELETE') {
        lib.docs.delete(d.id); lib.deleted.add(d.id); lib.deletes.push(d.id)
        return send(res, 200, { ok: true, doc_id: d.id, deleted: true, used: used(), max_docs: maxDocs() })
      }
      if (!act && req.method === 'PATCH') {
        const b = await readBody(req)
        lib.patches.push({ doc: d.id, body: b })
        const ok = ['name', 'code', 'implement_date']
        if (!Object.keys(b).length || Object.keys(b).some(k => !ok.includes(k)) ) return send(res, 422, { code: 'invalid_body', detail: '可修改的字段：name、code、implement_date' })
        if (b.name != null && String(b.name).length > 60) return send(res, 422, { code: 'invalid_body', detail: 'name 不超过 60 字' })
        if (b.implement_date != null && !/^\d{4}-\d{2}-\d{2}$/.test(b.implement_date)) return send(res, 422, { code: 'invalid_date', detail: '实施日期格式为 YYYY-MM-DD' })
        if (d.phase !== 'done' || d.template === 'failed' || d.template === 'interrupted') return send(res, 409, { code: 'not_editable', detail: '文件处理完成后才能修改规范信息' })
        for (const k of ok) if (b[k] != null) d.info[k] = String(b[k])
        d.phase = 'queued'; d.polls = 0; d.rebuild = true      // 改完要重建索引：回到排队中，处理完回到修改前的状态
        const out = payload(d)
        return send(res, 200, out)
      }
      if (act === 'confirm' && req.method === 'POST') {
        lib.confirms.push(d.id)
        const st = finalStatus(d)
        if (st !== 'pending_confirm') return send(res, 409, { code: 'not_pending', detail: `只有“待确认”的文件可以确认，当前为“${LABEL[st] ?? st}”` })
        if (needsCode(d)) return send(res, 409, { code: 'code_required', detail: E.info.texts.code_required })
        d.confirmed = true
        return send(res, 200, payload(d))
      }
      if (act === 'retry' && req.method === 'POST') {
        lib.retries.push(d.id)
        if (!['failed', 'interrupted'].includes(d.template) || d.phase !== 'done') return send(res, 409, { code: 'not_failed', detail: '只有处理失败的文件可以重试' })
        d.template = 'pending'; d.info = { ...TEMPLATE.pending.info }; d.phase = 'queued'; d.polls = 0; d.rebuild = false
        return send(res, 200, payload(d))
      }
    }
    return null
  }

  /** 播种：直接放进终态的文件 */
  function seed(body) {
    const ids = []
    for (const x of body.docs || []) {
      const d = newDoc(x.name || '测试规范.pdf', { scenario: x.scenario, confirmed: x.confirmed, info: x.info, id: x.id, done: x.phase !== 'queued', created: x.created, pages: x.pages, size: x.size })
      if (x.phase === 'processing') { d.phase = 'processing'; d.polls = x.polls ?? 1 }
      if (Array.isArray(x.shared_projects) && x.shared_projects.length) lib.shares.set(d.id, new Set(x.shared_projects))
      ids.push(d.id)
    }
    if (Array.isArray(body.shared_to_me)) lib.sharedToMe = body.shared_to_me
    return { ids }
  }

  function seedShare(body) {
    if ('shared_to_me' in body) lib.sharedToMe = body.shared_to_me || []
    if (body.shares) {
      for (const [docId, pids] of Object.entries(body.shares)) {
        lib.shares.set(docId, new Set(pids || []))
      }
    }
    return { ok: true }
  }

  /** 冲突示例：官方（GB 55038-2025 第 4.2.2 条）与个人库（2.2.2）各一条要点，回答文字对应各自引用的原文；kind = all | official | personal */
  function conflictFx(kind) {
    const fx = clone(kind === 'official' ? E.chatOfficial : kind === 'personal' ? E.chatPersonal : E.chatAll)
    const off = { ...clone(CF.official) }
    const per = clone(E.chatAll.citations[1])
    Object.assign(per, { clause_id: CF.personal_clause_id, quote: CF.personal_quote, page: CF.personal_page })
    const note = E.info.texts.personal_note
    const cites = kind === 'all' ? [off, per] : kind === 'official' ? [off] : [per]
    cites.forEach((c, i) => { c.citation_id = `c${i + 1}` })
    const point = (c, i) => ({ text: c.tier === 'personal' ? CF.personal_point : CF.official_point, cites: [c.citation_id], abolished_cites: [], pending: [], personal_note: c.tier === 'personal' ? note : '', no: i + 1 })
    const label = c => (c.tier === 'personal' ? `（${c.tier_labels[0]}）` : '')
    const lines = cites.map((c, i) => `${i + 1}. ${point(c, i).text} [${c.citation_id}]${c.tier === 'personal' ? `（${note}）` : ''}`).join('\n\n')
    const refs = cites.map(c => `[${c.citation_id}]《${c.standard_name}》${c.standard_code}，条文 ${c.clause_id}${label(c)}\n“${c.quote}”\n原文定位：${c.tier === 'personal' ? `P${TPL_ID.pending}.C.${c.clause_id}` : CF.official_record_id}；PDF文件页码：${c.page}`).join('\n\n')
    fx.citations = cites
    fx.structured.points = cites.map(point)
    fx.answer = `【简要回答】\n\n${lines}\n\n【规范依据】\n\n${refs}`
    fx.answer_mode = 'FULL'
    return fx
  }

  // 回答：文件名与场景无关，按提问和范围选冲突示例（官方与个人两条并列 / 仅官方 / 仅个人）；其余回答补上 scope 字段
  function chatFx(body, pick, clauseMissing) {
    const msg = String(body.message || '')
    const n = readyCount()
    const scope = body.scope || (n > 0 ? 'all' : 'official')
    const personal = scope !== 'official' && n > 0
    let fx
    if (/个人库|你上传/.test(msg)) fx = conflictFx(scope === 'official' || !personal ? 'official' : scope === 'personal' ? 'personal' : 'all')
    else if (/GB\s*59999/.test(msg)) {
      if (personal) {
        fx = pick('查一下 GB 50096 第 6.3.2 条')
        fx.clause = clone(E.clausePersonal)
        fx.answer = E.clausePersonal.answer
      } else fx = clauseMissing()
    } else fx = pick(msg)
    // 示例里的文件 id 换成播种文件的 id（让截图地址、删除后的"来源文件已删除"都对得上）
    const first = [...lib.docs.values()].find(d => d.phase === 'done' && hasReview(d) && d.confirmed)
    if (first) fx = JSON.parse(JSON.stringify(fx).split(TPL_ID.pending).join(first.id))
    fx.scope = { scope, personal_docs: personal ? n : 0 }
    return fx
  }

  /** 恢复历史回答：已删除文件的个人库引用改为“来源文件已删除”（示例 51） */
  function markDeleted(turns) {
    if (!lib.deleted.size) return turns
    const t = clone(turns)
    const gone = x => x && x.tier === 'personal' && lib.deleted.has(x.doc_id)
    const wipe = x => Object.assign(x, { source_deleted: true, source_note: E.info.texts.source_deleted, quote: '', text: '', figures: [], figure_urls: [], figure_info: [], related_appendices: [] })
    for (const turn of t) {
      const r = turn.result
      if (!r) continue
      for (const c of r.citations || []) if (gone(c)) wipe(c)
      if (gone(r.clause)) wipe(r.clause)
      for (const x of r.search?.results || []) if (gone(x)) wipe(x)
    }
    return t
  }

  return { routes, reset, seed, seedShare, chatFx, markDeleted, state: lib, E, payload }
}
