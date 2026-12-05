import { touchWindow, windowExpired, windowBusy } from './keepAlive'
// 规范检索窗口会话内缓存（仅内存，不持久化）：
// - 按 session_id 缓存最近 20 个窗口的 /turns 返回内容与恢复后的消息列表（LRU 淘汰）；
// - 记录每个窗口的滚动位置（LRU 上限 50）；
// - 缓存图纸窗口 session_id → drawing_task_id 对应关系，切回时免去前置阻塞请求。
// 退出登录、切换账号、401 时清空全部缓存并递增代数，防止在途请求回写旧账号数据。
import { restoreMsgs, type Msg } from './chatMsgs'
import type { Fb } from './components/Feedback'
import type { ChatResult, ProjectInfo, Resolution, RestoredTurn } from './types'

export interface SessionTurnsData {
  session_id: string
  project_info: ProjectInfo
  turns: RestoredTurn[]
  resolution: Resolution | null
}

export interface CachedChatSession {
  data: SessionTurnsData
  signature: string
  msgs: Msg[]
}

const MAX_CHAT_SESSIONS = 20
const MAX_SCROLL_ENTRIES = 50

const sessions = new Map<string, CachedChatSession>()
const scrolls = new Map<string, number>()
const sessionDrawingTasks = new Map<string, string>()
const epochs = new Map<string, number>()

let generation = 0
let account: string | undefined

/** 计算用于判重的稳定签名：忽略服务端与本地写回之间可能不同的 created_at，确保发送后立即写回缓存与后台校验一致时不触发多余重渲染。 */
export function turnsSignature(data: SessionTurnsData): string {
  const normTurns = data.turns.map(t => ({
    author: t.author ?? null,
    turn_id: t.turn_id,
    turn_index: t.turn_index,
    user_message: t.user_message,
    answer: t.answer,
    answer_mode: t.answer_mode,
    result: t.result,
    legacy: t.legacy,
    feedback: t.feedback ?? null,
  }))
  return JSON.stringify({
    session_id: data.session_id,
    project_info: data.project_info || {},
    resolution: data.resolution ?? null,
    turns: normTurns,
  })
}

export function getChatCacheGeneration(): number {
  return generation
}

export function clearChatCache() {
  generation++
  sessions.clear()
  scrolls.clear()
  sessionDrawingTasks.clear()
  epochs.clear()
}

export function chatAccount(uid: string) {
  if (account !== uid) {
    clearChatCache()
    account = uid
  }
}

export function getSessionEpoch(sid: string): number {
  return epochs.get(sid) ?? 0
}

export function bumpSessionEpoch(sid: string): number {
  const next = (epochs.get(sid) ?? 0) + 1
  epochs.set(sid, next)
  return next
}

export function getCachedChatSession(sid: string): CachedChatSession | undefined {
  if (windowExpired('chat:' + sid)) removeChatSession(sid)
  touchWindow('chat:' + sid)
  const entry = sessions.get(sid)
  if (!entry) return undefined
  sessions.delete(sid)
  sessions.set(sid, entry)
  return entry
}

export function putCachedChatSession(sid: string, data: SessionTurnsData, customMsgs?: Msg[]): { changed: boolean; entry: CachedChatSession } {
  const normalized: SessionTurnsData = {
    session_id: data.session_id || sid,
    project_info: data.project_info || {},
    turns: data.turns || [],
    resolution: data.resolution ?? null,
  }
  const signature = turnsSignature(normalized)
  const prev = sessions.get(sid)
  if (prev && prev.signature === signature && !customMsgs) {
    sessions.delete(sid)
    sessions.set(sid, prev)
    return { changed: false, entry: prev }
  }
  const entry: CachedChatSession = {
    data: normalized,
    signature,
    msgs: customMsgs ?? restoreMsgs(normalized.turns),
  }
  sessions.delete(sid)
  sessions.set(sid, entry)
  while (sessions.size > MAX_CHAT_SESSIONS) {
    const key = [...sessions.keys()].find(k => !windowBusy('chat:' + k))
    if (!key) break
    sessions.delete(key)
  }
  return { changed: !prev || prev.signature !== signature, entry }
}

/** 仅使该窗口的对话内容缓存失效（保留滚动位置），并递增该窗口 epoch 阻止旧在途请求回写。 */
export function invalidateChatSession(sid: string) {
  bumpSessionEpoch(sid)
  sessions.delete(sid)
}

/** 窗口被删除或从侧栏消失：移除对话缓存、滚动位置与图纸任务映射。 */
export function removeChatSession(sid: string) {
  bumpSessionEpoch(sid)
  sessions.delete(sid)
  scrolls.delete(sid)
  sessionDrawingTasks.delete(sid)
}

function turnsFromMsgs(msgs: Msg[]): RestoredTurn[] {
  const out: RestoredTurn[] = []
  let pendingUser = ''
  for (const m of msgs) {
    if (m.role === 'user') {
      pendingUser = m.text
    } else if (m.role === 'assistant') {
      out.push({
        ...(m.author ? { author: m.author } : {}),
        turn_id: m.res.turn_id,
        turn_index: m.res.turn_index,
        created_at: 0,
        user_message: pendingUser || m.res.original_question || '',
        answer: m.res.answer,
        answer_mode: m.res.answer_mode,
        result: m.res,
        legacy: false,
        feedback: m.fb ? { rating: m.fb.rating, reason: m.fb.reason } : null,
      })
      pendingUser = ''
    } else if (m.role === 'legacy') {
      out.push({
        turn_id: -out.length - 1,
        turn_index: out.length,
        created_at: 0,
        user_message: pendingUser,
        answer: m.text,
        answer_mode: 'FULL',
        result: null,
        legacy: true,
        feedback: null,
      })
      pendingUser = ''
    }
  }
  return out
}

/** 发送或重新生成完成后，直接用最新对话写回缓存，切走再切回无需重新等待。 */
export function updateChatSessionAfterSend(
  sid: string,
  userText: string,
  res: ChatResult,
  nextMsgs: Msg[],
  resolution: Resolution | null,
) {
  bumpSessionEpoch(sid)
  const prev = sessions.get(sid)
  const newTurn: RestoredTurn = {
    turn_id: res.turn_id,
    turn_index: res.turn_index,
    created_at: Date.now() / 1000,
    user_message: userText,
    answer: res.answer,
    answer_mode: res.answer_mode,
    result: res,
    legacy: false,
    feedback: null,
  }
  const persistedCount = nextMsgs.filter(m => m.role === 'assistant' || m.role === 'legacy').length
  let turns: RestoredTurn[]
  if (prev && prev.data.turns.filter(t => t.turn_id !== res.turn_id).length + 1 === persistedCount) {
    turns = [...prev.data.turns.filter(t => t.turn_id !== res.turn_id), newTurn]
  } else if (persistedCount <= 1) {
    turns = [newTurn]
  } else {
    turns = turnsFromMsgs(nextMsgs)
  }
  const data: SessionTurnsData = {
    session_id: sid,
    project_info: res.project_info || {},
    turns,
    resolution,
  }
  // 缓存中只保留稳定的已落库消息（过滤临时提示，去除 live 标记以免切回后重复显示本轮可撤销按钮）
  const cachedMsgs: Msg[] = nextMsgs
    .filter(m => m.role !== 'pending' && m.role !== 'note')
    .map(m => (m.role === 'assistant' ? { ...m, live: false } : m))
  putCachedChatSession(sid, data, cachedMsgs)
}

export function updateChatSessionFeedback(sid: string, turnId: number, fb: Fb) {
  bumpSessionEpoch(sid)
  const prev = sessions.get(sid)
  if (!prev) return
  const turns = prev.data.turns.map(t => (t.turn_id === turnId ? { ...t, feedback: { rating: fb.rating, reason: fb.reason } } : t))
  const msgs = prev.msgs.map(m => (m.role === 'assistant' && m.res.turn_id === turnId ? { ...m, fb } : m))
  putCachedChatSession(sid, { ...prev.data, turns }, msgs)
}

export function updateChatSessionResolution(sid: string, resolution: Resolution | null) {
  bumpSessionEpoch(sid)
  const prev = sessions.get(sid)
  if (!prev) return
  putCachedChatSession(sid, { ...prev.data, resolution }, prev.msgs)
}

export function updateChatSessionProjectInfo(sid: string, projectInfo: ProjectInfo) {
  bumpSessionEpoch(sid)
  const prev = sessions.get(sid)
  if (!prev) return
  putCachedChatSession(sid, { ...prev.data, project_info: projectInfo || {} }, prev.msgs)
}

export function getSessionScroll(sid: string): number | undefined {
  const v = scrolls.get(sid)
  if (v === undefined) return undefined
  scrolls.delete(sid)
  scrolls.set(sid, v)
  return v
}

export function setSessionScroll(sid: string, top: number) {
  if (!sid || !Number.isFinite(top)) return
  scrolls.delete(sid)
  scrolls.set(sid, Math.max(0, top))
  while (scrolls.size > MAX_SCROLL_ENTRIES) {
    scrolls.delete(scrolls.keys().next().value!)
  }
}

export function getSessionDrawingTask(sid: string): string | undefined {
  return sessionDrawingTasks.get(sid)
}

export function setSessionDrawingTask(sid: string, taskId: string | null | undefined) {
  if (!sid) return
  if (taskId) sessionDrawingTasks.set(sid, taskId)
  else sessionDrawingTasks.delete(sid)
}

setInterval(() => { for (const sid of new Set([...sessions.keys(), ...scrolls.keys()])) if (windowExpired('chat:' + sid)) removeChatSession(sid) }, 1000)
