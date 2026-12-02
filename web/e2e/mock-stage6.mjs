// 阶段 6 任务 ②（规范时效监测前端）的模拟后端：接口与字段按 docs/阶段6方案_规范时效监测.md 第 10 节。
//   管理后台（/api/admin/*，独立的管理员 Cookie admin_session；账号 admin / 密码 e2e-admin-pass）：
//     GET /api/admin/status、/me、POST /login、/logout、GET /users、/overview（最小可渲染的概览；连续失败 ≥ 2 次才带 reg_watch_alert）
//     GET /api/admin/reg-watch、POST /api/admin/reg-watch/run（1 小时内重复 → 429 too_frequent）
//     GET /api/admin/reg-notices?status=pending|done|all、POST /api/admin/reg-notices/{id}/ignore | confirm | written（状态不对 → 409 bad_status）
//   用户端：/api/standards 多 notice / last_checked_at（见 decorateStandards）、POST /api/reg-notices/{id}/dismiss（只在本地模式，在线 404 not_available）、
//   回答多 reg_notices（见 decorateChat）。
// 控制接口：POST /__mock/stage6 { watch?, notices?, last_checked_at?, answer_notices?, run? }（默认什么都没有：与阶段 6 之前的返回体完全一样）；GET /__mock/stage6 看调用记录。
const ADMIN_USER = 'admin'
const ADMIN_PASS = 'e2e-admin-pass'

const clone = o => JSON.parse(JSON.stringify(o))

export function createStage6({ state, send, readBody, cookieOf }) {
  const st = { watch: null, notices: [], lastChecked: null, answerNotices: null, adminTokens: new Set(), adminRole: 'owner', hasOwner: true, run: { tooFrequent: false, fail: false }, log: { runs: 0, acts: [], dismisses: [] }, seq: 0 }
  const reset = () => { st.watch = null; st.notices = []; st.lastChecked = null; st.answerNotices = null; st.adminTokens.clear(); st.adminRole = 'owner'; st.hasOwner = true; st.run = { tooFrequent: false, fail: false }; st.log = { runs: 0, acts: [], dismisses: [] } }
  const nowS = () => Date.now() / 1000

  const defaultWatch = () => ({ enabled: true, source_url: 'https://www.mohurd.gov.cn/gongkai/zc/wjk/index.html', interval_days: 7, last_run: null, last_success_at: null, consecutive_failures: 0 })

  const seed = b => {
    if (b.watch !== undefined) st.watch = b.watch === null ? null : { ...defaultWatch(), ...b.watch }
    if (b.notices) st.notices = b.notices.map((n, i) => ({
      id: n.id ?? i + 1, title: '测试公告', publisher: '住房和城乡建设部', published_date: '2026-11-18', source_url: `https://example.test/notice/${n.id ?? i + 1}`,
      change_type: '新版', related: true, affected: [], match: [], attachments: [], status: 'pending', status_by: null, status_at: null, ...n,
    }))
    if (b.last_checked_at !== undefined) st.lastChecked = b.last_checked_at
    if (b.answer_notices !== undefined) st.answerNotices = b.answer_notices
    if (b.adminRole !== undefined) st.adminRole = b.adminRole
    if (b.hasOwner !== undefined) st.hasOwner = !!b.hasOwner
    if (b.run) Object.assign(st.run, b.run)
    return { ok: true }
  }

  const alertOf = () => {
    const w = st.watch
    if (!w || w.consecutive_failures < 2) return {}
    return { reg_watch_alert: { consecutive_failures: w.consecutive_failures, last_error: w.last_run?.message || '', last_success_at: w.last_success_at } }
  }

  const overview = () => {
    const ratio = { num: 0, den: 0, rate: null, small: true }
    return {
      range: 'all', task_question_count: 5, participants: 0, total_users: 0, sessions: 0, turns: 0, answers: 0, good_rate: ratio, up: 0, down: 0, unrated: 0, feedback_coverage: ratio,
      resolution: { rate: ratio, resolved: 0, partial: 0, unresolved: 0, skipped: 0, confirmed: 0, unconfirmed: 0 }, confirm_rate: ratio,
      willingness: { avg_self_turns: { num: 0, den: 0, value: null, small: true }, avg_active_days: { num: 0, den: 0, value: null, small: true }, task_done: ratio },
      modes: {}, abnormal: { timeout: 0, fallback: 0, degraded: 0 }, latency: { p50: null, p90: null, max: null, n: 0 }, trend: [], by_major: [], ...alertOf(),
    }
  }

  /** 管理后台接口；返回 null 表示不是本模块的路径 */
  const adminRoutes = async (req, res, p, url) => {
    if (!p.startsWith('/api/admin/')) return null
    if (p === '/api/admin/status') return send(res, 200, { demo: false })
    if (p === '/api/admin/login' && req.method === 'POST') {
      const b = await readBody(req)
      if (b.username !== ADMIN_USER || b.password !== ADMIN_PASS) return send(res, 401, { code: 'wrong_credentials', detail: '账号或密码不正确' })
      const tok = 'adm-' + Math.random().toString(36).slice(2)
      st.adminTokens.add(tok)
      return send(res, 200, { ok: true, username: ADMIN_USER }, { 'Set-Cookie': `admin_session=${tok}; HttpOnly; Path=/; SameSite=Lax` })
    }
    const authed = st.adminTokens.has(cookieOf(req).admin_session)
    if (p === '/api/admin/logout') { st.adminTokens.delete(cookieOf(req).admin_session); return send(res, 200, { ok: true }, { 'Set-Cookie': 'admin_session=; Max-Age=0; Path=/' }) }
    if (!authed) return send(res, 401, { code: 'unauthorized', detail: '未登录或登录已过期' })
    if (p === '/api/admin/me') return send(res, 200, { username: ADMIN_USER, role: st.adminRole, must_change_password: false, has_owner: st.hasOwner, owner_reset_at: null, demo: false, task_question_count: 5, choices: { major: [], years: [], org: [] }, drawing_notices: [] })
    if (p === '/api/admin/admins' && req.method === 'GET') {
      if (st.adminRole !== 'owner') return send(res, 403, { code: 'owner_only', detail: '仅主管理员可操作' })
      return send(res, 200, { admins: [{ username: ADMIN_USER, role: 'owner', disabled: false, must_change_password: false, created_at: nowS() - 86400, last_login_at: nowS() }] })
    }
    if (p === '/api/admin/audit' && req.method === 'GET') {
      if (st.adminRole !== 'owner') return send(res, 403, { code: 'owner_only', detail: '仅主管理员可操作' })
      return send(res, 200, { audit: [] })
    }
    if (p === '/api/admin/users') return send(res, 200, { users: [], choices: { major: [], years: [], org: [] } })
    if (p === '/api/admin/overview') return send(res, 200, overview())
    if (p === '/api/admin/reg-watch' && req.method === 'GET') return send(res, 200, st.watch ?? defaultWatch())
    if (p === '/api/admin/reg-watch/run' && req.method === 'POST') {
      st.log.runs += 1
      if (st.run.tooFrequent) return send(res, 429, { code: 'too_frequent', detail: '1 小时内只能手动抓取一次' })
      const t = nowS()
      const w = st.watch ?? (st.watch = defaultWatch())
      if (st.run.fail) {
        w.consecutive_failures += 1
        w.last_run = { started_at: t, finished_at: t, ok: false, error_kind: 'network', message: '连接超时', new_count: 0, related_count: 0 }
      } else {
        w.consecutive_failures = 0; w.last_success_at = t; st.lastChecked = t
        w.last_run = { started_at: t, finished_at: t, ok: true, error_kind: null, message: '', new_count: 2, related_count: 1 }
      }
      st.run.tooFrequent = true               // 与后端一致：刚抓过，1 小时内再点 → 429
      return send(res, 200, { ok: true, last_run: w.last_run })
    }
    if (p === '/api/admin/reg-notices' && req.method === 'GET') {
      const s = url.searchParams.get('status') || 'pending'
      const pick = s === 'pending' ? n => n.status === 'pending' : s === 'done' ? n => ['ignored', 'checking', 'written'].includes(n.status) : () => true
      return send(res, 200, { notices: clone(st.notices.filter(pick)) })
    }
    const m = p.match(/^\/api\/admin\/reg-notices\/(\d+)\/(ignore|confirm|written)$/)
    if (m && req.method === 'POST') {
      const n = st.notices.find(x => x.id === Number(m[1]))
      if (!n) return send(res, 404, { code: 'not_found', detail: '公告不存在' })
      const act = m[2]
      st.log.acts.push({ id: n.id, act, from: n.status })
      const ok = act === 'written' ? n.status === 'checking' : n.status === 'pending'
      if (!ok) return send(res, 409, { code: 'bad_status', detail: '公告当前状态不允许这个操作' })
      n.status = act === 'ignore' ? 'ignored' : act === 'confirm' ? 'checking' : 'written'
      n.status_by = ADMIN_USER; n.status_at = nowS()
      return send(res, 200, { ok: true, status: n.status })
    }
    return send(res, 404, { detail: 'not found' })
  }

  /** 用户端：处于"核对中"（本地版：有新动态）的公告并入 /api/standards；没有时返回体不变 */
  const decorateStandards = body => {
    const live = st.notices.filter(n => n.status === 'checking')
    for (const s of body.standards) {
      const n = live.find(x => x.affected.some(a => a.code === s.code))
      if (n) s.notice = { id: n.id, change_type: n.change_type, title: n.title, published_date: n.published_date, source_url: n.source_url }
    }
    if (st.lastChecked != null) body.last_checked_at = st.lastChecked
    return body
  }

  /** 本地版"已处理，不再提示" */
  const userRoutes = async (req, res, p) => {
    const m = p.match(/^\/api\/reg-notices\/(\d+)\/dismiss$/)
    if (!m || req.method !== 'POST') return null
    if (!state.config.local) return send(res, 404, { code: 'not_available', detail: '只在本地模式可用' })
    const n = st.notices.find(x => x.id === Number(m[1]))
    if (!n || n.status !== 'checking') return send(res, 404, { code: 'not_found', detail: '提示不存在' })
    st.log.dismisses.push(n.id)
    n.status = 'written'
    return send(res, 200, { ok: true })
  }

  /** 回答：引用里有处于"核对中"规范时多 reg_notices（播种 answer_notices 才会带；没有时逐字节不变） */
  const decorateChat = fx => {
    // 只对回答引用（citations）里出现的规范给提示；text = 后端写进正文末尾的那句固定写法去掉"公告原文：链接"（在线 / 本地措辞不同，方案第 5、10 节）
    const cited = new Set((fx.citations || []).map(c => c.standard_code))
    const hit = (st.answerNotices || []).filter(n => cited.has(n.code))
    if (!hit.length) return
    const mid = state.config.local ? '请核对后用新版 PDF 重新生成规范库' : '系统正在核对'
    fx.reg_notices = hit.map(({ no_text: noText, ...n }) => (noText ? n : { ...n, text: `《${n.name}》（${n.code}）${n.published_date}有新的官方公告（${n.change_type}），${mid}，本回答仍按当前收录的条文。` }))
  }

  const adminInfo = req => (st.adminTokens.has(cookieOf(req).admin_session) ? { username: ADMIN_USER, role: st.adminRole } : null)

  return { st, reset, seed, adminInfo, adminRoutes, userRoutes, decorateStandards, decorateChat }
}
