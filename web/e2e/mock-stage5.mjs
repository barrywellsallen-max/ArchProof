// 阶段 5 任务 ③（多人协作前端）的模拟后端：项目成员（docs/检索模块设计.md 第 7.14 节）、操作记录与冲突检查（第 7.15 节）、
// 侧栏 / 项目详情里的 shared / role / member_count、图纸窗口里每轮的 author、/layout 的 confirmed_by、核对口径的 given_by。
// 默认没有任何播种：项目只有登录用户一个成员（单成员项目），所有接口与阶段 5 之前一致、不带任何新字段——现有 e2e 因此不受影响。
// 控制接口：
//   POST /__mock/stage5  { users: [用户名], projects: [{ project_id, role?: 'owner'|'member', members: [{ username, role?, added_by?, created_at? }] }],
//                          events: [{ project_id, username, kind, summary, target?, created_at? }], confirmed_by: { rooms: {object_id: 用户名}, doors: {...} },
//                          given_by: 用户名, note_plain: 布尔, window_uploaders: { 窗口 id: 用户名；'' 表示查不到 } }
//   POST /__mock/stale   { drawing: { by, message?, latest_version? } | null, project: { by, message?, project_id?, info? } | null }   下一次提交（确认 / 重新检查 / 给出口径；或改项目信息）返回 409 stale_version，只一次
//   GET  /__mock/state 里的 s5：adds / removes / leaves / submits（带 base_version 的提交体）/ infoPatches（带 base_updated_at 的改项目信息请求）/ eventQueries
const NAME = { U001: 'lin_arch' }

export function createStage5({ state, send, readBody, pjm, dstate, addVersion, viewer }) {
  const st5 = { projects: new Map(), events: [], eventSeq: 0, staleDrawing: null, staleProject: null, confirmedBy: null, givenBy: null, notePlain: false, hideRooms: new Set(),
    log: { adds: [], removes: [], leaves: [], submits: [], infoPatches: [], eventQueries: [] } }
  const nowS = () => Date.now() / 1000
  const reset = () => { st5.projects.clear(); st5.events = []; st5.eventSeq = 0; st5.staleDrawing = null; st5.staleProject = null; st5.confirmedBy = null; st5.givenBy = null; st5.notePlain = false; st5.hideRooms = new Set(); for (const k of Object.keys(st5.log)) st5.log[k] = [] }

  const uidOf = name => [...state.users.values()].find(u => u.username === name)?.uid ?? ('U9' + String([...name].reduce((a, c) => (a * 31 + c.charCodeAt(0)) % 900, 7)).padStart(2, '0'))
  const entry = pid => {
    let e = st5.projects.get(pid)
    if (!e) { e = { viewerRole: 'owner', members: [{ uid: 'U001', username: 'lin_arch', role: 'owner', added_by: null, created_at: nowS() - 86400 }], left: false }; st5.projects.set(pid, e) }
    return e
  }
  /** 只有项目有其他成员时才带 shared / role / member_count（与后端一致） */
  const ext = pid => {
    const e = st5.projects.get(pid)
    return e && e.members.length > 1 ? { shared: true, role: e.viewerRole, member_count: e.members.length } : {}
  }
  const isShared = pid => !!pid && (st5.projects.get(pid)?.members.length ?? 1) > 1
  const addEvent = (pid, who, kind, summary, target = {}, at) => {
    st5.events.push({ id: ++st5.eventSeq, project_id: pid, created_at: at ?? nowS(), uid: uidOf(who), username: who, kind, summary, target })
  }

  const seed = b => {
    for (const name of b.users || []) {
      if (![...state.users.values()].some(u => u.username === name)) {
        const uid = 'U' + String(++state.userSeq).padStart(3, '0')
        state.users.set(name, { uid, username: name, password: 'pw-' + name + '-2026', secq: null, secq_answer: null, must_change: false, disabled: false })
      }
    }
    for (const x of b.projects || []) {
      const created = nowS() - 86400
      const members = (x.members || []).map((m, i) => ({ uid: uidOf(m.username), username: m.username, role: m.role || (i === 0 ? 'owner' : 'member'), added_by: m.added_by ?? (i === 0 ? null : (x.members[0].username)), created_at: m.created_at ?? created + i * 60 }))
      st5.projects.set(x.project_id, { viewerRole: x.role || 'owner', members, left: false })
    }
    for (const ev of b.events || []) addEvent(ev.project_id, ev.username, ev.kind, ev.summary, ev.target || {}, ev.created_at)
    if (b.confirmed_by) st5.confirmedBy = b.confirmed_by
    if (b.given_by) st5.givenBy = b.given_by
    if ('note_plain' in b) st5.notePlain = !!b.note_plain          // 套用位置的 note 不按看的人改写（证明前端读的是结构化的 given_by，不是从 note 里解析）
    for (const [sid, who] of Object.entries(b.window_uploaders || {})) { const s = state.sessions.get(sid); if (s) s.uploader = who }
    return { ok: true }
  }
  const arm = b => {
    if ('drawing' in b) st5.staleDrawing = b.drawing
    if ('project' in b) st5.staleProject = b.project
    return { ok: true }
  }

  /** 图纸提交（确认 / 重新检查 / 给出口径）的冲突检查：记下提交体里的 base_version；启用了 stale 时先让"别人"提交一个新版本，再返回 409 */
  async function drawingGate(req, res, p) {
    const m = p.match(/^\/api\/drawing\/check\/([^/]+)\/(confirm|recheck|check-rules|pending-proposals\/apply)$/)
    if (!m || req.method !== 'POST') return null
    const body = await readBody(req)
    const t = dstate.tasks.get(m[1])
    st5.log.submits.push({ task: m[1], what: m[2], base_version: body.base_version ?? null, latest: t?.latest ?? null })
    delete body.base_version         // 下游的既有逻辑与它们记下的提交体都不含 base_version（既有 e2e 的断言不变）
    const g = st5.staleDrawing
    if (!g || !t) return null
    st5.staleDrawing = null
    addVersion(t, { heights: { 2: 3.1 } })         // "对方"提交了一个新的判定版本
    for (const id of g.hide_rooms || []) st5.hideRooms.add(id)         // 对方的修改让这些房间在新版本的识别结果里不存在了
    return send(res, 409, { code: 'stale_version', detail: g.message || `这份图纸已被 ${g.by} 在 15:52 修改，请刷新后再提交`, by: g.by, at: nowS(), latest_version: t.latest })
  }
  /** 改项目信息（PATCH /api/projects/{pid} 的 info、PATCH /api/session/{sid}/project）带 base_updated_at 的冲突检查 */
  function infoGate(res, body, projectId) {
    if (body && 'base_updated_at' in body) st5.log.infoPatches.push({ project_id: projectId ?? null, base_updated_at: body.base_updated_at })
    const g = st5.staleProject
    if (!g || !body || !('base_updated_at' in body)) return null
    if (g.project_id && projectId && g.project_id !== projectId) return null
    st5.staleProject = null
    const pr = projectId && pjm.alive(projectId)
    if (pr && g.info) { pr.info = { ...pr.info, ...g.info }; pr.updated = nowS() }
    return send(res, 409, { code: 'stale_version', detail: g.message || `项目信息已被 ${g.by} 在 15:52 修改，请刷新后再提交`, by: g.by, at: nowS(), latest_updated_at: pr ? pr.updated : nowS() })
  }

  async function routes(req, res, p, url) {
    const mm = p.match(/^\/api\/projects\/([^/]+)\/(members|events|leave)(?:\/([^/]+))?$/)
    if (!mm) return null
    const [, pid, what, uid] = mm
    const pr = pjm.alive(pid)
    if (!pr) return send(res, 404, { code: 'project_not_found', detail: '项目不存在' })
    const e = entry(pid)
    const me = viewer()
    if (what === 'members' && !uid && req.method === 'GET') return send(res, 200, { members: e.members, limit: 10 })
    if (what === 'members' && !uid && req.method === 'POST') {
      const b = await readBody(req)
      if (pr.demo) return send(res, 403, { code: 'demo_project', detail: '示例项目不能添加成员' })
      if (e.viewerRole !== 'owner') return send(res, 403, { code: 'owner_only', detail: '只有项目所有者可以添加或移除成员' })
      const name = String(b.username || '').trim()
      const user = [...state.users.values()].find(u => u.username === name && !u.disabled)
      if (!user) return send(res, 404, { code: 'user_not_found', detail: '没有这个用户' })
      if (e.members.some(m => m.uid === user.uid)) return send(res, 409, { code: 'already_member', detail: `${name} 已经是这个项目的成员` })
      if (e.members.length >= 10) return send(res, 409, { code: 'member_limit', detail: '项目成员最多 10 人（含所有者）' })
      const member = { uid: user.uid, username: name, role: 'member', added_by: me.username, created_at: nowS() }
      e.members.push(member)
      st5.log.adds.push({ project: pid, username: name })
      addEvent(pid, me.username, 'member_add', `${name} 被 ${me.username} 加入项目`)
      return send(res, 200, { ok: true, member })
    }
    if (what === 'members' && uid && req.method === 'DELETE') {
      if (e.viewerRole !== 'owner') return send(res, 403, { code: 'owner_only', detail: '只有项目所有者可以添加或移除成员' })
      const i = e.members.findIndex(m => m.uid === uid)
      if (i < 0) return send(res, 404, { code: 'member_not_found', detail: '这个人不是项目成员' })
      if (e.members[i].role === 'owner') return send(res, 400, { code: 'cannot_remove_owner', detail: '不能移除所有者' })
      const [gone] = e.members.splice(i, 1)
      st5.log.removes.push({ project: pid, username: gone.username })
      addEvent(pid, me.username, 'member_remove', `${gone.username} 被 ${me.username} 移出项目`)
      return send(res, 200, { ok: true })
    }
    if (what === 'leave' && req.method === 'POST') {
      if (e.viewerRole === 'owner') return send(res, 400, { code: 'owner_cannot_leave', detail: '所有者不能退出项目，只能删除项目' })
      e.members = e.members.filter(m => m.uid !== me.uid)
      pjm.st.hidden.add(pid)
      st5.log.leaves.push({ project: pid })
      return send(res, 200, { ok: true })
    }
    if (what === 'events' && req.method === 'GET') {
      const q = { uid: url.searchParams.get('uid'), series_id: url.searchParams.get('series_id'), before: url.searchParams.get('before'), limit: url.searchParams.get('limit') }
      st5.log.eventQueries.push(q)
      const limit = Math.min(Number(q.limit) || 50, 200)
      let list = st5.events.filter(x => x.project_id === pid).sort((a, b) => b.id - a.id)
      if (q.uid) list = list.filter(x => x.uid === q.uid)
      if (q.series_id) list = list.filter(x => x.target?.series_id === q.series_id)
      if (q.before) list = list.filter(x => x.id < Number(q.before))
      const page = list.slice(0, limit)
      const events = page.map(({ project_id: _p, ...x }) => x)
      return send(res, 200, { events, next_before: list.length > limit ? page[page.length - 1].id : null })
    }
    return null
  }

  /** 图纸窗口里每轮的发言人：共享项目里的窗口才返回 author（默认是登录用户；播种的轮次自带 author 就用它） */
  function decorateTurns(ses, turns) {
    if (!isShared(ses.projectId)) return turns
    const me = viewer()
    return turns.map(t => ({ ...t, author: t.author ?? { uid: me.uid, username: me.username } }))
  }
  /** /layout 房间与门的 confirmed_by（共享项目里的图纸才有；播种 { confirmed_by: { rooms, doors } }） */
  function layoutHook(t, lay) {
    if (st5.hideRooms.size) lay.rooms = (lay.rooms || []).filter(r => !st5.hideRooms.has(r.object_id))
    if (!st5.confirmedBy) return
    for (const r of lay.rooms || []) if (st5.confirmedBy.rooms?.[r.object_id]) r.confirmed_by = st5.confirmedBy.rooms[r.object_id]
    for (const d of lay.doors || []) if (st5.confirmedBy.doors?.[d.object_id]) d.confirmed_by = st5.confirmedBy.doors[d.object_id]
  }
  /** 核对口径对象的 given_by（播种 given_by 后，共享项目里的口径带上给出人） */
  function ruleExt(rule) {
    if (!st5.givenBy) return {}
    return { given_by: { uid: uidOf(st5.givenBy), username: st5.givenBy } }
  }

  /** 结果里套用位置的 note：口径是别人给的，后端按看的人改写成"按 X 在「…」的核对口径"（自己给的仍是"按你在"） */
  const noteExt = note => {
    const g = st5.givenBy
    if (!g || g === viewer().username || st5.notePlain) return note
    return note.replaceAll('按你在', `按 ${g} 在`).replaceAll('你在这里给出的口径', `${g} 在这里给出的口径`)
  }

  /** V0.10 第五节：看的人是不是该共享项目的所有者 */
  const isProjectOwner = (pid, uid) => !!st5.projects.get(pid)?.members?.some(m => m.uid === uid && m.role === 'owner')

  return { st5, noteExt, reset, seed, arm, routes, drawingGate, infoGate, ext, isShared, isProjectOwner, decorateTurns, layoutHook, ruleExt, NAME }
}
