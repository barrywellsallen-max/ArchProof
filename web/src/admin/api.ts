// 管理后台接口（/api/admin/*）。独立的管理员 Cookie，与用户端互不相通。
import type { ChatResult, DrawingTask, UpdateCheckResult } from '../types'

export class AdminError extends Error {
  status: number
  code: string
  /** 错误响应的完整 JSON（如 410 时附带的任务统计信息） */
  body: Record<string, unknown>
  constructor(status: number, code: string, message: string, body: Record<string, unknown> = {}) { super(message); this.status = status; this.code = code; this.body = body }
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { credentials: 'same-origin', ...init })
  if (!r.ok) {
    let b: { detail?: unknown; code?: string } = {}
    try { b = await r.json() } catch { /* 非 JSON */ }
    if (r.status === 403 && ['must_change_password', 'owner_only'].includes(b.code ?? '')) window.dispatchEvent(new CustomEvent('admin-permission', { detail: b.code }))
    throw new AdminError(r.status, b.code ?? '', typeof b.detail === 'string' ? b.detail : '请求失败', b as Record<string, unknown>)
  }
  return r.json() as Promise<T>
}
const json = (method: string, body?: unknown): RequestInit => ({ method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) })

export interface Ratio { num: number; den: number; rate: number | null; small: boolean }
export interface Avg { num: number; den: number; value: number | null; small: boolean }

export interface SourceStats {
  answers: number; up: number; down: number; good_rate: Ratio; sessions: number
  resolution: { rate: Ratio; resolved: number; partial: number; unresolved: number; skipped: number; confirmed: number }
}

export interface Overview {
  range: string
  task_question_count: number
  participants: number
  total_users: number
  sessions: number
  turns: number
  answers: number
  good_rate: Ratio
  up: number
  down: number
  unrated: number
  feedback_coverage: Ratio
  resolution: { rate: Ratio; resolved: number; partial: number; unresolved: number; skipped: number; confirmed: number; unconfirmed: number }
  confirm_rate: Ratio
  willingness: { avg_self_turns: Avg; avg_active_days: Avg; task_done: Ratio }
  modes: Record<string, number>
  abnormal: { timeout: number; fallback: number; degraded: number }
  latency: { p50: number | null; p90: number | null; max: number | null; n: number }
  trend: { day: string; turns: number; up: number; down: number; good_rate: Ratio }[]
  /** 阶段 6：连续抓取失败 ≥ 2 次时才有 */
  reg_watch_alert?: RegWatchAlert
  by_major: { major: string; turns: number; users: number; up: number; down: number; good_rate: Ratio }[]
  /** 图纸自查统计（范围同 range）：上传、完成（含整图问题）、整图问题、失败与超时、完成任务的平均耗时、图纸对话轮数及其好评 */
  /** 个人规范库（范围同 range）：引用了个人库的回答（会话中任一轮引用了个人库，该会话计入 personal）与其余回答分开统计 */
  by_source?: { personal: SourceStats; official: SourceStats }
  drawing?: { uploads: number; done: number; whole_problems: number; failed: number; avg_seconds: number | null; chat_turns: number; chat_up: number; chat_down: number; chat_good_rate: Ratio; item_feedback?: { resolved: number; unresolved: number; disagree: number; noted?: number; resolved_by_recheck?: number; resolved_manual?: number }
    /** V0.5：复查上传次数、因与上一版差异过大转为新检查的次数 */
    revisions?: number; revise_converted?: number }
}

/** 日志里的一行：对话轮（record = turn）或图纸上传记录（record = task），两类按时间倒序合并（后端 10/22，见 docs/图纸自查_前端待后端补充.md 第 7 节） */
export type Module = 'qa' | 'drawing'
export interface LogItem {
  record?: 'turn'
  /** 关联了图纸任务的会话里的各轮为 drawing，其余为 qa */
  module?: Module
  drawing_task_id?: string | null
  filename?: string | null
  /** 阶段 3 任务 ④：图上的评论标注 / 画笔标注轮，写法"图上评论：视图图名 · 位置"（只有图名与可读位置，不含坐标）；其余轮没有这个字段 */
  comment?: string
  turn_id: number
  session_id: string
  created_at: number
  uid: string
  major: string
  years: string
  org: string
  question: string
  mode: string
  feedback: number | null
  feedback_reason: string
  total_s: number | null
  abnormal: boolean
  flags: { timeout: boolean; fallback: boolean; degraded: boolean }
  resolution: string | null
  seq: number | null
  kind: 'task' | 'self'
  /** V0.10：用户在前端软删除的图上评论，管理后台照常保留并标"已删除" */
  deleted?: boolean
}
export interface TaskRow {
  record: 'task'
  module: 'drawing'
  task_id: string
  created_at: number
  uid: string
  major: string
  years: string
  org: string
  filename: string
  drawing_status: string
  drawing_status_label: string
  overall: string | null
  /** 四档计数（按检查项计）；未完成或失败为 null */
  counts: { 问题: number; 建议: number; 需核对: number; 未发现问题: number } | null
  seconds: number | null
  counted: boolean
  recheck_count: number
  chat_turns: number
  abnormal: boolean
  error: string
}
export type LogRow = LogItem | TaskRow
export const isTask = (r: LogRow): r is TaskRow => r.record === 'task'

export interface LogDetailData extends LogItem {
  rewritten: string
  route: string
  answer: string
  tools: { name: string; args?: unknown; status?: string; ms?: number; mode?: string; error?: string; errors?: string[]; by?: string }[]
  stages: Record<string, number>
  tokens: number
  project: Record<string, string | number>
  result: ChatResult | null
  legacy: boolean
}
export interface UserRow {
  uid: string
  username?: string
  major: string
  years: string
  org: string
  disabled: boolean
  must_change?: boolean
  status?: string
  projects_count?: number
  created_at: number
  last_login_at?: number | null
  used_today: number
  turns: number
  up: number
  down: number
  good_rate: Ratio
  last_active: number | null
  drawing_turns?: number
  /** 个人规范库：只有数量，不含文件名与内容；后台不提供查看或下载用户文件的入口 */
  personal_library?: { docs: number; pages: number; ocr_pages: number; by_status: Record<string, number> }
}
/** 阶段 6：规范时效监测（方案第 10 节） */
export interface RegWatchRun { started_at: number | string | null; finished_at: number | string | null; ok: boolean; error_kind: string | null; message: string; new_count: number; related_count: number; trigger?: string }
export interface RegWatchStatus {
  enabled: boolean; source_url: string; interval_days: number
  last_run: RegWatchRun | null; last_success_at: number | string | null; consecutive_failures: number
}
export interface RegNoticeRow {
  id: number; title: string; publisher: string; published_date: string; source_url: string; change_type: string; related: boolean
  affected: { code: string; name: string; qa_enabled?: boolean }[]
  match: unknown[]
  attachments: { name: string; url: string }[]
  status: 'pending' | 'ignored' | 'checking' | 'written' | 'unrelated'
  status_by: string | null; status_at: number | string | null
}
export type RegNoticeFilter = 'pending' | 'done' | 'all'
/** 概览页：连续抓取失败 ≥ 2 次才有 */
export interface RegWatchAlert { consecutive_failures: number; last_error: string; last_success_at: number | string | null }
export interface Choices { major: string[]; years: string[]; org: string[] }
export interface Tags { major: string; years: string; org: string }
export interface AdminMe { username: string; role: 'owner' | 'admin'; must_change_password: boolean; has_owner: boolean; owner_reset_at: number | null; demo: boolean; task_question_count: number; choices: Choices; drawing_notices?: string[] }
export interface AdminRow { username: string; role: string; disabled: boolean; must_change_password: boolean; created_at: number; last_login_at: number | null }
export interface AuditRow { id: number; created_at: number; actor: string; action: string; target: string; detail: string }
export type Filters = Partial<Record<'uid' | 'major' | 'date_from' | 'date_to' | 'mode' | 'feedback' | 'resolution' | 'kind' | 'module' | 'drawing_status', string>> & { abnormal?: boolean }

export function query(f: Filters, extra: Record<string, string | number> = {}): string {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries({ ...f, ...extra })) if (v !== undefined && v !== '' && v !== false) p.set(k, String(v))
  return p.toString()
}

export const adminApi = {
  status: () => call<{ demo: boolean }>('/api/admin/status'),
  me: () => call<AdminMe>('/api/admin/me'),
  admins: () => call<{ admins: AdminRow[] }>('/api/admin/admins'),
  audit: (limit = 50) => call<{ audit: AuditRow[] }>(`/api/admin/audit?limit=${limit}`),
  manageAdmin: (action: string, username: string, owner_password = '') => call<{ temp_password?: string; username?: string }>(`/api/admin/admins${action === 'add' ? '' : '/' + action}`, json('POST', { username, owner_password })),
  login: (username: string, password: string) => call<{ ok: boolean; username: string }>('/api/admin/login', json('POST', { username, password })),
  logout: () => call<{ ok: boolean }>('/api/admin/logout', json('POST')),
  overview: (range: string) => call<Overview>(`/api/admin/overview?range=${range}`),
  logs: (f: Filters, page: number, pageSize = 20) => call<{ total: number; page: number; page_size: number; module?: string; items: LogRow[] }>(`/api/admin/logs?${query(f, { page, page_size: pageSize })}`),
  detail: (id: number) => call<LogDetailData>(`/api/admin/logs/${id}`),
  /** 管理员只读查看图纸任务结果（结构同用户接口，不含 quota；到期 410 带说明与统计信息） */
  drawingTask: (taskId: string, version?: number) => call<DrawingTask>(`/api/admin/drawing/check/${encodeURIComponent(taskId)}${version == null ? '' : `?version=${version}`}`),
  exportUrl: (f: Filters) => `/api/admin/logs/export?${query(f)}`,
  users: () => call<{ users: UserRow[]; choices: Choices }>('/api/admin/users'),
  editUser: (uid: string, t: Tags) => call<{ ok: boolean }>(`/api/admin/users/${encodeURIComponent(uid)}`, json('PATCH', t)),
  setDisabled: (uid: string, disabled: boolean) => call<{ ok: boolean }>(`/api/admin/users/${encodeURIComponent(uid)}/${disabled ? 'disable' : 'enable'}`, json('POST')),
  tempPassword: (uid: string) => call<{ uid: string; temp_password: string }>(`/api/admin/users/${encodeURIComponent(uid)}/temp-password`, json('POST')),
  regWatch: () => call<RegWatchStatus>('/api/admin/reg-watch'),
  regWatchRun: () => call<unknown>('/api/admin/reg-watch/run', json('POST')),
  regNotices: (status: RegNoticeFilter) => call<{ notices: RegNoticeRow[] }>(`/api/admin/reg-notices?status=${status}`),
  regNoticeAct: (id: number, act: 'ignore' | 'confirm' | 'written') => call<unknown>(`/api/admin/reg-notices/${id}/${act}`, json('POST')),
  updateAccount: (body: { old_password: string; new_username?: string; new_password?: string }) =>
    call<{ ok: boolean; username: string }>('/api/admin/account', json('POST', body)),
  health: () => call<{ status?: string; version?: string; mode?: string }>('/api/health'),
  checkUpdate: () => call<UpdateCheckResult>('/api/update/check'),
}
