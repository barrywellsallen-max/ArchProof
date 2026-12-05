import { useContext } from 'react'
import { RetainedActive } from '../Retained'
import { useWindowWork, holdWindow } from '../../../keepAlive'
// 图上评论串的状态与收发（阶段 3 任务 ④，取代图纸助手对话框）：
// - 打开结果页时读图纸窗口（GET /api/drawing/window/{task_id}）与全部评论串（GET /api/session/{sid}/comments）恢复；
// - 发送 / 回复走 POST /api/chat/stream（带 drawing_task_id 与 anchor），沿用图纸助手的做法：进度、停止生成、重新生成、额度用完与失败提示；
// - 一个图纸窗口只有一个会话：第一次评论时窗口还不存在就由 /api/chat 带 drawing_task_id 新建（左栏随之刷新）。
// 回答一律是接口的结构化结果，前端不拼写。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, cancelChat, deleteCommentThread, getComments, getDrawingWindow, streamChat, undoCommentChange } from '../../../api'
import { notifyMyRulesChanged } from '../../../myRules'
import { idleStages, mid, newRequestId, newSid, restoreMsgs, type AsstMsg, type Msg, type PendMsg } from '../../../chatMsgs'
import type { ChatResult, CommentAnchor, CommentAnchorIn, Me, Quota } from '../../../types'
import type { Fb } from '../../Feedback'

export interface Thread {
  /** 前端本地键（未收到回答前还没有 thread_id） */
  key: string
  /** thread_id = 这条评论第一轮的 turn_id；第一轮还没成功时为 null */
  id: number | null
  anchor: CommentAnchor
  msgs: Msg[]
}

export interface CommentsEnv {
  taskId: string
  /** 已知的图纸窗口 session_id，切回时免去重复请求 /api/drawing/window/{task_id} */
  sessionId?: string | null
  enabled: boolean
  me: Me
  onQuota: (q: Quota) => void
  onUnauthorized: () => void
  onSessionsChanged: () => void
  /** 助手重新检查成功（drawing_recheck）后：左侧结果刷新到新版本 */
  onRechecked: () => void
  /** 阶段 5：这份图纸的窗口在有其他成员的项目里（评论显示作者）；不确定时不传，读到带 author 的轮次后自动认定 */
  shared?: boolean
  /** V0.9：外部（如重新审查生效或保存口径）变更计数，触发静默刷新评论列表以同步“已记为口径” */
  reloadKey?: number
  /** V0.9：评论新生成 rule_proposal 时通知外层刷新待生效提议列表 */
  onProposalDone?: () => void
  /** V0.10：共享项目里当前登录人是否是所有者（只有作者本人或所有者可删除评论） */
  projectOwner?: boolean
  /** V0.10：删除评论后刷新待生效提议列表 */
  onDeleted?: () => void
}

const hasAuthor = (list: Thread[]) => list.some(t => t.msgs.some(m => (m.role === 'user' || m.role === 'assistant') && !!m.author))

export function useComments(env: CommentsEnv) {
  const { taskId, sessionId, enabled, onQuota, onUnauthorized, onSessionsChanged, onRechecked, reloadKey, onProposalDone } = env
  const [threads, setThreads] = useState<Thread[]>([])
  const [loading, setLoading] = useState(enabled)
  const [loadErr, setLoadErr] = useState('')
  const sidRef = useRef<string | null>(sessionId ?? null)
  const loadedTaskRef = useRef<string | null>(null)
  const ctrl = useRef<AbortController | null>(null)
  // 切换可见性不卸载；仅账号退出 / 显式删除等真正卸载时清理传输。
  useEffect(() => () => ctrl.current?.abort(), [])
  const activeReq = useRef<{ requestId: string; key: string; pid: string; text: string } | null>(null)
  const threadsRef = useRef<Thread[]>([])
  threadsRef.current = threads
  // 阶段 5：共享项目里的图纸窗口，评论按作者显示。后端只在这种窗口里给每轮加 author；刚发出的评论没有 author，按"当前登录人"补
  const [shared, setShared] = useState(!!env.shared)
  const sharedChecked = useRef(false)
  useEffect(() => { setShared(!!env.shared); sharedChecked.current = false }, [env.shared])
  const busy = threads.some(t => t.msgs.some(m => m.role === 'pending'))

  const fromServer = useCallback(async (sid: string): Promise<Thread[]> => {
    const d = await getComments(sid)
    const keyById = new Map(threadsRef.current.filter(t => t.id != null).map(t => [t.id!, t.key]))
    return d.threads.map(t => ({ key: keyById.get(t.thread_id) ?? `t${t.thread_id}`, id: t.thread_id, anchor: t.anchor, msgs: restoreMsgs(t.turns) }))
  }, [])

  // 恢复：这份图纸的窗口与它的全部评论串（同一 taskId 经 Activity 恢复时保留已加载评论并在后台静默刷新，已知 sessionId 时不再重复查 /drawing/window）
  useEffect(() => {
    if (loadedTaskRef.current !== taskId) {
      loadedTaskRef.current = taskId
      sidRef.current = sessionId ?? null
      setThreads([])
      setLoadErr('')
    } else if (sessionId && !sidRef.current) {
      sidRef.current = sessionId
    }
    if (!enabled) { setLoading(false); return }
    let alive = true
    if (threadsRef.current.length === 0) setLoading(true)
    ;(async () => {
      try {
        let sid = sidRef.current ?? sessionId ?? null
        if (!sid) {
          const w = await getDrawingWindow(taskId)
          if (!alive) return
          sid = w.session_id
        }
        if (sid) {
          sidRef.current = sid
          const list = await fromServer(sid)
          if (alive) { setThreads(current => current.some(t => t.msgs.some(m => m.role === 'pending')) ? current : list); if (hasAuthor(list)) setShared(true) }
        }
      } catch (e) {
        if (!alive) return
        if (e instanceof ApiError && e.status === 401) onUnauthorized()
        else setLoadErr(e instanceof ApiError ? e.message : '没有读取到图上的评论')
      } finally { if (alive) setLoading(false) }
    })()
    return () => { alive = false }
  }, [taskId, sessionId, enabled, onUnauthorized, fromServer])

  useEffect(() => {
    if (!enabled || !reloadKey || !sidRef.current) return
    let alive = true
    void fromServer(sidRef.current).then(list => { if (alive) setThreads(list) }).catch(() => undefined)
    return () => { alive = false }
  }, [enabled, reloadKey, fromServer])

  const patchThread = useCallback((key: string, f: (t: Thread) => Thread) => setThreads(ts => ts.map(t => (t.key === key ? f(t) : t))), [])

  /** 在评论串里发一条消息：key 对应的串已在 threads 里（新评论由 begin 先建出）。regenerateOf 是被停止那一轮的 request_id */
  const send = useCallback(async (key: string, raw: string, opts?: { regenerateOf?: string }) => {
    const text = raw.trim().slice(0, 500)
    const th = threadsRef.current.find(t => t.key === key)
    if (!text || !th || threadsRef.current.some(t => t.msgs.some(m => m.role === 'pending'))) return
    const sid = sidRef.current ?? newSid()
    sidRef.current = sid
    const pid = mid()
    const requestId = newRequestId()
    const c = new AbortController()
    const release = holdWindow('drawing:' + taskId)
    ctrl.current = c
    activeReq.current = { requestId, key, pid, text }
    const anchor: CommentAnchorIn = { view_id: th.anchor.view_id, x: th.anchor.x, y: th.anchor.y, kind: th.anchor.kind, ...(th.anchor.stroke ? { stroke: th.anchor.stroke } : {}), ...(th.id != null ? { thread_id: th.id } : {}) }
    patchThread(key, t => {
      const base = t.msgs.filter(m => !(m.role === 'note' && m.kind === 'info'))
      const last = base[base.length - 1]
      const cleaned = opts?.regenerateOf && last?.role === 'user' && last.text === text ? base.slice(0, -1) : base
      return { ...t, msgs: [...cleaned, { id: mid(), role: 'user', text }, { id: pid, role: 'pending', stages: idleStages(), queued: false, startedAt: Date.now() }] }
    })
    const patchPend = (f: (p: PendMsg) => PendMsg) => patchThread(key, t => ({ ...t, msgs: t.msgs.map(m => (m.id === pid && m.role === 'pending' ? f(m) : m)) }))
    try {
      const res: ChatResult = await streamChat(sid, text, {
        onAccepted: q => onQuota(q),
        onQueued: () => patchPend(p => ({ ...p, queued: true })),
        onStarted: () => patchPend(p => ({ ...p, queued: false })),
        onStage: ev => patchPend(p => ({ ...p, stages: { ...p.stages, [ev.stage]: ev.status === 'start' ? 'now' : ev.status === 'done' ? 'done' : 'skipped' } })),
      }, c.signal, taskId, undefined, undefined, { requestId, regenerateOf: opts?.regenerateOf, anchor })
      patchThread(key, t => ({ ...t, id: t.id ?? res.turn_id, anchor: res.anchor ?? t.anchor, msgs: t.msgs.map(m => (m.id === pid ? ({ id: pid, role: 'assistant', res, live: true } as AsstMsg) : m)) }))
      if (!sharedChecked.current && !sharedRef.current && sidRef.current) {       // 窗口刚被评论建出来、不知道在不在共享项目里：读一次，带 author 就是共享项目
        sharedChecked.current = true
        void fromServer(sidRef.current).then(list => { if (hasAuthor(list)) setShared(true) }).catch(() => undefined)
      }
      const d = res.drawing
      if (
        (d && d.tool === 'drawing_recheck' && !d.awaiting_confirmation && d.status === 'ok')
        || (d && d.tool === 'drawing_apply_change' && d.status === 'ok')
        || res.applied_change?.status === 'applied'
      ) {
        onRechecked()
      }
      if (res.rule_proposal) onProposalDone?.()
      if (res.my_rule?.result === 'saved') notifyMyRulesChanged()
    } catch (e) {
      const note = (t: string, kind: 'error' | 'limit' | 'info', retry?: string, regenerate?: { requestId: string; text: string }) =>
        patchThread(key, th2 => ({ ...th2, msgs: th2.msgs.map(m => (m.id === pid ? { id: pid, role: 'note', text: t, kind, retry, regenerate } : m)) }))
      if (e instanceof DOMException && e.name === 'AbortError') {
        const req = activeReq.current
        note('已停止生成。', 'info', undefined, req && req.pid === pid ? { requestId: req.requestId, text } : undefined)
      } else if (e instanceof ApiError) {
        if (e.status === 401) { patchThread(key, t => ({ ...t, msgs: t.msgs.filter(m => m.id !== pid) })); onUnauthorized() }
        else if (e.code === 'daily_limit') { const q = e.extra as unknown as Quota; if (q && typeof q.remaining === 'number') onQuota(q); note(e.message, 'limit') }
        else note(e.message, 'error', text)
      } else note('网络异常，没有收到结果，请重试。', 'error', text)
    } finally {
      if (activeReq.current?.pid === pid) activeReq.current = null
      release()
      ctrl.current = null
      onSessionsChanged()
    }
  }, [taskId, onQuota, onUnauthorized, onSessionsChanged, onRechecked, patchThread])

  /** 新开一条评论：先在本地建出这条串（带位置），再发出第一条消息；返回本地键 */
  const begin = useCallback((anchor: CommentAnchor, text: string): string => {
    const key = mid()
    threadsRef.current = [...threadsRef.current, { key, id: null, anchor, msgs: [] }]
    setThreads(threadsRef.current)
    void send(key, text)
    return key
  }, [send])

  /** 停止生成：中止流式请求并通知后端；后端说回答已生成（already_done）时重读评论串，显示已生成的回答 */
  const stop = useCallback(() => {
    const req = activeReq.current
    ctrl.current?.abort()
    if (!req) return
    void cancelChat(req.requestId).catch(async e => {
      if (e instanceof ApiError && e.status === 409 && e.code === 'already_done' && sidRef.current) {
        try {
          const list = await fromServer(sidRef.current)
          setThreads(list)
          onSessionsChanged()
        } catch (err) { if (err instanceof ApiError && err.status === 401) onUnauthorized() }
      }
    })
  }, [fromServer, onSessionsChanged, onUnauthorized])

  const sharedRef = useRef(shared)
  sharedRef.current = shared
  const setFb = useCallback((key: string, msgId: string, fb: Fb) =>
    patchThread(key, t => ({ ...t, msgs: t.msgs.map(m => (m.id === msgId && m.role === 'assistant' ? { ...m, fb } : m)) })), [patchThread])

  const remove = useCallback(async (key: string) => {
    const th = threadsRef.current.find(t => t.key === key)
    if (!th || th.id == null || !sidRef.current) return
    try {
      await deleteCommentThread(sidRef.current, th.id)
      setThreads(ts => ts.filter(x => x.key !== key))
      onSessionsChanged()
      env.onDeleted?.()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      throw e
    }
  }, [onSessionsChanged, onUnauthorized, env])

  const undoChange = useCallback(async (key: string, changeId: string) => {
    try {
      await undoCommentChange(taskId, changeId)
      if (sidRef.current) {
        const list = await fromServer(sidRef.current)
        setThreads(list)
      } else {
        patchThread(key, t => ({
          ...t,
          msgs: t.msgs.map(m => (m.role === 'assistant' && m.res.applied_change?.change_id === changeId
            ? { ...m, res: { ...m.res, applied_change: { ...m.res.applied_change, status: 'undone', undo_allowed: false } } }
            : m)),
        }))
      }
      onSessionsChanged()
      onRechecked()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      throw e
    }
  }, [taskId, fromServer, onSessionsChanged, onRechecked, onUnauthorized, patchThread])

  // 若有后台仍在处理的按评论修改（超出单轮预算时先返回 processing），轮询刷新直至完成
  const hasProcessing = threads.some(t => t.msgs.some(m => m.role === 'assistant' && m.res.applied_change?.status === 'processing'))
  useWindowWork('drawing:' + taskId, hasProcessing || busy)
  useEffect(() => {
    if (!enabled || !hasProcessing || !sidRef.current) return
    let alive = true
    const timer = window.setInterval(() => {
      const sid = sidRef.current
      if (!sid) return
      void fromServer(sid).then(list => {
        if (!alive) return
        setThreads(list)
        if (!list.some(t => t.msgs.some(m => m.role === 'assistant' && m.res.applied_change?.status === 'processing'))) {
          onRechecked()
          onSessionsChanged()
        }
      }).catch(() => undefined)
    }, 1500)
    return () => { alive = false; window.clearInterval(timer) }
  }, [enabled, hasProcessing, fromServer, onRechecked, onSessionsChanged])

  const visible = useContext(RetainedActive)
  useEffect(() => {
    if (!visible || !enabled || !shared || busy || hasProcessing || !sidRef.current) return
    let alive = true
    const refresh = () => {
      if (sidRef.current) void fromServer(sidRef.current).then(list => { if (alive) setThreads(list) }).catch(() => undefined)
    }
    refresh()
    const timer = setInterval(refresh, 5000)
    return () => { alive = false; clearInterval(timer) }
  }, [visible, enabled, shared, busy, hasProcessing, fromServer])
  const noQuota = env.me.remaining !== null && env.me.remaining <= 0
  return { threads, loading, loadErr, busy, noQuota, send, begin, stop, remove, undoChange, setFb, shared }
}
