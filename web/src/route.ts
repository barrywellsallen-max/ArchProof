// 路由沿用 hash：#/ 问答；#/drawing 图纸自查上传页；#/drawing/{task_id} 某次检查的进度或结果；
// #/account 个人中心（在线）；#/settings 本地版设置（本地）；#/library 我的规范库（个人规范库）；#/library/{doc_id} 某个文件的详情；
// #/rules 我的规则（阶段 7）；#/rules/{rule_id} 某条规则详情；#/rules/new 新建规则；
// #/project/{id} 项目首页（阶段 2 任务 ⑤）；#/project/{id}/events 项目操作记录（阶段 5，只在线模式）
export type Route =
  | { kind: 'chat' } | { kind: 'drawing'; taskId: string | null } | { kind: 'library'; docId: string | null }
  | { kind: 'rules'; ruleId: string | null }
  | { kind: 'settings' } | { kind: 'account' } | { kind: 'project'; id: string } | { kind: 'events'; id: string }

export function parseHash(hash: string = location.hash): Route {
  if (hash === '#/settings') return { kind: 'settings' }
  if (hash === '#/account') return { kind: 'account' }
  const ev = /^#\/project\/([^/?#]+)\/events\/?$/.exec(hash)
  if (ev) return { kind: 'events', id: decodeURIComponent(ev[1]) }
  const pj = /^#\/project\/([^/?#]+)\/?$/.exec(hash)
  if (pj) return { kind: 'project', id: decodeURIComponent(pj[1]) }
  const lib = /^#\/library(?:\/([^/?#]+))?\/?$/.exec(hash)
  if (lib) return { kind: 'library', docId: lib[1] ? decodeURIComponent(lib[1]) : null }
  const ru = /^#\/rules(?:\/([^/?#]+))?\/?$/.exec(hash)
  if (ru) return { kind: 'rules', ruleId: ru[1] ? decodeURIComponent(ru[1]) : null }
  const m = /^#\/drawing(?:\/([^/?#]+))?\/?$/.exec(hash)
  if (!m) return { kind: 'chat' }
  return { kind: 'drawing', taskId: m[1] ? decodeURIComponent(m[1]) : null }
}

export const CHAT_HASH = '#/'
export const DRAWING_HASH = '#/drawing'
export const ACCOUNT_HASH = '#/account'
export const SETTINGS_HASH = '#/settings'
export const LIBRARY_HASH = '#/library'
export const RULES_HASH = '#/rules'
export const libraryHash = (docId: string) => `#/library/${encodeURIComponent(docId)}`
export const rulesHash = (ruleId: string) => `#/rules/${encodeURIComponent(ruleId)}`
export const drawingHash = (taskId: string) => `#/drawing/${encodeURIComponent(taskId)}`
export const projectHash = (id: string) => `#/project/${encodeURIComponent(id)}`
export const eventsHash = (id: string) => `#/project/${encodeURIComponent(id)}/events`

/** 离开守卫（阶段 3 确认页：有未提交的改动时，应用内切换窗口 / 页面先问一句）：返回 false 则不跳转。同一时间只有一个守卫。 */
let leaveGuard: (() => boolean) | null = null
export function setLeaveGuard(g: (() => boolean) | null) { leaveGuard = g }

const listeners = new Set<() => void>()
export function subscribeRoute(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

export function go(hash: string) {
  if (location.hash === hash) return
  if (leaveGuard && !leaveGuard()) return
  location.hash = hash
  for (const fn of listeners) fn()
}
