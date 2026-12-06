import { holdWindow } from './keepAlive'
import { clearChatCache } from './chatCache'
import { clearDrawingCache } from './components/drawing/cache'
import { clearPanelCache, invalidatePanelPrefix } from './panelCache'
// 接口调用：登录、问答（SSE 流式）、反馈、项目信息、规范清单。Cookie 由浏览器自动携带（同源）。
import type {
  AuthLoginResult, Health, LocalSettings, ConnectionResult, RegBuildUploadResp, RegBuildStatus, UpdateCheckResult, UpdateStatus, ChatResult, LibClause, LibDoc, LibInfo, LibSharedResp, LibSharesResp, Scope, DrawingAnnotations, DrawingPremise, DrawingQuota, DrawingRules, DrawingTask, DrawingTaskItem, FeedbackValue, Me, ProjectInfo, ProjectUpdate, Quota,
  CanvasInfo, ConfirmBody, DrawingConfirm, DrawingLayout, Resolution, RevisionRow, RestoredTurn, SessionItem, StageKey, StandardInfo, InfoDiff, ProjectBody, ProjectDetail, SidebarData,
  MemoryImportPreview, MemoryImportResult, MemoryItem, MemoryScope, CommentAnchorIn, CommentThreadData, WallsInfo,
  CheckRule, RuleAffected, RuleBody, RuleConflict, RulePlace, RulePreview, RuleStatus,
  PendingProposalsResp, ApplyProposalsResp,
  EventsData, Member, MembersData,
  DrawingResult, MyRule, MyRuleCatalog, MyRuleDraft, MyRuleEvalResult, MyRuleSaveResult, MyRuleValidateResult, ProjectMyRulesResp,
} from './types'

export class ApiError extends Error {
  status: number
  code: string
  extra: Record<string, unknown>
  constructor(status: number, code: string, message: string, extra: Record<string, unknown> = {}) {
    super(message)
    this.status = status
    this.code = code
    this.extra = extra
  }
}

function isAuthTransition(url: string): boolean {
  return url.startsWith('/api/logout')
    || url.startsWith('/api/auth/login')
    || url.startsWith('/api/auth/register')
    || url.startsWith('/api/auth/reset')
}

/** 仅对可能影响图纸画布 / 功能格局 / 批注的写操作清空图纸缓存；规范检索反馈、解决确认、记忆、个人规范库等无关写入不再误清图纸缓存。 */
function shouldClearDrawingCache(url: string, method: string): boolean {
  if (method === 'GET' || method === 'HEAD') return false
  if (isAuthTransition(url)) return true
  if (url.startsWith('/api/drawing/')) {
    if (url.endsWith('/check-rules/preview')) return false
    return true
  }
  if (url.startsWith('/api/projects/')) {
    if (url.includes('/memories')) return false
    return true
  }
  if (url === '/api/my-rules' || url.startsWith('/api/my-rules/')) {
    if (url.endsWith('/validate') || url.endsWith('/find-clause') || url.endsWith('/trial')) return false
    return true
  }
  if (url.startsWith('/api/session/')) {
    if (url.endsWith('/resolution') || url.endsWith('/memories') || url.endsWith('/title')) return false
    return true
  }
  return false
}

/** 按写操作路径做精细化面板缓存失效，避免其他入口写入后读到陈旧列表 */
function invalidatePanelsForWrite(url: string, method: string): void {
  if (method === 'GET' || method === 'HEAD') return
  if (isAuthTransition(url)) { clearPanelCache(); return }
  if (url.startsWith('/api/projects')) {
    if (url.endsWith('/demo/reset')) {
      invalidatePanelPrefix('mem:')
      invalidatePanelPrefix('project:')
      invalidatePanelPrefix('check-rules:')
      invalidatePanelPrefix('proj-my-rules:')
      invalidatePanelPrefix('members:')
      invalidatePanelPrefix('events:')
      invalidatePanelPrefix('proj-counts:')
      invalidatePanelPrefix('pending-proposals:')
      invalidatePanelPrefix('rule-places:')
      invalidatePanelPrefix('lib:')
      return
    }
    if (url.includes('/memories')) {
      invalidatePanelPrefix('mem:')
      invalidatePanelPrefix('project:')
      invalidatePanelPrefix('events:')
      return
    }
    if (url.includes('/members') || url.endsWith('/leave')) {
      invalidatePanelPrefix('members:')
      invalidatePanelPrefix('project:')
      invalidatePanelPrefix('events:')
      invalidatePanelPrefix('lib:')
      return
    }
    invalidatePanelPrefix('project:')
    invalidatePanelPrefix('events:')
    if (method === 'DELETE') {
      invalidatePanelPrefix('mem:')
      invalidatePanelPrefix('check-rules:')
      invalidatePanelPrefix('proj-my-rules:')
      invalidatePanelPrefix('members:')
      invalidatePanelPrefix('proj-counts:')
      invalidatePanelPrefix('lib:')
    }
    return
  }
  if (url.startsWith('/api/memories')) {
    if (url === '/api/memories/import') return // 预览不写库
    invalidatePanelPrefix('mem:')
    invalidatePanelPrefix('project:')
    invalidatePanelPrefix('events:')
    return
  }
  if (url.startsWith('/api/my-rules')) {
    if (url.endsWith('/validate') || url.endsWith('/find-clause') || url.endsWith('/trial')) return
    invalidatePanelPrefix('my-rules:')
    invalidatePanelPrefix('proj-my-rules:')
    return
  }
  if (url.startsWith('/api/library/')) {
    invalidatePanelPrefix('lib:')
    return
  }
  if (url.startsWith('/api/drawing/')) {
    if (url.endsWith('/check-rules/preview')) return
    if (url.includes('/check-rules') || url.includes('/pending-proposals')) {
      invalidatePanelPrefix('check-rules:')
      invalidatePanelPrefix('rule-places:')
      invalidatePanelPrefix('pending-proposals:')
      invalidatePanelPrefix('events:')
      invalidatePanelPrefix('proj-counts:')
      return
    }
    invalidatePanelPrefix('pending-proposals:')
    invalidatePanelPrefix('proj-counts:')
    invalidatePanelPrefix('events:')
    invalidatePanelPrefix('my-rules:drawings')
    return
  }
  if (url.startsWith('/api/session/')) {
    if (url.endsWith('/memories')) {
      invalidatePanelPrefix('mem:')
      return
    }
    if (url.includes('/comments')) {
      invalidatePanelPrefix('pending-proposals:')
      invalidatePanelPrefix('events:')
      return
    }
    invalidatePanelPrefix('project:')
    invalidatePanelPrefix('events:')
    invalidatePanelPrefix('proj-counts:')
  }
}

async function fail(r: Response): Promise<never> {
  if (r.status === 401) { clearDrawingCache(); clearChatCache(); clearPanelCache() }
  let body: Record<string, unknown> = {}
  try { body = await r.json() } catch { /* 非 JSON 响应 */ }
  const detail = body.detail
  const message = typeof detail === 'string' ? detail : r.status >= 500 ? '服务暂时不可用，请稍后重试' : '请求失败'
  throw new ApiError(r.status, String(body.code ?? ''), message, body)
}

async function json<T>(url: string, init?: RequestInit): Promise<T> {
  const taskId = url.match(/^\/api\/drawing\/check\/([^/?]+)/)?.[1]
  const release = taskId && init?.method && !['GET', 'HEAD'].includes(init.method.toUpperCase()) ? holdWindow('drawing:' + decodeURIComponent(taskId)) : undefined
  try {
    const r = await fetch(url, { credentials: 'same-origin', ...init })
    if (!r.ok) return fail(r)
    const method = (init?.method || 'GET').toUpperCase()
    if (method !== 'GET') {
      if (isAuthTransition(url)) clearChatCache()
      if (shouldClearDrawingCache(url, method)) clearDrawingCache()
      invalidatePanelsForWrite(url, method)
    }
    return await r.json() as T
  } finally { release?.() }
}

const post = (body: unknown): RequestInit => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

export const getMe = () => json<Me>('/api/me')
export const getHealth = (init?: RequestInit) => json<Health>('/api/health', init)
export const getLocalSettings = () => json<LocalSettings>('/api/local/settings')
export const saveLocalSettings = (values: Record<string, string>) => json<LocalSettings>('/api/local/settings', { ...post(values), method: 'PUT' })
export const testLocalSettings = () => json<ConnectionResult>('/api/local/settings/test', { method: 'POST' })
export function uploadRegBuildFiles(files: File[], batchId?: string) {
  const f = new FormData()
  if (batchId) f.append('batch_id', batchId)
  for (const file of files) f.append('files', file, file.name)
  return json<RegBuildUploadResp>('/api/local/regbuild/upload', { method: 'POST', body: f })
}
export const startRegBuild = (batchId?: string) =>
  json<RegBuildStatus>('/api/local/regbuild/start', post(batchId ? { batch_id: batchId } : {}))
export const getRegBuildStatus = (signal?: AbortSignal) =>
  json<RegBuildStatus>('/api/local/regbuild/status', { cache: 'no-store', signal })
export const cancelRegBuild = () => json<RegBuildStatus & { ok: boolean }>('/api/local/regbuild/cancel', { method: 'POST' })
export const checkAppUpdate = () => json<UpdateCheckResult>('/api/update/check')
export const getUpdateStatus = () => json<UpdateStatus>('/api/local/update/status')
export const startAppUpdate = () => json<UpdateStatus>('/api/local/update/start', { method: 'POST' })
export const cancelAppUpdate = () => json<UpdateStatus & { ok: boolean }>('/api/local/update/cancel', { method: 'POST' })
export const authLogin = (username: string, password: string) =>
  json<AuthLoginResult>('/api/auth/login', post({ username, password }))
export const authRegister = (username: string, password: string) =>
  json<AuthLoginResult>('/api/auth/register', post({ username, password }))
export const setSecq = (question: string, answer: string) =>
  json<{ ok: boolean }>('/api/auth/secq', post({ question, answer }))
export const getSecq = (username: string) =>
  json<{ question: string }>(`/api/auth/secq?username=${encodeURIComponent(username)}`)
export const resetPassword = (username: string, answer: string, new_password: string) =>
  json<{ ok: boolean; uid: string; username: string; need_secq: boolean; must_change: boolean } & Quota>('/api/auth/reset', post({ username, answer, new_password }))
export const changePassword = (old_password: string, new_password: string) =>
  json<{ ok: boolean; uid: string; username: string; must_change: boolean; need_secq: boolean }>('/api/auth/password', post({ old_password, new_password }))
export const logout = () => json<{ ok: boolean }>('/api/logout', { method: 'POST' })
export const getStandards = () => json<{ count: number; standards: StandardInfo[]; last_checked_at?: string | number | null }>('/api/standards')
/** 阶段 6：本地版"已处理，不再提示"（在线模式 404 not_available） */
export const dismissRegNotice = (id: number) => json<{ ok: boolean }>(`/api/reg-notices/${id}/dismiss`, { method: 'POST' })

export const listSessions = () => json<{ sessions: SessionItem[] }>('/api/sessions')
export const getTurns = (sid: string, signal?: AbortSignal) =>
  json<{ session_id: string; project_info: ProjectInfo; turns: RestoredTurn[]; resolution: Resolution | null }>(`/api/session/${sid}/turns`, signal ? { signal } : undefined)
export const setResolution = (sid: string, value: Resolution) =>
  json<{ ok: boolean; resolution: Resolution }>(`/api/session/${sid}/resolution`, post({ value }))
export const deleteSession = (sid: string) => json<{ ok: boolean }>(`/api/session/${sid}`, { method: 'DELETE' })

/** 阶段 3 任务 ④：图纸窗口的全部评论串；这份图纸所在的图纸窗口（还没有时 session_id 为 null，第一次评论时由 /api/chat 新建） */
export const getComments = (sid: string) => json<{ session_id: string; threads: CommentThreadData[] }>(`/api/session/${sid}/comments`)
export const getDrawingWindow = (taskId: string) => json<{ task_id: string; session_id: string | null }>(`/api/drawing/window/${encodeURIComponent(taskId)}`)

export const getSessionProject = (sid: string) => json<{ project_info: ProjectInfo }>(`/api/session/${sid}/project`)
export const patchSessionProject = (sid: string, patch: Record<string, string | number | null | boolean>) =>
  json<{ project_info: ProjectInfo; project_updates: ProjectUpdate[] }>(`/api/session/${sid}/project`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
  })

/* ---------- 阶段 2：左栏、项目与窗口（docs/检索模块设计.md 第 7.9 节） ---------- */
export const getSidebar = () => json<SidebarData>('/api/sidebar')
export const createProject = (body: ProjectBody) => json<ProjectDetail>('/api/projects', post(body))
export const getProject = (id: string) => json<ProjectDetail>(`/api/projects/${encodeURIComponent(id)}`)
/** 项目编辑：info 整体替换（提交 6 个字段，没填的不传即清除） */
export const patchProject = (id: string, body: Partial<ProjectBody> & { base_updated_at?: number }) =>
  json<ProjectDetail>(`/api/projects/${encodeURIComponent(id)}`, { ...post(body), method: 'PATCH' })
export const deleteProject = (id: string) =>
  json<{ ok: boolean; deleted_windows: number; purged_drawings: number }>(`/api/projects/${encodeURIComponent(id)}`, { method: 'DELETE' })
export const resetDemoProject = (id: string) =>
  json<{ ok: boolean; project_id: string }>(`/api/projects/${encodeURIComponent(id)}/demo/reset`, post({ confirm: true }))
/** 窗口重命名：空内容恢复自动标题，上限 40 字 */
export const renameSession = (sid: string, title: string) =>
  json<{ id: string; title: string; custom: boolean }>(`/api/session/${encodeURIComponent(sid)}/title`, { ...post({ title }), method: 'PATCH' })
/** 窗口移入项目。窗口信息与项目信息不一致且没带 info_choice 时后端返回 409 info_mismatch，ApiError.extra.diffs 是差异列表 */
export const moveSession = (sid: string, projectId: string, infoChoice?: 'use_project' | 'keep') =>
  json<{ ok: boolean; session_id: string; project_id: string; info_mismatch: boolean }>(
    `/api/session/${encodeURIComponent(sid)}`, { ...post(infoChoice ? { project_id: projectId, info_choice: infoChoice } : { project_id: projectId }), method: 'PATCH' })
export const mismatchDiffs = (e: ApiError): InfoDiff[] => (Array.isArray(e.extra.diffs) ? (e.extra.diffs as InfoDiff[]) : [])
/** 图纸窗口关联的检查任务（点左栏的图纸窗口时用） */
export const getSessionDrawing = (sid: string, signal?: AbortSignal) => json<{ session_id: string; drawing_task_id: string | null }>(`/api/session/${encodeURIComponent(sid)}/drawing`, signal ? { signal } : undefined)

/* ---------- 阶段 2 任务 ③：记忆（docs/检索模块设计.md 第 7.10 节）；错误一律显示后端的 detail（400 / 409 等由 ApiError.message 带出） ---------- */
const memBase = (s: MemoryScope) => (s.kind === 'project' ? `/api/projects/${encodeURIComponent(s.id)}` : `/api/session/${encodeURIComponent(s.id)}`)
export const listMemories = (s: MemoryScope) => json<{ memories: MemoryItem[] }>(`${memBase(s)}/memories`)
export const addMemory = (s: MemoryScope, category: string, text: string) =>
  json<MemoryItem>(`${memBase(s)}/memories`, post({ category, text }))
export const editMemory = (id: string, body: { category?: string; text?: string }) =>
  json<MemoryItem>(`/api/memories/${encodeURIComponent(id)}`, { ...post(body), method: 'PATCH' })
export const forgetMemory = (id: string) => json<{ ok: boolean }>(`/api/memories/${encodeURIComponent(id)}`, { method: 'DELETE' })
export function previewMemoryImport(file: File) {
  const f = new FormData()
  f.append('file', file)
  return json<MemoryImportPreview>('/api/memories/import', { method: 'POST', body: f })
}
export const confirmMemoryImport = (token: string, projectId: string, ids: number[]) =>
  json<MemoryImportResult>('/api/memories/import/confirm', post({ token, project_id: projectId, ids }))

async function downloadBlob(r: Response, fallbackName: string): Promise<string> {
  const cd = r.headers.get('Content-Disposition') || ''
  const star = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(cd)
  let name = fallbackName
  if (star) { try { name = decodeURIComponent(star[1].trim()) } catch { /* 用兜底文件名 */ } }
  const url = URL.createObjectURL(await r.blob())
  const a = document.createElement('a')
  a.href = url; a.download = name
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return name
}

/** 下载项目记忆（Markdown）：文件名取响应头 Content-Disposition 的 filename*（UTF-8），取不到时用 fallbackName */
export async function downloadProjectMemories(projectId: string, fallbackName: string): Promise<string> {
  const r = await fetch(`/api/projects/${encodeURIComponent(projectId)}/memories/export`, { credentials: 'same-origin' })
  if (!r.ok) return fail(r)
  return downloadBlob(r, fallbackName)
}

/** 下载全部有记忆的项目记忆（zip） */
export async function downloadAllMemories(fallbackName = '全部项目记忆.zip'): Promise<string> {
  const r = await fetch('/api/memories/export-all', { credentials: 'same-origin' })
  if (!r.ok) return fail(r)
  return downloadBlob(r, fallbackName)
}

export const sendFeedback = (sessionId: string, turnId: number, rating: 1 | -1, reason: string) =>
  json<{ ok: boolean }>('/api/feedback', post({ session_id: sessionId, turn_id: turnId, rating, reason }))

/* ---------- 图纸自查（接口说明：docs/图纸自查接口说明.md） ---------- */
export const getDrawingRules = () => json<DrawingRules>('/api/drawing/rules')

/** 上传：multipart。urban 以"是 / 否"提交。成功返回 task_id；各类错误由 ApiError 带出（detail 可直接显示，code 见接口说明第 7 节） */
export function uploadDrawing(file: File, premise: DrawingPremise, planAi?: boolean, link?: { sessionId?: string; projectId?: string }, heightSource?: '项目信息' | '用户填写') {
  const f = new FormData()
  f.append('file', file)
  // 阶段 2：带 session_id（已存在的窗口转为图纸窗口）或 project_id（新建图纸窗口放入项目）时，后端在左栏里建出图纸窗口并返回 session_id
  if (link?.sessionId) f.append('session_id', link.sessionId)
  else if (link?.projectId) f.append('project_id', link.projectId)
  f.append('stair_type', premise.stair_type)
  f.append('project', premise.project)
  f.append('urban', premise.urban ? '是' : '否')
  f.append('building_type', premise.building_type)
  if (premise.building_height_m != null) f.append('building_height_m', String(premise.building_height_m))
  if (premise.building_height_m != null && heightSource) f.append('building_height_source', heightSource)       // 阶段 3 任务 ③：建筑高度来自项目信息还是用户填写
  if (planAi != null) f.append('plan_ai', planAi ? '1' : '0')
  return json<{ task_id: string; status: string; stage: string; quota: DrawingQuota; session_id?: string }>('/api/drawing/check', { method: 'POST', body: f })
}

/** 改后复查（V0.5）：上传修改后的图纸，作为这份图纸的下一版；前提默认沿用上一版。不计入每日额度（差异过大时后端按新上传计） */
export function reviseDrawing(taskId: string, file: File, premise?: DrawingPremise) {
  const f = new FormData()
  f.append('file', file)
  if (premise) {                     // 只在用户改过前提时提交；不提交的项后端沿用上一版
    f.append('stair_type', premise.stair_type)
    f.append('project', premise.project)
    f.append('urban', premise.urban ? '是' : '否')
    f.append('building_height_m', premise.building_height_m != null ? String(premise.building_height_m) : '')
  }
  return json<{ task_id: string; status: string; stage: string; revision: number; parent_task_id: string; series_id: string; quota: DrawingQuota }>(
    `/api/drawing/check/${encodeURIComponent(taskId)}/revise`, { method: 'POST', body: f })
}

/** 阶段 3：整套图画布范围、识别布局（房间 / 门）、跳过与提交确认；分块底图地址见 tileUrl（admin：管理后台只读查看） */
export const getDrawingCanvas = (taskId: string, admin = false) =>
  json<CanvasInfo>(`/api${admin ? '/admin' : ''}/drawing/check/${encodeURIComponent(taskId)}/canvas`)
/** version：按这一判定版本显示确认与功能分区（结果页）；不给时按任务当前的确认（确认页） */
export const getDrawingLayout = (taskId: string, version?: number, admin = false) =>
  json<DrawingLayout>(`/api${admin ? '/admin' : ''}/drawing/check/${encodeURIComponent(taskId)}/layout${version == null ? '' : `?version=${version}`}`)
export const getDrawingWalls = (taskId: string, viewId: string) =>
  json<WallsInfo>(`/api/drawing/check/${encodeURIComponent(taskId)}/walls?view_id=${encodeURIComponent(viewId)}`)
export const tileUrl = (taskId: string, z: number, x: number, y: number, admin = false) =>
  `/api${admin ? '/admin' : ''}/drawing/check/${encodeURIComponent(taskId)}/tiles/${z}/${x}/${y}.svg`
export const skipDrawingConfirm = (taskId: string) =>
  json<{ ok: boolean; confirm: DrawingConfirm }>(`/api/drawing/check/${encodeURIComponent(taskId)}/confirm/skip`, { method: 'POST' })
/** baseVersion：页面上这份图纸的 latest_version（阶段 5 冲突检查，已被别人改过 → 409 stale_version）；不给时请求与原来逐字节相同 */
export const confirmDrawing = (taskId: string, body: ConfirmBody, baseVersion?: number) =>
  json<DrawingTask>(`/api/drawing/check/${encodeURIComponent(taskId)}/confirm`, post(baseVersion == null ? body : { ...body, base_version: baseVersion }))
export const getDrawingTask = (taskId: string, version?: number) =>
  json<DrawingTask>(`/api/drawing/check/${encodeURIComponent(taskId)}${version == null ? '' : `?version=${version}`}`)

/** 待后端补充：我的图纸检查记录（未过期，按时间倒序）；后端尚未提供时返回 404，调用方按"没有记录"处理 */
export const listDrawingTasks = () => json<{ tasks: DrawingTaskItem[] }>('/api/drawing/tasks')

/** 重新检查：用修正后的建筑信息重新判定（不重新解析图纸，不计入每日图纸次数）。成功返回新版本的任务（结构同 GET check）；错误由 ApiError 带出（detail 可直接显示）。 */
export interface RecheckBody { premise?: Partial<DrawingPremise>; building?: Record<string, unknown>; objects?: Record<string, unknown>[]; base_version?: number }
export const recheckDrawing = (taskId: string, body: RecheckBody) =>
  json<DrawingTask>(`/api/drawing/check/${encodeURIComponent(taskId)}/recheck`, post(body))

/** 审图批注与修订清单（V0.4）；admin：管理员只读查看 */
export const getDrawingAnnotations = (taskId: string, version?: number, admin = false) =>
  json<DrawingAnnotations>(`/api${admin ? '/admin' : ''}/drawing/check/${encodeURIComponent(taskId)}/annotations${version == null ? '' : `?version=${version}`}`)

/** 逐条设计师反馈：同一条以最后一次为准 */
export const setItemFeedback = (taskId: string, row: RevisionRow, value: FeedbackValue, note: string) =>
  json<{
    key: string; value: FeedbackValue; note: string; at: number; counts: Record<FeedbackValue, number>
    proposal_status?: 'understood' | 'none'; proposal?: import('./types').RuleProposal | null; proposal_message?: string
  }>(
    `/api/drawing/check/${encodeURIComponent(taskId)}/items/${encodeURIComponent(row.object_id)}/feedback`, post({ rule_id: row.rule_id, nth: row.nth, value, note }))

export interface StageEvent { stage: StageKey; status: 'start' | 'done' | 'skipped'; label: string; elapsed_s: number }

export interface StreamHandlers {
  onAccepted?: (d: { session_id: string } & Quota) => void
  onQueued?: (d: { position: number; message: string }) => void
  onStarted?: () => void
  onStage?: (d: StageEvent) => void
}

export const cancelChat = (requestId: string) =>
  json<{ ok: boolean; request_id: string; cancelled: boolean }>('/api/chat/cancel', post({ request_id: requestId }))

/** POST /api/chat/stream：按 SSE 逐条解析事件，返回最终结果；出错抛 ApiError；signal 中止时抛 AbortError。 */
export async function streamChat(
  sessionId: string,
  message: string,
  h: StreamHandlers,
  signal: AbortSignal,
  drawingTaskId?: string,
  scope?: Scope,
  projectId?: string,
  opts?: { requestId?: string; regenerateOf?: string; anchor?: CommentAnchorIn },
): Promise<ChatResult> {
  const body: Record<string, unknown> = { session_id: sessionId, message }
  if (projectId) body.project_id = projectId                    // 阶段 2：新窗口选了项目时，第一条消息带上（后端只在会话首次创建时生效）
  if (drawingTaskId) body.drawing_task_id = drawingTaskId       // 图纸助手的第一条消息：新建会话并关联图纸任务（之后由会话记住）
  if (scope) body.scope = scope                                 // 检索范围（个人规范库）：只有范围开关显示时才传，没有可用文件的用户请求与原来完全一致
  if (opts?.requestId) body.request_id = opts.requestId
  if (opts?.regenerateOf) body.regenerate_of = opts.regenerateOf
  if (opts?.anchor) body.anchor = opts.anchor                   // 阶段 3 任务 ④：图上评论 / 画笔标注的位置（只有图纸窗口接受）
  const r = await fetch('/api/chat/stream', { ...post(body), credentials: 'same-origin', signal })
  if (!r.ok) return fail(r)
  if (!r.body) throw new ApiError(500, 'no_stream', '浏览器不支持流式读取')
  const reader = r.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buf = ''
  let result: ChatResult | null = null
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      let event = ''
      let data = ''
      for (const line of block.split('\n')) {
        if (line.startsWith('event: ')) event = line.slice(7)
        else if (line.startsWith('data: ')) data += line.slice(6)
      }
      if (!event || !data) continue
      const d = JSON.parse(data)
      if (event === 'accepted') h.onAccepted?.(d)
      else if (event === 'queued') h.onQueued?.(d)
      else if (event === 'started') h.onStarted?.()
      else if (event === 'stage') h.onStage?.(d)
      else if (event === 'result') result = d as ChatResult
      else if (event === 'cancelled') throw new DOMException('已停止生成', 'AbortError')
      else if (event === 'error') throw new ApiError(500, d.code ?? 'server_error', d.message ?? '这一轮处理出错，请稍后重试')
    }
  }
  if (!result) throw new ApiError(500, 'no_result', '连接中断，没有收到结果，请重试')
  return result
}

/* ---------- 个人规范库（接口说明：docs/个人规范库接口说明.md） ---------- */
export const libInfo = () => json<LibInfo>('/api/library/info')
export const libDocs = () => json<{ docs: LibDoc[] }>('/api/library/docs')
export const libDoc = (id: string) => json<LibDoc>(`/api/library/docs/${encodeURIComponent(id)}`)

/** 上传 PDF：multipart，agree 为用户已勾选 texts.agreement。各类错误由 ApiError 带出（detail 可直接显示，code 见接口说明第 8 节） */
export function libUpload(file: File, agree: boolean) {
  const f = new FormData()
  f.append('file', file)
  f.append('agree', agree ? 'true' : 'false')
  return json<LibDoc>('/api/library/upload', { method: 'POST', body: f })
}

export const libClauses = (id: string, offset: number, limit: number) =>
  json<{ items: LibClause[]; total: number; offset: number; limit: number }>(`/api/library/docs/${encodeURIComponent(id)}/clauses?offset=${offset}&limit=${limit}`)
export const libClause = (id: string, clauseId: string) =>
  json<{ items: LibClause[]; total: number }>(`/api/library/docs/${encodeURIComponent(id)}/clauses?clause_id=${encodeURIComponent(clauseId)}`)

export const libPatch = (id: string, patch: Partial<{ name: string; code: string; implement_date: string }>) =>
  json<LibDoc>(`/api/library/docs/${encodeURIComponent(id)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
  })
export const libConfirm = (id: string) => json<LibDoc>(`/api/library/docs/${encodeURIComponent(id)}/confirm`, { method: 'POST' })
export const libRetry = (id: string) => json<LibDoc>(`/api/library/docs/${encodeURIComponent(id)}/retry`, { method: 'POST' })
/** 重新识别这一页（11/06）：返回排队中的文件，轮询到回到原状态 */
export const libReocr = (id: string, page: number) =>
  json<LibDoc>(`/api/library/docs/${encodeURIComponent(id)}/pages/${page}/reocr`, { method: 'POST' })
export const libDelete = (id: string) =>
  json<{ ok: boolean; doc_id: string; deleted: boolean; used: number; max_docs: number }>(`/api/library/docs/${encodeURIComponent(id)}`, { method: 'DELETE' })
export const libDocShares = (id: string) =>
  json<LibSharesResp>(`/api/library/docs/${encodeURIComponent(id)}/shares`)
export const libSaveDocShares = (id: string, projectIds: string[], confirm?: boolean) =>
  json<LibSharesResp>(`/api/library/docs/${encodeURIComponent(id)}/shares`, {
    ...post(confirm === undefined ? { project_ids: projectIds } : { project_ids: projectIds, confirm }),
    method: 'PUT',
  })
export const libSharedDocs = () => json<LibSharedResp>('/api/library/shared')

/* ---------- 阶段 4：核对口径（docs/图纸自查接口说明.md 第 13 节）；错误一律显示后端的 detail ---------- */
const ruleBase = (taskId: string) => `/api/drawing/check/${encodeURIComponent(taskId)}/check-rules`
/** 预览不写库：结果页与待确认页都可用 */
export const previewCheckRule = (taskId: string, body: RuleBody) => json<RulePreview>(`${ruleBase(taskId)}/preview`, post(body))
/** 保存口径并立即套用：返回新版本的任务（结构同 GET check），另附 rule、affected_tasks、skipped_tasks */
export const createCheckRule = (taskId: string, body: RuleBody) =>
  json<DrawingTask & { rule?: CheckRule; affected_tasks?: RuleAffected[]; skipped_tasks?: RuleAffected[] }>(ruleBase(taskId), post(body))
export const listProjectCheckRules = (projectId: string) =>
  json<{ project_id: string; rules: CheckRule[]; total: number }>(`/api/projects/${encodeURIComponent(projectId)}/check-rules`)
export const getCheckRulePlaces = (ruleId: string) =>
  json<{ rule: CheckRule; applied: RulePlace[]; not_applied: RulePlace[]; excluded: RulePlace[]; conflicts: RuleConflict[] }>(`/api/drawing/check-rules/${encodeURIComponent(ruleId)}/places`)
export const patchCheckRule = (ruleId: string, body: { text?: string; status?: RuleStatus }) =>
  json<{ ok: boolean; rule: CheckRule; affected_tasks: RuleAffected[]; skipped_tasks: RuleAffected[] }>(`/api/drawing/check-rules/${encodeURIComponent(ruleId)}`, { ...post(body), method: 'PATCH' })
export const deleteCheckRule = (ruleId: string) =>
  json<{ ok: boolean; rule_id: string; affected_tasks: RuleAffected[]; skipped_tasks: RuleAffected[] }>(`/api/drawing/check-rules/${encodeURIComponent(ruleId)}`, { method: 'DELETE' })
/** 单处排除（"这处不适用"）与取消排除：返回 task（这份图纸排除后的最新版本）与受影响的其他图纸 */
export const excludeCheckRule = (ruleId: string, body: { task_id: string; object_id: string }) =>
  json<{ ok: boolean; rule: CheckRule; task: DrawingTask | null; affected_tasks: RuleAffected[]; skipped_tasks: RuleAffected[] }>(`/api/drawing/check-rules/${encodeURIComponent(ruleId)}/exclude`, post(body))
export const unexcludeCheckRule = (ruleId: string, body: { task_id: string; object_id: string }) =>
  json<{ ok: boolean; rule: CheckRule; task: DrawingTask | null; affected_tasks: RuleAffected[]; skipped_tasks: RuleAffected[] }>(`/api/drawing/check-rules/${encodeURIComponent(ruleId)}/unexclude`, post(body))

export const getPendingProposals = (taskId: string) =>
  json<PendingProposalsResp>(`/api/drawing/check/${encodeURIComponent(taskId)}/pending-proposals`)
export const dismissPendingProposal = (taskId: string, proposalId: string) =>
  json<{ ok: boolean; id: string }>(`/api/drawing/check/${encodeURIComponent(taskId)}/pending-proposals/${encodeURIComponent(proposalId)}/dismiss`, post({}))
export const applyPendingProposals = (taskId: string, body: { proposal_ids: string[]; base_version?: number; confirm_fail?: boolean; confirm_fail_ids?: string[] }) =>
  json<ApplyProposalsResp>(`/api/drawing/check/${encodeURIComponent(taskId)}/pending-proposals/apply`, post(body))

export const deleteCommentThread = (sessionId: string, threadId: number) =>
  json<{ ok: boolean; thread_id: number }>(`/api/session/${encodeURIComponent(sessionId)}/comments/${encodeURIComponent(String(threadId))}`, { method: 'DELETE' })

export const undoCommentChange = (taskId: string, changeId: string, baseVersion?: number) =>
  json<DrawingTask & { undone_change: { change_id: string; status: string; undo_version: number } }>(
    `/api/drawing/check/${encodeURIComponent(taskId)}/changes/${encodeURIComponent(changeId)}/undo`,
    post(baseVersion !== undefined ? { base_version: baseVersion } : {}),
  )

/* ---------- 阶段 5：项目成员、冲突、操作记录（docs/检索模块设计.md 第 7.14、7.15 节）；错误一律显示后端的 detail ---------- */
const memberBase = (pid: string) => `/api/projects/${encodeURIComponent(pid)}/members`
export const getMembers = (pid: string) => json<MembersData>(memberBase(pid))
export const addMember = (pid: string, username: string) => json<{ ok: boolean; member: Member }>(memberBase(pid), post({ username }))
export const removeMember = (pid: string, uid: string) => json<{ ok: boolean }>(`${memberBase(pid)}/${encodeURIComponent(uid)}`, { method: 'DELETE' })
export const leaveProject = (pid: string) => json<{ ok: boolean }>(`/api/projects/${encodeURIComponent(pid)}/leave`, { method: 'POST' })
export function getProjectEvents(pid: string, o: { uid?: string; seriesId?: string; before?: number | null; limit?: number } = {}) {
  const q = new URLSearchParams()
  if (o.uid) q.set('uid', o.uid)
  if (o.seriesId) q.set('series_id', o.seriesId)
  if (o.before != null) q.set('before', String(o.before))
  if (o.limit) q.set('limit', String(o.limit))
  const qs = q.toString()
  return json<EventsData>(`/api/projects/${encodeURIComponent(pid)}/events${qs ? `?${qs}` : ''}`)
}

/** 409 stale_version（别人已改过）：返回提示文字（后端 detail）与修改人；不是这个错误返回 null */
export function staleOf(e: unknown): { message: string; by: string } | null {
  if (!(e instanceof ApiError) || e.status !== 409 || e.code !== 'stale_version') return null
  return { message: e.message, by: typeof e.extra.by === 'string' && e.extra.by ? e.extra.by : '项目成员' }
}

/* ---------- 阶段 7：我的规则（docs/图纸自查接口说明.md 第 19 节） ---------- */
export const listMyRules = () => json<{ rules: MyRule[] }>('/api/my-rules')
export const getMyRuleCatalog = () => json<MyRuleCatalog>('/api/my-rules/catalog')
export const getMyRule = (ruleId: string) => json<MyRule>(`/api/my-rules/${encodeURIComponent(ruleId)}`)
export const validateMyRule = (draft: MyRuleDraft) => json<MyRuleValidateResult>('/api/my-rules/validate', post(draft))
export interface MyRuleClauseCandidate {
  standard_code: string
  clause_id: string
  tier: 'official' | 'personal'
  snippet: string
}
export const findMyRuleClause = (body: Pick<MyRuleDraft, 'name' | 'metric' | 'op' | 'value' | 'unit'> & {
  object: MyRuleDraft['object'] | ''
  library: MyRuleClauseCandidate['tier']
}, signal: AbortSignal) => json<{ candidates: MyRuleClauseCandidate[]; message?: string }>(
  '/api/my-rules/find-clause', { ...post(body), signal },
)
export const createMyRule = (draft: MyRuleDraft) => json<MyRuleSaveResult>('/api/my-rules', post(draft))
export const updateMyRule = (ruleId: string, draft: MyRuleDraft) =>
  json<MyRuleSaveResult>(`/api/my-rules/${encodeURIComponent(ruleId)}`, { ...post(draft), method: 'PUT' })
export const deleteMyRule = (ruleId: string) =>
  json<{ ok: boolean }>(`/api/my-rules/${encodeURIComponent(ruleId)}`, { method: 'DELETE' })
export const pauseMyRule = (ruleId: string) =>
  json<MyRule>(`/api/my-rules/${encodeURIComponent(ruleId)}/pause`, post({}))
export const resumeMyRule = (ruleId: string) =>
  json<MyRule>(`/api/my-rules/${encodeURIComponent(ruleId)}/resume`, post({}))
export const setMyRuleGlobal = (ruleId: string, value: boolean) =>
  json<MyRule>(`/api/my-rules/${encodeURIComponent(ruleId)}/global`, post({ value }))
export const trialMyRule = (ruleId: string, taskId: string) =>
  json<MyRuleEvalResult>(`/api/my-rules/${encodeURIComponent(ruleId)}/trial`, post({ task_id: taskId }))
export const confirmMyRule = (ruleId: string) =>
  json<MyRule>(`/api/my-rules/${encodeURIComponent(ruleId)}/confirm`, post({}))
export const getProjectMyRules = (projectId: string) =>
  json<ProjectMyRulesResp>(`/api/my-rules/projects/${encodeURIComponent(projectId)}`)
export const putProjectMyRules = (projectId: string, ruleIds: string[]) =>
  json<ProjectMyRulesResp>(`/api/my-rules/projects/${encodeURIComponent(projectId)}`, { ...post({ rule_ids: ruleIds }), method: 'PUT' })
export const rejudgeMyRules = (taskId: string) =>
  json<DrawingResult>(`/api/my-rules/tasks/${encodeURIComponent(taskId)}/rejudge`, post({}))
