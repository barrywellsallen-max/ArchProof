// 对话消息的类型与小工具：规范检索的主对话（Workspace）和图纸页的图上评论串（components/drawing/result/useComments）共用。
import type { Fb } from './components/Feedback'
import { pageLabel } from './format'
import type { Author, ChatResult, ProjectUpdate, RestoredTurn, StageKey, StageStatus } from './types'

/** author / at：阶段 5 共享图纸窗口里的发言人与时间（后端只在有其他成员的项目里的图纸窗口返回；没有时不显示） */
export interface UserMsg { id: string; role: 'user'; text: string; author?: Author; at?: number }
/** live = 本次打开页面后新产生的回答（只有这样的回答才能撤销项目信息变更） */
export interface AsstMsg { id: string; role: 'assistant'; res: ChatResult; fb?: Fb; undone?: boolean; live?: boolean; author?: Author }
/** 早期记录（没有完整结果）：只显示文字 */
export interface LegacyMsg { id: string; role: 'legacy'; text: string }
export interface PendMsg { id: string; role: 'pending'; stages: Record<StageKey, StageStatus>; queued: boolean; startedAt: number }
export interface NoteMsg { id: string; role: 'note'; text: string; kind: 'error' | 'limit' | 'info'; retry?: string; regenerate?: { requestId: string; text: string } }
export type Msg = UserMsg | AsstMsg | LegacyMsg | PendMsg | NoteMsg

export const idleStages = (): Record<StageKey, StageStatus> => ({ understand: 'todo', retrieve: 'todo', verify: 'todo', compose: 'todo' })
let counter = 0
export const mid = () => `m${Date.now().toString(36)}${(counter++).toString(36)}`

export function newSid(): string {
  const b = new Uint8Array(16)
  crypto.getRandomValues(b)   // randomUUID 在 HTTP + IP 访问（非安全上下文）下不可用，getRandomValues 可用
  return Array.from(b, x => x.toString(16).padStart(2, '0')).join('')
}

export const newRequestId = newSid

/** 项目信息变化提示（与后端 project.describe_changes 同一口径），由接口返回的 project_updates 渲染。
 *  接口在个别回答里把 project_updates 给成空对象 {}（如图纸核对开场回答）：不是数组一律当作没有变化，避免整页渲染出错。 */
export function changeLines(ups: ProjectUpdate[] | unknown): { icon: 'new' | 'upd'; text: string }[] {
  if (!Array.isArray(ups)) return []
  const list = ups as ProjectUpdate[]
  const upd = list.filter(c => c.原值 != null && c.新值 != null)
  const added = list.filter(c => c.原值 == null && c.新值 != null)
  const rm = list.filter(c => c.新值 == null)
  const out: { icon: 'new' | 'upd'; text: string }[] = []
  if (upd.length) out.push({ icon: 'upd', text: '已更新项目信息：' + upd.map(c => `${c.字段} ${c.原值} → ${c.新值}`).join('；') })
  if (added.length) out.push({ icon: 'new', text: '已记录项目信息：' + added.map(c => `${c.字段} ${c.新值}`).join('；') })
  if (rm.length) out.push({ icon: 'new', text: '已清除项目信息：' + rm.map(c => c.字段).join('、') })
  return out
}

/** "复制"回答的文本：带规范依据清单（规范名、编号、条文号、页码），不带规范依据的原文。 */
export function copyTextOf(res: ChatResult): string {
  const s = res.structured
  let text = res.answer
  if (s?.kind === 'qa' && res.citations.length > 0) {
    const head = text.split('【规范依据】')[0].replace(/\s+$/, '')
    const list = res.citations.map(c => {
      const page = pageLabel(c.page)
      return `[${c.citation_id}]《${c.standard_name}》${c.standard_code} 第 ${c.clause_id} 条${page ? `（${page}）` : ''}`
    })
    text = `${head}\n\n【规范依据】\n${list.join('\n')}`
  }
  return text.split('\n').filter(l => !/^\s*附表截图/.test(l)).join('\n')
}

export function restoreMsgs(turns: RestoredTurn[]): Msg[] {
  const out: Msg[] = []
  for (const t of turns) {
    if (!t.result?.drawing?.opening) out.push({ id: mid(), role: 'user', text: t.user_message, ...(t.author ? { author: t.author, at: t.created_at } : {}) })      // 图纸核对的开场回答不是用户提问，没有用户气泡
    if (t.result) out.push({ id: mid(), role: 'assistant', res: t.result, fb: t.feedback ?? undefined, ...(t.author ? { author: t.author } : {}) })
    else out.push({ id: mid(), role: 'legacy', text: t.answer })
  }
  return out
}
