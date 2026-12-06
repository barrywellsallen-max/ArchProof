import { activateWindow, holdWindow, windowBusy, windowExpired } from '../keepAlive'
import { WindowLoading } from '../components/WindowLoading'
import { RetainedDrawing } from '../components/drawing/Retained'
import { clearDrawingCache, drawingAccount } from '../components/drawing/cache'
import { clearPanelCache, getPanelCache, panelAccount, panelKeys } from '../panelCache'
import {
  bumpSessionEpoch, chatAccount, clearChatCache, getCachedChatSession, getChatCacheGeneration,
  getSessionDrawingTask, getSessionEpoch, getSessionScroll, invalidateChatSession, putCachedChatSession,
  removeChatSession, setSessionDrawingTask, setSessionScroll, updateChatSessionAfterSend,
  updateChatSessionFeedback, updateChatSessionProjectInfo, updateChatSessionResolution,
  type CachedChatSession,
} from '../chatCache'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ApiError, cancelChat, deleteSession, getDrawingWindow, getProject, getSessionDrawing, getSessionProject, getSidebar, getTurns, libInfo as fetchLibInfo, listSessions, mismatchDiffs, moveSession, patchProject, patchSessionProject, renameSession, setResolution, staleOf, streamChat } from '../api'
import { StaleDialog, ViewerContext } from '../collab'
import { AnswerView } from '../components/AnswerView'
import { FeedbackBar } from '../components/Feedback'
import { FloatCard, FloatSection } from '../components/FloatCard'
import { IconCheck, IconFolder, IconRefresh, IconSend, IconUpload, IconWarn } from '../components/Icons'
import { MemoryDialog } from '../components/MemoryDialog'
import { CitationCard } from '../components/parts'
import { isMixed } from '../components/tier'
import { Progress } from '../components/Progress'
import { ProjectGrid, projectSummary, type Changed } from '../components/ProjectPanel'
import { DeleteProjectDialog, DeleteWindowDialog, MismatchDialog, ProjectFormDialog, ResetDemoDialog } from '../components/ProjectDialogs'
import { ResolutionLine } from '../components/ResolutionLine'
import { Shell } from '../components/Shell'
import { Sidebar, SidebarRail, type NavKey } from '../components/Sidebar'
import { StandardsDialog } from '../components/StandardsDialog'
import { changeLines, copyTextOf, idleStages, mid, newRequestId, newSid, type AsstMsg, type Msg, type PendMsg } from '../chatMsgs'
import { ACCOUNT_HASH, CHAT_HASH, DRAWING_HASH, LIBRARY_HASH, RULES_HASH, SETTINGS_HASH, drawingHash, eventsHash, go, libraryHash, projectHash, rulesHash, type Route } from '../route'
import { LibTextsContext } from '../library/context'
import { fieldValue } from '../format'
import type { DrawingFocusTarget, InfoDiff, LibInfo, MemoryScope, Me, ProjectConflict, ProjectDetail, ProjectInfo, Quota, Resolution, Scope, SidebarData, SidebarProject, SidebarWindow } from '../types'
import { AccountPage, LocalSettingsPage } from './Account'
import { DrawingPane } from './Drawing'
import { LibraryPane } from './Library'
import { MyRulesPane } from './MyRules'
import { NewWindow } from './NewWindow'
import { ProjectEvents } from './ProjectEvents'
import { ProjectHome } from './ProjectHome'
import { KeyNotice, LibraryNotice, useLocalMode } from '../localMode'

const SCOPES: Scope[] = ['all', 'official', 'personal']
const SCOPE_KEY = 'jz.scope'
/** 检索范围在本次浏览（标签页会话）内记住；读写失败（隐私模式等）时只在内存里记 */
function readScope(): Scope {
  try { const v = sessionStorage.getItem(SCOPE_KEY); if (v === 'all' || v === 'official' || v === 'personal') return v } catch { /* 忽略 */ }
  return 'all'
}

const SB_KEY = 'jz.sbOpen'
/** 左栏的收起状态记在本机（沿用原来历史栏的做法）；没记过时窗口较窄默认收起 */
function readSbOpen(): boolean {
  try { const v = localStorage.getItem(SB_KEY); if (v === '1' || v === '0') return v === '1' } catch { /* 忽略 */ }
  return window.innerWidth >= 1200
}

function useIsMobile() {
  const q = '(max-width: 760px)'
  const [m, setM] = useState(() => window.matchMedia(q).matches)
  useEffect(() => {
    const mq = window.matchMedia(q)
    const on = () => setM(mq.matches)
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  return m
}

/** 对话框状态：同一时间只开一个 */
type Dlg =
  | null
  | { kind: 'project'; edit?: { id: string }; moveWin?: SidebarWindow }
  | { kind: 'delProject'; p: { id: string; name: string } }
  | { kind: 'resetDemo'; p: { id: string; name: string } }
  | { kind: 'delWindow'; w: SidebarWindow; error: string; busy: boolean }
  | { kind: 'mismatch'; w: SidebarWindow; p: { id: string; name: string }; diffs: InfoDiff[]; error: string; busy: boolean }

/**
 * 工作区（阶段 2）：左栏 + 中间区域，没有表头与模块切换；问答窗口右上角是悬浮卡片"参考"（引用原文 / 项目信息）。
 * 中间区域按 route 切换：新窗口 / 项目首页 / 问答、图纸自查、我的规范库；个人中心与本地版设置是不带左栏的整页。
 * 对话状态都留在这里，切到图纸自查再回来不会丢。
 */
export function Workspace({ me, standardsCount, route, onUnauthorized, onLogout, onQuota }: {
  me: Me; standardsCount: number; route: Route; onUnauthorized: () => void; onLogout: () => void; onQuota: (q: Quota) => void
}) {
  const { keysMissing, local, health } = useLocalMode()
  const inSettings = route.kind === 'settings'
  const inAccount = route.kind === 'account'
  const inDrawing = route.kind === 'drawing'
  const inLibrary = route.kind === 'library'
  const inRules = route.kind === 'rules'
  const inProject = route.kind === 'project'
  const inEvents = route.kind === 'events'
  const awayFromChat = route.kind !== 'chat'
  const [sid, setSid] = useState(() => newSid())
  const [msgs, setMsgs] = useState<Msg[]>([])
  const [loading, setLoading] = useState(false)
  const [showLoading, setShowLoading] = useState(false)
  const [sidebar, setSidebar] = useState<SidebarData | null>(null)
  const [sbOpen, setSbOpenState] = useState(readSbOpen)
  const setSbOpen = (f: (o: boolean) => boolean) => setSbOpenState(o => { const n = f(o); try { localStorage.setItem(SB_KEY, n ? '1' : '0') } catch { /* 忽略 */ } return n })
  const [drawer, setDrawer] = useState(false)
  const [project, setProject] = useState<ProjectInfo>({})
  const [changed, setChanged] = useState<Changed>({})
  const [input, setInput] = useState('')
  const [sideOpen, setSideOpen] = useState(true)            // 悬浮卡片"参考"是否展开
  const [fold, setFold] = useState({ cite: true, info: true })
  const [activeMsg, setActiveMsg] = useState<string | null>(null)
  const [activeCite, setActiveCite] = useState<string | null>(null)
  const [sheet, setSheet] = useState(false)
  const [projDrop, setProjDrop] = useState(false)
  const [stdOpen, setStdOpen] = useState(false)
  const [resolution, setResolutionState] = useState<Resolution | null>(null)
  const [resError, setResError] = useState('')
  // 阶段 2：新窗口里选的项目（第一条消息 / 上传图纸时带给后端）、从新窗口带来的图纸、当前打开的图纸窗口（左栏高亮）、对话框、提示
  const [pickedProject, setPickedProject] = useState<string | null>(null)
  const [drawingSeed, setDrawingSeed] = useState<{ file: File; projectId: string | null; sessionId?: string } | null>(null)
  const [drawingWin, setDrawingWin] = useState<string | null>(null)
  const [focusTarget, setFocusTarget] = useState<DrawingFocusTarget | null>(null)
  const [keptDrawings, setKeptDrawings] = useState<{ id: string; win: string | null; project: string | null }[]>([])
  const taskWindows = useRef(new Map<string, string>())
  const knownWindows = useRef(new Set<string>())
  const knownWinMeta = useRef(new Map<string, { projectId: string | null; shared: boolean }>())
  const drawingHost = useRef<HTMLDivElement>(null)
  useEffect(() => {
    drawingAccount(me.uid)
    chatAccount(me.uid)
    panelAccount(me.uid)
    return () => { clearDrawingCache(); clearChatCache(); clearPanelCache() }
  }, [me.uid])
  const [dlg, setDlg] = useState<Dlg>(null)
  const [notice, setNotice] = useState('')
  // 记忆弹窗、项目首页记忆刷新、项目信息冲突的处理结果、规范检索窗口里选的图纸
  const [memDlg, setMemDlg] = useState<MemoryScope | null>(null)
  const [memRev, setMemRev] = useState(0)
  const [demoResetRev, setDemoResetRev] = useState(0)
  const [conflictDone, setConflictDone] = useState<Record<string, { kind: 'updated' | 'once'; text: string }>>({})
  const [conflictBusy, setConflictBusy] = useState(false)
  const [conflictErr, setConflictErr] = useState('')
  // 阶段 5：项目信息的冲突检查（base_updated_at = 页面上项目的 updated_at；窗口读到项目时记下，自己改过后再读一次）
  const projBase = useRef<{ id: string; at: number } | null>(null)
  const [projStale, setProjStale] = useState<{ by: string; message: string } | null>(null)
  const [infoRevision, setInfoRevision] = useState(0)
  const [projStaleBusy, setProjStaleBusy] = useState(false)
  const [chatFile, setChatFile] = useState<File | null>(null)
  const [chatFileErr, setChatFileErr] = useState('')
  const chatPick = useRef<HTMLInputElement>(null)
  // 个人规范库：界面文字与是否有可用文件取自 GET /api/library/info；范围开关只在有可用文件时显示
  const [libInfo, setLibInfo] = useState<LibInfo | null>(null)
  const [scope, setScopeState] = useState<Scope>(() => readScope())
  const mobile = useIsMobile()
  const requests = useRef(new Map<string, { controller: AbortController; requestId: string; sid: string; text: string; pid: string; msgs: Msg[]; project: ProjectInfo; resolution: Resolution | null }>())
  const expiredChat = useRef<string | null>(null)
  const loadCtrlsRef = useRef(new Set<AbortController>())
  const openSeqRef = useRef(0)
  const loadingTimerRef = useRef<number | null>(null)
  const activeReqRef = useRef<{ requestId: string; sid: string; text: string; pid: string } | null>(null)
  const area = useRef<HTMLTextAreaElement>(null)
  const messagesRef = useRef<HTMLDivElement>(null)
  const scrollIntentRef = useRef<'live' | 'restore' | 'silent' | null>(null)
  const sidRef = useRef(sid)
  sidRef.current = sid
  const msgsRef = useRef(msgs)
  msgsRef.current = msgs
  const resolutionRef = useRef(resolution)
  resolutionRef.current = resolution
  const loadingRef = useRef(loading)
  loadingRef.current = loading
  const awayFromChatRef = useRef(awayFromChat)
  awayFromChatRef.current = awayFromChat
  const sidebarRef = useRef(sidebar)
  sidebarRef.current = sidebar

  const pending = msgs.find((m): m is PendMsg => m.role === 'pending')
  const busy = !!pending
  const noQuota = (me.remaining !== null && me.remaining <= 0)
  const lastAsst = [...msgs].reverse().find((m): m is AsstMsg => m.role === 'assistant')
  const hasAnswers = msgs.some(m => m.role === 'assistant' || m.role === 'legacy')
  const awaitingClarify = !busy && msgs[msgs.length - 1]?.role === 'assistant' && lastAsst?.res.answer_mode === 'CLARIFY'
  const isNewWindow = route.kind === 'chat' && msgs.length === 0 && !loading

  const unauthorized = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return true }
    return false
  }, [onUnauthorized])

  /** 左栏数据：新建 / 删除 / 移入 / 发送第一条消息 / 上传图纸后刷新 */
  const refreshSidebar = useCallback(() => {
    // 图纸助手里的对话（关联了图纸任务的规范检索会话）归在对应的图纸窗口下，不在左栏单独列出（沿用原历史栏的做法）。
    // 只过滤 kind === 'qa' 且关联了图纸的窗口：后端把这类窗口标为 kind='drawing' 之后，它们是图纸窗口，正常显示
    Promise.all([getSidebar(), listSessions().then(d => {
      for (const w of d.sessions) {
        if (w.drawing_task_id) {
          taskWindows.current.set(w.drawing_task_id, w.id)
          setSessionDrawingTask(w.id, w.drawing_task_id)
        }
      }
      return new Set(d.sessions.filter(x => x.drawing_task_id).map(x => x.id))
    }).catch(() => new Set<string>())])
      .then(([d, linked]) => {
        const keep = (w: SidebarWindow) => !(w.kind === 'qa' && linked.has(w.id))
        setSidebar({ projects: d.projects.map(p => ({ ...p, windows: p.windows.filter(keep) })), windows: d.windows.filter(keep) })
      }).catch(unauthorized)
  }, [unauthorized])

  const refreshLibInfo = useCallback(async (): Promise<LibInfo | null> => {
    try { const d = await fetchLibInfo(); setLibInfo(d); return d } catch (e) { unauthorized(e); return null }
  }, [unauthorized])
  useEffect(() => { void refreshLibInfo() }, [refreshLibInfo])
  // 从“我的规范库”回到提问：文件状态可能变了（确认、删除），刷新一次
  const wasInLibrary = useRef(false)
  useEffect(() => {
    if (wasInLibrary.current && !inLibrary) void refreshLibInfo()
    wasInLibrary.current = inLibrary
  }, [inLibrary, refreshLibInfo])
  const showScope = !!libInfo?.has_ready_docs
  const libraryMissing = health?.regulations?.source === '未生成'
  const libraryBlocked = libraryMissing && !(showScope && scope !== 'official')
  const setScope = (s: Scope) => { setScopeState(s); try { sessionStorage.setItem(SCOPE_KEY, s) } catch { /* 忽略 */ } }

  const clearLoadingState = useCallback(() => {
    if (loadingTimerRef.current != null) { window.clearTimeout(loadingTimerRef.current); loadingTimerRef.current = null }
    setLoading(false)
    setShowLoading(false)
  }, [])

  const abortPendingLoads = useCallback(() => {
    for (const c of loadCtrlsRef.current) c.abort()
    loadCtrlsRef.current.clear()
  }, [])

  useEffect(() => () => {
    abortPendingLoads()
    for (const r of requests.current.values()) r.controller.abort()
    if (loadingTimerRef.current != null) { window.clearTimeout(loadingTimerRef.current); loadingTimerRef.current = null }
  }, [abortPendingLoads])

  const saveCurrentScroll = useCallback(() => {
    const box = messagesRef.current
    if (!box || awayFromChatRef.current || loadingRef.current || msgsRef.current.length === 0) return
    setSessionScroll(sidRef.current, box.scrollTop)
  }, [])

  const invalidateProjectChatCaches = useCallback((projectId: string | null | undefined, skipSid?: string) => {
    if (!projectId || !sidebarRef.current) return
    const proj = sidebarRef.current.projects.find(p => p.id === projectId)
    if (!proj) return
    for (const w of proj.windows) {
      if (w.kind !== 'drawing' && w.id !== skipSid) invalidateChatSession(w.id)
    }
  }, [])

  const startFresh = useCallback(() => {
    expiredChat.current = null
    const s = newSid()
    setSid(s); sidRef.current = s
    msgsRef.current = []
    resolutionRef.current = null
    setMsgs([]); setProject({}); setChanged({}); setActiveCite(null); setActiveMsg(null); setSheet(false); setInput(''); setProjDrop(false)
    setResolutionState(null); setResError('')
    setPickedProject(null); setDrawingSeed(null); setDrawingWin(null)
    setChatFile(null); setChatFileErr(''); setConflictErr('')
  }, [])

  // 打开页面：不论地址是 / 还是 #/，都是空白的新窗口，不自动恢复上次的对话；上次的内容在左栏里，由用户自己点进去
  // （带具体 hash 的地址，如 #/drawing/{task_id}，由路由定位，不受这里影响）
  useEffect(() => { refreshSidebar() }, [refreshSidebar])

  // 进入图纸自查视图时刷新左栏（图纸窗口的标题、版本会变）
  useEffect(() => { if (inDrawing) refreshSidebar() }, [inDrawing, route.kind === 'drawing' ? route.taskId : null, refreshSidebar])

  // 提示（移入 / 删除失败等）几秒后自动消失
  useEffect(() => {
    if (!notice) return
    const t = setTimeout(() => setNotice(''), 8000)
    return () => clearTimeout(t)
  }, [notice])

  // 滚动位置管理：新消息按原逻辑平滑滚动；切回历史窗口或从其他页面返回时恢复该窗口记录的滚动位置（无记录则滚到底）；后台静默更新不跳动。
  const threadRef = useRef<HTMLDivElement>(null)
  const prevAwayRef = useRef(awayFromChat)
  if (prevAwayRef.current && !awayFromChat && !scrollIntentRef.current) {
    scrollIntentRef.current = 'restore'
  }
  prevAwayRef.current = awayFromChat

  useLayoutEffect(() => {
    if (awayFromChat || loading || msgs.length === 0) return
    const intent = scrollIntentRef.current
    if (!intent) return
    scrollIntentRef.current = null
    const box = messagesRef.current
    if (!box) return
    if (intent === 'silent') return
    if (intent === 'restore') {
      const saved = getSessionScroll(sid)
      box.scrollTop = saved !== undefined ? saved : box.scrollHeight
      return
    }
    const last = msgs[msgs.length - 1]
    if (!last || !threadRef.current) return
    if (last.role === 'assistant' || last.role === 'note') {
      const el = threadRef.current.querySelector<HTMLElement>(`[data-msg-id="${last.id}"]`)
      if (el) { box.scrollTo({ top: Math.max(0, el.offsetTop - 24), behavior: 'smooth' }); return }
    }
    box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' })
  }, [awayFromChat, loading, sid, msgs])

  const handleErr = useCallback((e: unknown, text: string, pid: string) => {
    const replace = (m: Msg) => {
      scrollIntentRef.current = 'live'
      setMsgs(ms => ms.map(x => (x.id === pid ? m : x)))
    }
    if (e instanceof DOMException && e.name === 'AbortError') {
      const req = activeReqRef.current
      replace({
        id: pid,
        role: 'note',
        text: '已停止生成。',
        kind: 'info',
        regenerate: req && req.pid === pid ? { requestId: req.requestId, text } : undefined,
      })
      return
    }
    if (e instanceof ApiError) {
      if (e.status === 401) { setMsgs(ms => ms.filter(x => x.id !== pid)); onUnauthorized(); return }
      if (e.code === 'daily_limit') {
        const q = e.extra as unknown as Quota
        if (q && typeof q.remaining === 'number') onQuota(q)
        replace({ id: pid, role: 'note', text: e.message, kind: 'limit' })
        return
      }
      if (e.code === 'forbidden_session' || e.code === 'session_deleted') {
        const s = newSid(); setSid(s); sidRef.current = s; setProject({})
        replace({ id: pid, role: 'note', text: '这个会话已失效，已为你新建对话，请重新发送。', kind: 'error', retry: text })
        return
      }
      replace({ id: pid, role: 'note', text: e.message, kind: 'error', retry: text })
      return
    }
    replace({ id: pid, role: 'note', text: '网络异常，没有收到结果，请重试。', kind: 'error', retry: text })
  }, [onQuota, onUnauthorized])

  /** opts.fresh：从项目首页"在本项目中新开窗口"发出的第一条消息（调用前已 startFresh，不受上一个窗口的忙闲与回答数影响），项目固定为 opts.projectId */
  const send = useCallback(async (raw: string, opts?: { projectId?: string; fresh?: boolean; regenerateOf?: string }) => {
    const text = raw.trim().slice(0, 500)
    if (requests.current.has(sidRef.current) || !text || libraryBlocked || (busy && !opts?.fresh) || keysMissing || (!opts?.regenerateOf && me.remaining !== null && me.remaining <= 0)) return
    const pid = mid()
    const requestId = newRequestId()
    const reqSid = sidRef.current
    const c = new AbortController()
    const req = { controller: c, requestId, sid: reqSid, text, pid, msgs: [] as Msg[], project: opts?.fresh ? {} : project, resolution: resolutionRef.current }
    requests.current.set(reqSid, req)
    const release = holdWindow('chat:' + reqSid)
    const generation = getChatCacheGeneration()
    activeReqRef.current = req
    bumpSessionEpoch(reqSid)
    setInput(''); setConflictErr('')
    setChanged({})
    // 新窗口选了项目：第一条消息带 project_id（后端只在会话首次创建时生效；第一轮出错重试时仍带上）
    const projectId = opts?.fresh ? opts.projectId : !hasAnswers && pickedProject ? pickedProject : undefined
    scrollIntentRef.current = 'live'
    setMsgs(ms => {
      const base = (opts?.fresh ? [] : ms).filter(m => !(m.role === 'note' && m.kind === 'info'))
      const last = base[base.length - 1]
      const cleaned = opts?.regenerateOf && last?.role === 'user' && last.text === text ? base.slice(0, -1) : base
      const next: Msg[] = [...cleaned, { id: mid(), role: 'user', text }, { id: pid, role: 'pending', stages: idleStages(), queued: false, startedAt: Date.now() }]
      req.msgs = next
      msgsRef.current = next
      return next
    })
    const patchPending = (f: (p: PendMsg) => PendMsg) => {
      if (generation !== getChatCacheGeneration()) return
      req.msgs = req.msgs.map(m => m.id === pid && m.role === 'pending' ? f(m) : m)
      if (sidRef.current === reqSid) { msgsRef.current = req.msgs; setMsgs(req.msgs) }
    }
    try {
      const res = await streamChat(reqSid, text, {
        onAccepted: q => onQuota(q),
        onQueued: () => patchPending(p => ({ ...p, queued: true })),
        onStarted: () => patchPending(p => ({ ...p, queued: false })),
        onStage: ev => patchPending(p => ({
          ...p, stages: { ...p.stages, [ev.stage]: ev.status === 'start' ? 'now' : ev.status === 'done' ? 'done' : 'skipped' },
        })),
      }, c.signal, undefined, showScope ? scope : undefined, projectId, { requestId, regenerateOf: opts?.regenerateOf })
      if (generation !== getChatCacheGeneration()) return
      if (sidRef.current === reqSid) req.msgs = msgsRef.current
      const nextMsgs: Msg[] = req.msgs.map(m => (m.id === pid ? ({ id: pid, role: 'assistant', res, live: true } as AsstMsg) : m))
      if (sidRef.current === reqSid) {
        scrollIntentRef.current = 'live'
        msgsRef.current = nextMsgs
        setMsgs(nextMsgs)
        setProject(res.project_info || {})
        const ch: Changed = {}
        for (const u of res.project_updates || []) ch[u.字段] = u
        setChanged(ch)
        setActiveMsg(null); setActiveCite(null)
        setTimeout(() => setChanged({}), 9000)
      }
      updateChatSessionAfterSend(reqSid, text, res, nextMsgs, req.resolution)
      if ((res.project_updates?.length ?? 0) > 0) {
        const ownerProj = sidebarRef.current?.projects.find(p => p.windows.some(w => w.id === reqSid))?.id ?? projectId
        invalidateProjectChatCaches(ownerProj, reqSid)
      }
    } catch (e) {
      if (generation !== getChatCacheGeneration()) return
      if (sidRef.current === reqSid) handleErr(e, text, pid)
      else {
        req.msgs = req.msgs.map(m => m.id === pid ? { id: pid, role: 'note', text: e instanceof Error ? e.message : '网络异常，没有收到结果，请重试。', kind: 'error', retry: text } : m)
      }
    } finally {
      if (activeReqRef.current?.pid === pid) activeReqRef.current = null
      requests.current.delete(reqSid)
      release()
      refreshSidebar(); setMemRev(x => x + 1)
    }
  }, [busy, keysMissing, libraryBlocked, me.remaining, onQuota, handleErr, refreshSidebar, showScope, scope, hasAnswers, pickedProject, project, invalidateProjectChatCaches])

  const stop = () => {
    const req = requests.current.get(sidRef.current)
    if (req) { activeReqRef.current = req; req.controller.abort() }
    if (!req) return
    invalidateChatSession(req.sid)
    void cancelChat(req.requestId).catch(async e => {
      if (e instanceof ApiError && e.status === 409 && e.code === 'already_done') {
        if (sidRef.current !== req.sid) return
        try {
          const d = await getTurns(req.sid)
          const { entry } = putCachedChatSession(req.sid, d)
          if (sidRef.current !== req.sid) return
          scrollIntentRef.current = 'live'
          const nextMsgs: Msg[] = [...entry.msgs, { id: mid(), role: 'note', text: '回答已生成', kind: 'info' }]
          msgsRef.current = nextMsgs
          resolutionRef.current = entry.data.resolution ?? null
          setMsgs(nextMsgs)
          setProject(entry.data.project_info || {})
          setResolutionState(entry.data.resolution ?? null)
          refreshSidebar(); setMemRev(x => x + 1)
        } catch (err) {
          unauthorized(err)
        }
      }
    })
  }

  const pickResolution = async (v: Resolution) => {
    setResError('')
    const targetSid = sidRef.current
    try {
      await setResolution(targetSid, v)
      resolutionRef.current = v
      setResolutionState(v)
      updateChatSessionResolution(targetSid, v)
      refreshSidebar()
    } catch (e) {
      if (unauthorized(e)) return
      setResError('没有保存成功，可以稍后在对话底部再选一次')
    }
  }

  const applySessionView = useCallback((id: string, entry: CachedChatSession, intent: 'restore' | 'silent', resetUi: boolean) => {
    setSid(id); sidRef.current = id
    scrollIntentRef.current = intent
    msgsRef.current = entry.msgs
    resolutionRef.current = entry.data.resolution ?? null
    setMsgs(entry.msgs)
    setProject(entry.data.project_info || {})
    setResolutionState(entry.data.resolution ?? null)
    if (resetUi) {
      setChanged({}); setActiveCite(null); setActiveMsg(null); setSheet(false); setProjDrop(false)
      setResError('')
      setPickedProject(null); setDrawingSeed(null); setDrawingWin(null); setChatFile(null); setChatFileErr(''); setConflictErr('')
    }
  }, [])

  const revalidateSession = useCallback(async (id: string, seq: number, hadCache: boolean) => {
    const c = new AbortController()
    loadCtrlsRef.current.add(c)
    const startGen = getChatCacheGeneration()
    const startEpoch = getSessionEpoch(id)
    try {
      if (requests.current.has(id)) return
      const d = await getTurns(id, c.signal)
      if (requests.current.has(id)) return
      if (startGen !== getChatCacheGeneration() || startEpoch !== getSessionEpoch(id)) return
      const { changed, entry } = putCachedChatSession(id, d)
      if (seq !== openSeqRef.current) return      // 已被切走：仅写回缓存，不改当前界面
      clearLoadingState()
      if (!hadCache) {
        applySessionView(id, entry, 'restore', true)
      } else if (changed) {
        applySessionView(id, entry, 'silent', false)
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') return
      if (seq !== openSeqRef.current) return
      clearLoadingState()
      if (!unauthorized(e)) {
        if (e instanceof ApiError && (e.status === 404 || e.status === 403)) removeChatSession(id)
        refreshSidebar()      // 窗口已被删除等：刷新左栏
      }
    } finally {
      loadCtrlsRef.current.delete(c)
    }
  }, [applySessionView, clearLoadingState, refreshSidebar, unauthorized])

  /** 新建窗口：中止在途读取、清掉等待状态，直接回到空白"新窗口"页；project 非空时默认选中该项目 */
  const newWindow = (project: string | null = null) => {
    saveCurrentScroll()
    openSeqRef.current++
    abortPendingLoads()
    clearLoadingState()
    startFresh()
    if (project) setPickedProject(project)
    go(CHAT_HASH)
    setDrawer(false)
    refreshSidebar()
  }

  const doOpenSession = useCallback((id: string) => {
    expiredChat.current = null
    saveCurrentScroll()
    const seq = ++openSeqRef.current
    const running = requests.current.get(id)
    if (running) {
      clearLoadingState()
      setSid(id); sidRef.current = id; msgsRef.current = running.msgs; setMsgs(running.msgs)
      setProject(running.project); resolutionRef.current = running.resolution; setResolutionState(running.resolution)
      setActiveCite(null); setActiveMsg(null); setSheet(false); setChanged({}); setInput(''); go(CHAT_HASH)
      return
    }
    const cached = getCachedChatSession(id)
    if (cached) {
      clearLoadingState()
      applySessionView(id, cached, 'restore', true)
      go(CHAT_HASH)
      void revalidateSession(id, seq, true)
      return
    }
    clearLoadingState()
    setSid(id); sidRef.current = id
    msgsRef.current = []
    resolutionRef.current = null
    setMsgs([]); setProject({}); setChanged({}); setActiveCite(null); setActiveMsg(null); setSheet(false); setProjDrop(false)
    setResolutionState(null); setResError('')
    setPickedProject(null); setDrawingSeed(null); setDrawingWin(null); setChatFile(null); setChatFileErr(''); setConflictErr('')
    setLoading(true)
    loadingTimerRef.current = window.setTimeout(() => {
      loadingTimerRef.current = null
      if (openSeqRef.current === seq) setShowLoading(true)
    }, 300)
    go(CHAT_HASH)
    void revalidateSession(id, seq, false)
  }, [applySessionView, clearLoadingState, revalidateSession, saveCurrentScroll])

  const openSession = (id: string) => {
    setDrawer(false)
    if (!requests.current.has(id) && windowExpired('chat:' + id)) { doOpenSession(id); return }
    if (id === sidRef.current && msgsRef.current.length > 0 && !loadingRef.current) {
      if (route.kind !== 'chat') {
        const seq = ++openSeqRef.current
        scrollIntentRef.current = 'restore'
        go(CHAT_HASH)
        void revalidateSession(id, seq, true)
      }
      return
    }
    if (id === sidRef.current && loadingRef.current) { go(CHAT_HASH); return }
    doOpenSession(id)
  }

  /** 点左栏的窗口：规范检索窗口按历史会话打开；图纸窗口优先用本地 session → task_id 缓存直达，缺缓存时再请求 */
  const openWindow = async (w: SidebarWindow) => {
    setDrawer(false)
    if (w.kind !== 'drawing') { openSession(w.id); return }
    saveCurrentScroll()
    const seq = ++openSeqRef.current
    clearLoadingState()
    const cachedTaskId = getSessionDrawingTask(w.id)
    if (cachedTaskId) {
      taskWindows.current.set(cachedTaskId, w.id)
      setDrawingSeed(null); setDrawingWin(w.id); go(drawingHash(cachedTaskId))
      return
    }
    const c = new AbortController()
    loadCtrlsRef.current.add(c)
    try {
      const d = await getSessionDrawing(w.id, c.signal)
      if (d.drawing_task_id) {
        setSessionDrawingTask(w.id, d.drawing_task_id)
        taskWindows.current.set(d.drawing_task_id, w.id)
      }
      if (seq !== openSeqRef.current) return
      if (d.drawing_task_id) { setDrawingSeed(null); setDrawingWin(w.id); go(drawingHash(d.drawing_task_id)) }
      else setNotice('这个图纸窗口没有关联的检查结果。')
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') return
      if (seq !== openSeqRef.current) return
      if (!unauthorized(e)) { setNotice(e instanceof Error ? e.message : '没有打开图纸窗口，请重试'); refreshSidebar() }
    } finally {
      loadCtrlsRef.current.delete(c)
    }
  }

  /** 左栏点项目标题 / 新建项目后的入口：进入项目首页 */
  const openProject = (id: string) => { saveCurrentScroll(); openSeqRef.current++; clearLoadingState(); setDrawer(false); setProjDrop(false); go(projectHash(id)) }
  /** 项目首页"在本项目中新开窗口"：新建窗口并放入本项目，第一条消息带 project_id，进入规范检索窗口 */
  const sendInProject = (text: string, projectId: string) => {
    saveCurrentScroll()
    openSeqRef.current++
    abortPendingLoads()
    clearLoadingState()
    startFresh()
    setPickedProject(projectId)
    go(CHAT_HASH)
    void send(text, { projectId, fresh: true })
  }

  const fromProject = useRef<string | null>(null)        // 阶段 3：从项目首页打开的图纸，确认页的"返回项目"回到它
  const openDrawing = (taskId: string) => { saveCurrentScroll(); openSeqRef.current++; clearLoadingState(); setDrawer(false); setDrawingWin(taskWindows.current.get(taskId) ?? null); fromProject.current = route.kind === 'project' ? route.id : null; go(drawingHash(taskId)) }       // 回答里的图纸链接：同时恢复结果和图纸助手的对话
  const openDrawingPage = () => { saveCurrentScroll(); openSeqRef.current++; clearLoadingState(); setDrawer(false); setProjDrop(false); setDrawingSeed(null); setDrawingWin(null); go(DRAWING_HASH) }
  const openLibraryPage = () => { saveCurrentScroll(); openSeqRef.current++; clearLoadingState(); setDrawer(false); setProjDrop(false); go(LIBRARY_HASH) }
  const openRulesPage = () => { saveCurrentScroll(); openSeqRef.current++; clearLoadingState(); setDrawer(false); setProjDrop(false); go(RULES_HASH) }
  const locateOnDrawing = (target: DrawingFocusTarget) => { saveCurrentScroll(); openSeqRef.current++; clearLoadingState(); setFocusTarget(target); setDrawer(false); setDrawingWin(taskWindows.current.get(target.taskId) ?? null); go(drawingHash(target.taskId)) }

  /** 新窗口点"上传图纸"选好文件后按回车：带着文件与项目进入现有的上传页 */
  const startDrawing = (file: File, projectId: string | null) => {
    setDrawingSeed({ file, projectId }); setDrawingWin(null)
    go(DRAWING_HASH)
  }
  /** 规范检索窗口里选了图纸再按回车：带着本窗口的 session_id 进入现有的上传页，上传成功后本窗口变为图纸窗口 */
  const startChatDrawing = (file: File) => {
    setDrawingSeed({ file, projectId: null, sessionId: sidRef.current }); setDrawingWin(null)
    setChatFile(null); setChatFileErr('')
    go(DRAWING_HASH)
  }
  const chooseChatFile = (f: File | null | undefined) => {
    if (!f) return
    if (!/\.dwg$/i.test(f.name)) { setChatFileErr('仅接受 .dwg 文件（天正 T3 导出的 DWG）'); return }
    setChatFileErr(''); setChatFile(f)
  }
  /** 没有放入项目时：先在后端建出一个空窗口，上传时带 session_id，后端把它转为图纸窗口（左栏才会出现） */
  const ensureDrawingSession = async (): Promise<string | undefined> => {
    if (drawingSeed?.sessionId) return drawingSeed.sessionId       // 规范检索窗口里上传：沿用本窗口
    const s = newSid()
    try { await patchSessionProject(s, {}); return s } catch (e) { unauthorized(e); return undefined }
  }
  const drawingStarted = (taskId: string, sessionId?: string) => {
    if (sessionId) {
      taskWindows.current.set(taskId, sessionId)
      setSessionDrawingTask(sessionId, taskId)
      invalidateChatSession(sessionId)
    }
    setDrawingSeed(null); setDrawingWin(sessionId ?? null)
    go(drawingHash(taskId)); refreshSidebar()
  }

  /* ---------- 左栏动作：项目与窗口 ---------- */
  const doMove = async (w: SidebarWindow, p: { id: string; name: string }, choice?: 'use_project' | 'keep') => {
    try {
      await moveSession(w.id, p.id, choice)
      invalidateChatSession(w.id)
      setDlg(null)
      refreshSidebar()
      if (w.id === sidRef.current && msgs.length > 0) getSessionProject(w.id).then(r => { setProject(r.project_info); updateChatSessionProjectInfo(w.id, r.project_info) }).catch(() => {})
    } catch (e) {
      if (unauthorized(e)) return
      const msg = e instanceof Error ? e.message : '没有移入成功，请重试'
      if (e instanceof ApiError && e.status === 409 && e.code === 'info_mismatch' && !choice) {
        setDlg({ kind: 'mismatch', w, p, diffs: mismatchDiffs(e), error: '', busy: false })
      } else if (choice) {
        setDlg(d => (d && d.kind === 'mismatch' ? { ...d, error: msg, busy: false } : d))
      } else {
        setDlg(null); setNotice(msg); refreshSidebar()
      }
    }
  }

  const projectSaved = (saved: { id: string; name: string }) => {
    const d = dlg
    setDlg(null)
    refreshSidebar()
    if (d?.kind === 'project' && d.moveWin) void doMove(d.moveWin, { id: saved.id, name: saved.name })
    else if (d?.kind === 'project' && d.edit) { invalidateProjectChatCaches(d.edit.id) }
    else newWindow(saved.id)           // 新建项目后进入新窗口并默认选中它（沿用任务 ④ 的做法；项目首页从左栏标题进入）
  }

  const projectDeleted = (id: string) => {
    const owner = sidebar?.projects.find(p => p.id === id)
    const ids = new Set((owner?.windows ?? []).map(w => w.id))
    for (const wid of ids) removeChatSession(wid)
    setKeptDrawings(old => old.filter(x => x.project !== id && !ids.has(x.win ?? taskWindows.current.get(x.id) ?? '')))
    const inside = (route.kind === 'chat' && msgs.length > 0 && ids.has(sidRef.current)) || (inDrawing && !!drawingWin && ids.has(drawingWin))
    setDlg(null)
    if (pickedProject === id) setPickedProject(null)
    if (inside) newWindow()
    else refreshSidebar()
  }

  const handleRenameWindow = async (w: SidebarWindow, title: string) => {
    try {
      const res = await renameSession(w.id, title)
      setSidebar(cur => {
        if (!cur) return cur
        const patchWin = (x: SidebarWindow): SidebarWindow => {
          if (x.id !== w.id) return x
          const next = { ...x, title: res.title }
          if (res.custom) next.custom = true
          else delete next.custom
          return next
        }
        return {
          projects: cur.projects.map(pr => ({ ...pr, windows: pr.windows.map(patchWin) })),
          windows: cur.windows.map(patchWin),
        }
      })
      refreshSidebar()
    } catch (e) {
      if (unauthorized(e)) return
      throw e
    }
  }

  const handleDemoReset = (oldPid: string, newPid: string) => {
    const oldProj = sidebar?.projects.find(p => p.id === oldPid)
    const oldDetail = getPanelCache<ProjectDetail>(panelKeys.project(oldPid))
    const winIds = new Set<string>([
      ...(oldProj?.windows ?? []).map(w => w.id),
      ...(oldDetail?.windows ?? []).map(w => w.id),
    ])
    for (const wid of winIds) removeChatSession(wid)
    const taskIds = new Set<string>([
      ...(oldDetail?.drawings ?? []).map(d => d.task_id).filter(Boolean),
    ])
    for (const [tid, wid] of [...taskWindows.current.entries()]) {
      if (winIds.has(wid)) {
        taskIds.add(tid)
        taskWindows.current.delete(tid)
      }
    }
    for (const tid of taskIds) {
      clearDrawingCache(tid)
      try {
        const prefix = `confirm-draft:${me.uid}:${tid}:`
        for (const k of Object.keys(localStorage)) if (k.startsWith(prefix)) localStorage.removeItem(k)
      } catch { /* 忽略 */ }
    }
    setKeptDrawings(old => old.filter(x => x.project !== oldPid && !winIds.has(x.win ?? '') && !taskIds.has(x.id)))
    if (winIds.has(sidRef.current)) startFresh()
    if (pickedProject === oldPid) setPickedProject(newPid)
    if (fromProject.current === oldPid) fromProject.current = null
    setDlg(null)
    setDemoResetRev(x => x + 1)
    refreshSidebar()
    go(projectHash(newPid))
  }

  const confirmDeleteWindow = async () => {
    if (dlg?.kind !== 'delWindow') return
    const w = dlg.w
    setDlg({ ...dlg, busy: true, error: '' })
    try {
      await deleteSession(w.id)
      removeChatSession(w.id)
      setKeptDrawings(old => old.filter(x => (x.win ?? taskWindows.current.get(x.id)) !== w.id))
      setDlg(null)
      if ((route.kind === 'chat' && w.id === sidRef.current) || (inDrawing && w.id === drawingWin)) newWindow()
      else refreshSidebar()
    } catch (e) {
      if (unauthorized(e)) return
      setDlg({ kind: 'delWindow', w, busy: false, error: e instanceof Error ? e.message : '没有删除成功，请重试' })      // 409 drawing_running 显示后端的 detail
    }
  }

  /** 阶段 5：窗口在项目里时，改项目信息带 base_updated_at（页面上项目的 updated_at）；已被别人改过 → 409 stale_version，弹冲突对话框。
   *  自己改完后重新读一次项目，记下新的 updated_at（否则下一次改动会和自己上一次的改动冲突）。窗口不在项目里时请求与原来逐字节相同。 */
  const patchProjInfo = async (patch: Record<string, string | number | null | boolean>) => {
    const pid = winProjectId
    const base = pid && projBase.current?.id === pid ? projBase.current.at : undefined
    try {
      const r = await patchSessionProject(sidRef.current, base != null ? { ...patch, base_updated_at: base } : patch)
      if (pid && base != null) { try { projBase.current = { id: pid, at: (await getProject(pid)).updated_at } } catch { projBase.current = null } }
      return r
    } catch (e) {
      const st = staleOf(e)
      if (st) setProjStale(st)
      throw e
    }
  }
  /** 冲突对话框"刷新查看对方的修改"：重新读项目信息，窗口里显示最新值（没提交的输入框保持原样） */
  const refreshProjStale = async () => {
    if (!winProjectId) { setProjStale(null); return }
    setProjStaleBusy(true)
    try {
      const d = await getProject(winProjectId)
      projBase.current = { id: winProjectId, at: d.updated_at }
      setProject(d.info as ProjectInfo)
      updateChatSessionProjectInfo(sidRef.current, d.info as ProjectInfo)
      invalidateProjectChatCaches(winProjectId, sidRef.current)
      setInfoRevision(x => x + 1)
      setProjStale(null)
      refreshSidebar()
    } catch (e) { if (!unauthorized(e)) { setProjStale(null); setNotice(e instanceof Error ? e.message : '没有刷新成功，请重试') } }
    finally { setProjStaleBusy(false) }
  }

  const patchField = async (field: string, value: string | null) => {
    try {
      const r = await patchProjInfo({ [field]: value })
      setProject(r.project_info)
      updateChatSessionProjectInfo(sidRef.current, r.project_info)
      invalidateProjectChatCaches(winProjectId, sidRef.current)
      return r.project_info
    } catch (e) {
      unauthorized(e)
      throw e
    }
  }
  const clearAll = async () => {
    try {
      const info = (await patchProjInfo({ clear: true })).project_info
      setProject(info)
      updateChatSessionProjectInfo(sidRef.current, info)
      invalidateProjectChatCaches(winProjectId, sidRef.current)
    } catch (e) { unauthorized(e) }
  }
  const undo = async (m: AsstMsg) => {
    const patch: Record<string, string | number | null> = {}
    for (const u of m.res.project_updates) patch[u.字段] = u.原值
    try {
      const r = await patchProjInfo(patch)
      setProject(r.project_info); setChanged({})
      updateChatSessionProjectInfo(sidRef.current, r.project_info)
      invalidateProjectChatCaches(winProjectId, sidRef.current)
      setMsgs(ms => ms.map(x => (x.id === m.id ? { ...m, undone: true } : x)))
    } catch (e) { unauthorized(e) }
  }

  /* ---------- 阶段 2 任务 ⑤：窗口所在的项目、记忆、项目信息冲突 ---------- */
  // 窗口在哪个项目里：以左栏数据为准；刚在项目首页 / 新窗口里选了项目发出第一条消息、左栏还没刷新时用 pickedProject
  const winProject: SidebarProject | null = sidebar?.projects.find(p => p.windows.some(w => w.id === sid)) ?? null
  const winProjectId = winProject?.id ?? (pickedProject && msgs.length > 0 ? pickedProject : null)
  const winProjectName = winProject?.name ?? sidebar?.projects.find(p => p.id === winProjectId)?.name ?? ''
  const winTitle = [...(winProject?.windows ?? []), ...(sidebar?.windows ?? [])].find(w => w.id === sid)?.title
    || (msgs.find(m => m.role === 'user') as { text: string } | undefined)?.text.slice(0, 30) || '新窗口'
  const memScope = (): MemoryScope => (winProjectId
    ? { kind: 'project', id: winProjectId, name: winProjectName,
        windows: winProject ? { qa: winProject.windows.filter(w => w.kind !== 'drawing').length, drawing: winProject.windows.filter(w => w.kind === 'drawing').length } : undefined }
    : { kind: 'window', id: sid, title: winTitle })
  const openMemory = () => setMemDlg(memScope())

  // 项目信息编辑沿用进入窗口时的版本，供共享项目冲突检查。
  const chatReady = route.kind === 'chat' && !loading && hasAnswers
  const winProjectVersion = sidebar?.projects.find(p => p.id === winProjectId)?.updated_at
  useEffect(() => {
    if (!chatReady || !winProjectId || winProjectVersion == null) return
    projBase.current = { id: winProjectId, at: winProjectVersion }
    // 侧栏刷新时保留当前窗口的编辑基准。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatReady, winProjectId, sid, winProjectVersion != null])

  const conflictKey = (msgId: string, c: ProjectConflict) => `${msgId}:${c.field}`
  const keepProject = (m: AsstMsg, c: ProjectConflict) => setConflictDone(d => ({ ...d, [conflictKey(m.id, c)]: {
    kind: 'once', text: `本轮按 ${fieldValue(c.field, c.turn_value)} 回答，项目信息仍为 ${fieldValue(c.field, c.project_value)}。` } }))
  /** "把项目信息改为 X"：取项目当前的全部信息，改这一个字段后整体提交（PATCH /api/projects/{id} 的 info 是整体替换） */
  const updateProject = async (m: AsstMsg, c: ProjectConflict) => {
    if (!winProjectId) return
    setConflictBusy(true); setConflictErr('')
    try {
      const cur = await getProject(winProjectId)
      const base = projBase.current?.id === winProjectId ? projBase.current.at : cur.updated_at       // 阶段 5：冲突检查；页面上的 updated_at 优先
      const saved = await patchProject(winProjectId, { info: { ...cur.info, [c.field]: c.turn_value as string | number }, base_updated_at: base })
      projBase.current = { id: winProjectId, at: saved.updated_at }
      setProject(saved.info as ProjectInfo)
      updateChatSessionProjectInfo(sidRef.current, saved.info as ProjectInfo)
      invalidateProjectChatCaches(winProjectId, sidRef.current)
      setConflictDone(d => ({ ...d, [conflictKey(m.id, c)]: { kind: 'updated',
        text: `已把项目信息的${c.field}改为 ${fieldValue(c.field, c.turn_value)}，项目里的其他窗口之后也按 ${fieldValue(c.field, c.turn_value)}。` } }))
      refreshSidebar()
    } catch (e) {
      const st = staleOf(e)
      if (st) setProjStale(st)
      if (!unauthorized(e)) setConflictErr(e instanceof Error ? e.message : '没有改成功，请重试')
    } finally { setConflictBusy(false) }
  }
  // 项目信息格里标"本轮"：最后一条回答里还没有改成项目信息的冲突字段（只在项目内窗口）
  const turnMarks: Record<string, string | number | null> = {}
  if (winProjectId && lastAsst) {
    for (const c of lastAsst.res.project_conflicts ?? []) if (conflictDone[conflictKey(lastAsst.id, c)]?.kind !== 'updated') turnMarks[c.field] = c.turn_value
  }

  const onCite = (msgId: string, cid: string) => {
    setActiveMsg(msgId); setActiveCite(cid)
    if (mobile) setSheet(true); else setSideOpen(true)
  }
  const srcMsg = (msgs.find(m => m.id === activeMsg && m.role === 'assistant') as AsstMsg | undefined)
    ?? [...msgs].reverse().find((m): m is AsstMsg => m.role === 'assistant' && m.res.citations.length > 0)
  const srcCites = srcMsg?.res.citations ?? []
  const mixedCites = isMixed(srcCites)
  const usedBy = (cid: string) => (srcMsg?.res.structured?.points ?? []).filter(p => p.cites.includes(cid)).map(p => p.no)

  useEffect(() => {
    if (!activeCite) return
    document.querySelector(`.float-card [data-testid="cite-card-${activeCite}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [activeCite, activeMsg, sideOpen])

  const onKey = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submitChat() }
  }
  /** 发送：选了图纸 = 本窗口转为图纸自查（进入上传页），否则是追问 */
  const submitChat = () => { if (chatFile) startChatDrawing(chatFile); else void send(input) }
  const grow = (el: HTMLTextAreaElement) => { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 140) + 'px' }

  const summary = projectSummary(project)
  const hasProject = Object.keys(project).length > 0
  const compactRefs = !mobile && sideOpen        // 右侧面板打开时，回答中的规范依据只列清单

  const projectBlock = (
    <>
      <ProjectGrid revision={infoRevision} project={project} changed={changed} turn={turnMarks} onPatch={patchField} />
      <div className="small muted">对话中提到的项目条件会自动记录，可随时修改或清除。</div>
    </>
  )

  // ---------- 对话框（左栏、个人中心、本地版设置共用） ----------
  const dialogs = (
    <>
      {dlg?.kind === 'project' && <ProjectFormDialog project={dlg.edit ?? null} onClose={() => setDlg(null)} onSaved={projectSaved} onMemoryChanged={() => setMemRev(x => x + 1)} onUnauthorized={onUnauthorized} />}
      {dlg?.kind === 'delProject' && <DeleteProjectDialog project={dlg.p} onClose={() => setDlg(null)} onDeleted={projectDeleted} onUnauthorized={onUnauthorized} />}
      {dlg?.kind === 'resetDemo' && <ResetDemoDialog projectId={dlg.p.id} onClose={() => setDlg(null)} onReset={handleDemoReset} onUnauthorized={onUnauthorized} />}
      {dlg?.kind === 'delWindow' && <DeleteWindowDialog title={dlg.w.title || '（空）'} drawing={dlg.w.kind === 'drawing'} error={dlg.error} busy={dlg.busy} onCancel={() => setDlg(null)} onConfirm={confirmDeleteWindow} />}
      {dlg?.kind === 'mismatch' && (
        <MismatchDialog projectName={dlg.p.name} diffs={dlg.diffs} error={dlg.error} busy={dlg.busy} onCancel={() => setDlg(null)}
          onChoose={c => { setDlg({ ...dlg, busy: true, error: '' }); void doMove(dlg.w, dlg.p, c) }} />
      )}
      {memDlg && <MemoryDialog scope={memDlg} onClose={() => { setMemDlg(null); setMemRev(x => x + 1) }} onUnauthorized={onUnauthorized} />}
      {projStale && <StaleDialog kind="project" by={projStale.by} message={projStale.message} busy={projStaleBusy} onCancel={() => setProjStale(null)} onRefresh={() => void refreshProjStale()} />}
      {notice && <div className="toast" role="alert" data-testid="notice">{notice}<button className="btn btn-quiet" aria-label="关闭提示" onClick={() => setNotice('')}>×</button></div>}
    </>
  )
  const newProjectDlg = () => setDlg({ kind: 'project' })
  const editProjectDlg = (p: { id: string; name: string }) => setDlg({ kind: 'project', edit: { id: p.id } })
  const resetDemoDlg = (p: { id: string; name: string }) => setDlg({ kind: 'resetDemo', p })
  const deleteProjectDlg = (p: { id: string; name: string }) => setDlg({ kind: 'delProject', p })
  const backToApp = () => go(CHAT_HASH)
  const projectsList: SidebarProject[] = sidebar?.projects ?? []

  const drawingProjectId = (drawingWin ? sidebar?.projects.find(p => p.windows.some(w => w.id === drawingWin))?.id : fromProject.current) ?? null
  const drawingProj = drawingProjectId ? sidebar?.projects.find(p => p.id === drawingProjectId) : undefined
  const drawingShared = !!drawingProj?.shared       // 阶段 5：评论显示作者
  const drawingOwner = !drawingProj?.shared || drawingProj.role === 'owner'
  const drawingBack = drawingProjectId && sidebar?.projects.some(p => p.id === drawingProjectId)
    ? { label: '‹ 返回项目', onBack: () => openProject(drawingProjectId) }
    : { label: '‹ 返回首页', onBack: () => newWindow() }

  const activeDrawingId = route.kind === 'drawing' ? route.taskId : null
  useEffect(() => {
    if (!activeDrawingId) return
    const known = drawingWin ?? taskWindows.current.get(activeDrawingId)
    if (known) {
      taskWindows.current.set(activeDrawingId, known)
      setSessionDrawingTask(known, activeDrawingId)
      setKeptDrawings(old => old.map(x => (x.id === activeDrawingId && x.win !== known ? { ...x, win: known } : x)))
      return
    }
    let alive = true
    void getDrawingWindow(activeDrawingId).then(w => {
      if (!alive || !w.session_id) return
      taskWindows.current.set(activeDrawingId, w.session_id)
      setSessionDrawingTask(w.session_id, activeDrawingId)
      setKeptDrawings(old => old.map(x => x.id === activeDrawingId ? { ...x, win: w.session_id } : x))
    }).catch(unauthorized)
    return () => { alive = false }
  }, [activeDrawingId, drawingWin, unauthorized])
  useEffect(() => {
    if (!activeDrawingId) return
    setKeptDrawings(old => {
      const win = drawingWin ?? taskWindows.current.get(activeDrawingId) ?? old.find(x => x.id === activeDrawingId)?.win ?? null
      const last = old[old.length - 1]
      if (last && last.id === activeDrawingId && last.win === win && last.project === drawingProjectId) return old
      const next = [...old.filter(x => x.id !== activeDrawingId), { id: activeDrawingId, win, project: drawingProjectId }]
      while (next.length > 3) {
        const victim = next.findIndex(x => x.id !== activeDrawingId && !windowBusy('drawing:' + x.id))
        if (victim < 0) break
        next.splice(victim, 1)
      }
      return next
    })
  }, [activeDrawingId, drawingWin, drawingProjectId])
  useEffect(() => {
    if (!sidebar) return
    const curMeta = new Map<string, { projectId: string | null; shared: boolean }>()
    for (const w of sidebar.windows) curMeta.set(w.id, { projectId: null, shared: false })
    for (const p of sidebar.projects) {
      for (const w of p.windows) curMeta.set(w.id, { projectId: p.id, shared: !!p.shared })
    }
    for (const [wid, prev] of knownWinMeta.current) {
      const cur = curMeta.get(wid)
      if (!cur) removeChatSession(wid)
      else if (cur.projectId !== prev.projectId || cur.shared !== prev.shared) invalidateChatSession(wid)
    }
    knownWinMeta.current = curMeta
    const ids = new Set(curMeta.keys())
    setKeptDrawings(old => old.filter(x => {
      const win = x.win ?? taskWindows.current.get(x.id)
      if (win && ids.has(win)) knownWindows.current.add(win)
      if (win && knownWindows.current.has(win) && !ids.has(win)) { clearDrawingCache(x.id); return false }
      return true
    }))
  }, [sidebar])

  const accountManage = { projects: projectsList, windows: sidebar?.windows ?? [], onNewProject: newProjectDlg, onEditProject: editProjectDlg, onDeleteProject: deleteProjectDlg, onUnauthorized, onBack: backToApp }

  const scopeRow = showScope && libInfo ? (
    <div className="scope-row" data-testid="scope-switch" role="radiogroup" aria-label="检索范围">
      <span className="small muted">检索范围</span>
      <div className="seg-tabs">
        {SCOPES.map(s => (
          <button key={s} className={'seg-tab' + (scope === s ? ' on' : '')} role="radio" aria-checked={scope === s} disabled={busy}
            data-testid={`scope-${s}`} onClick={() => setScope(s)}>{libInfo.texts.scope_labels[s]}</button>
        ))}
      </div>
    </div>
  ) : null
  const quotaBanner = noQuota ? <div className="queue-note" data-testid="quota-banner" role="status">今天的提问次数已用完（每天最多 {me.daily_limit} 条），北京时间明天零点恢复。</div> : null

  const mobileChip = awayFromChat || isNewWindow ? null : (
    <button className="btn btn-secondary btn-quiet" data-testid="proj-chip" aria-expanded={projDrop} onClick={() => setProjDrop(o => !o)}>
      <span className="proj-chip" style={hasProject ? undefined : { borderColor: 'var(--n400)', color: 'var(--n700)' }}>{summary || '项目信息'}</span>
      <span style={{ transform: projDrop ? 'rotate(180deg)' : 'none', display: 'flex' }}><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5"><path d="m6 9 6 6 6-6" /></svg></span>
    </button>
  )

  // 悬浮卡片"参考"（画板 Chat.dc.html）：引用原文 / 项目信息两段可折叠，整卡可收起；替代原来的右侧面板（手机仍用底部弹层与顶部项目信息条）
  const refCard = (
    <FloatCard label="参考" open={sideOpen} onOpen={() => setSideOpen(true)} onClose={() => setSideOpen(false)}
      collapsedLabel={<>参考 · 引用原文 {srcCites.length}</>} testId="side-panel" openTestId="expand-side" closeTestId="collapse-side">
      <FloatSection title={<>引用原文 <span className="num" data-testid="cites-count">{srcCites.length}</span></>} open={fold.cite} onToggle={() => setFold(f => ({ ...f, cite: !f.cite }))} testId="ref-cites">
        {srcCites.length === 0 && <div className="muted small" data-testid="no-cites">回答中的引用编号对应的规范原文会显示在这里。</div>}
        {srcCites.map(c => (
          <CitationCard key={c.citation_id} c={c} usedBy={usedBy(c.citation_id)} active={activeCite === c.citation_id} mixed={mixedCites}
            onSelect={() => { setActiveMsg(srcMsg!.id); setActiveCite(c.citation_id) }} />
        ))}
      </FloatSection>
      <FloatSection title="项目信息" open={fold.info} onToggle={() => setFold(f => ({ ...f, info: !f.info }))} testId="ref-info"
        right={hasProject ? <button type="button" className="btn btn-ghost small" data-testid="clear-project" onClick={clearAll}>全部清除</button> : undefined}>
        {projectBlock}
      </FloatSection>
    </FloatCard>
  )

  const hasFloat = !mobile && !awayFromChat && !isNewWindow && sideOpen
  const chatCol = (
        <div className={'chat-col' + (hasFloat ? ' has-float' : '')}>
          {mobile && projDrop && (
            <>
              <div className="sheet-backdrop" style={{ zIndex: 19, top: 52 }} onClick={() => setProjDrop(false)} />
              <div className="proj-drop" data-testid="proj-drop">
                <div className="side-head"><h3 style={{ fontSize: 18 }}>项目信息</h3>
                  {hasProject && <button className="btn btn-ghost" style={{ fontSize: 13 }} onClick={clearAll}>全部清除</button>}</div>
                {projectBlock}
                <div className="hr" />
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <button className="btn btn-secondary" onClick={() => { setProjDrop(false); setStdOpen(true) }}>已收录规范</button>
                </div>
              </div>
            </>
          )}

          <div className="win-head" data-testid="win-head">
            {winProjectId ? (
              <>
                <button type="button" className="win-crumb small" data-testid="win-project" title="打开项目首页" onClick={() => openProject(winProjectId)}><IconFolder size={14} />{winProjectName}</button>
                <span className="small muted">/</span>
              </>
            ) : null}
            <span className="win-title" data-testid="chat-title">{winTitle}</span>
          </div>

          <div className="messages" data-testid="messages" ref={messagesRef}
            onScroll={e => { if (!awayFromChatRef.current && !loadingRef.current && msgsRef.current.length > 0) setSessionScroll(sidRef.current, e.currentTarget.scrollTop) }}>
            <div className="thread" ref={threadRef}>
              {showLoading && <WindowLoading delay={0} />}
              {msgs.map((m, idx) => {
                if (m.role === 'user') {
                  return <div className="user-wrap" key={m.id} data-msg-id={m.id}><span className="small muted">提问</span><div className="user-bubble" data-testid="user-msg">{m.text}</div></div>
                }
                if (m.role === 'legacy') {
                  return (
                    <div className="box" key={m.id} data-msg-id={m.id} data-testid="legacy-msg">
                      <div className="title-row"><span className="tag tag-grey">早期记录，仅显示文字</span></div>
                      <div style={{ fontSize: 15, lineHeight: 1.85, whiteSpace: 'pre-wrap' }}>{m.text}</div>
                    </div>
                  )
                }
                if (m.role === 'pending') {
                  return <div key={m.id} data-msg-id={m.id}><Progress stages={m.stages} queued={m.queued} startedAt={m.startedAt} onStop={stop} /></div>
                }
                if (m.role === 'note') {
                  const isLatestStopped = !!m.regenerate && idx === msgs.length - 1
                  return (
                    <div className="box" key={m.id} data-msg-id={m.id} data-testid={`note-${m.kind}`} role={m.kind === 'info' ? 'status' : 'alert'}>
                      <div className="title-row">
                        <h4>{m.kind === 'limit' ? '今天的提问次数已用完' : m.kind === 'info' ? '提示' : '这一轮没有得到结果'}</h4>
                        {m.kind === 'limit' && <span className="tag tag-grey">每日限额</span>}
                      </div>
                      <div style={{ fontSize: 15, lineHeight: 1.85, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                        <span>{m.text}</span>
                        {isLatestStopped && (
                          <button type="button" className="btn btn-secondary" style={{ fontSize: 13 }} disabled={busy || keysMissing}
                            data-testid="regenerate" onClick={() => void send(m.regenerate!.text, { regenerateOf: m.regenerate!.requestId })}>重新生成</button>
                        )}
                      </div>
                      {m.retry && <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} disabled={busy} data-testid="retry" onClick={() => send(m.retry!)}>重试</button>}
                    </div>
                  )
                }
                const res = m.res
                const lines = changeLines(res.project_updates || [])
                return (
                  <div className="assistant" key={m.id} data-msg-id={m.id} data-testid="assistant-msg" data-mode={res.answer_mode}>
                    {res.project_notice && (
                      <div className="note-chip" data-testid="project-notice">
                        <IconWarn />
                        <span className="grow">{res.project_notice}</span>
                      </div>
                    )}
                    {lines.map((l, i) => (
                      <div className="note-chip" key={i} data-testid="project-note">
                        {l.icon === 'upd' ? <IconRefresh /> : <IconCheck />}
                        <span className="grow">{l.text}</span>
                        {i === lines.length - 1 && m.live && lastAsst?.id === m.id && !m.undone && (
                          <button className="btn btn-ghost" style={{ padding: '0 4px', fontSize: 13 }} data-testid="undo-project" onClick={() => undo(m)}>撤销</button>
                        )}
                        {i === lines.length - 1 && m.undone && <span className="small muted">已撤销</span>}
                      </div>
                    ))}
                    {res.memory_notice && (
                      <div className="mnote" data-testid="memory-notice">
                        <IconCheck />
                        <span className="grow">{res.memory_notice}</span>
                        <button type="button" className="btn btn-ghost" data-testid="memory-notice-view" onClick={openMemory}>查看</button>
                      </div>
                    )}
                    {(res.project_conflicts ?? []).map(c => {
                      const done = conflictDone[conflictKey(m.id, c)]
                      const can = !!m.live && lastAsst?.id === m.id && !!winProjectId
                      return done ? (
                        <div className="mnote blue" key={c.field} data-testid="conflict-done" data-state={done.kind}><IconCheck /><span>{done.text}</span></div>
                      ) : (
                        <div className="conflict" key={c.field} data-testid="project-conflict" data-field={c.field}>
                          <span className="grow">本轮按你这次说的<strong> {c.field} {fieldValue(c.field, c.turn_value)} </strong>回答（项目信息里是 {fieldValue(c.field, c.project_value)}）。</span>
                          {can && (
                            <>
                              <button type="button" className="btn conflict-btn" disabled={conflictBusy} data-testid="conflict-update"
                                onClick={() => updateProject(m, c)}>把项目信息改为 {fieldValue(c.field, c.turn_value)}</button>
                              <button type="button" className="btn btn-ghost conflict-ghost" disabled={conflictBusy} data-testid="conflict-once" onClick={() => keepProject(m, c)}>只用于本轮</button>
                            </>
                          )}
                          {can && conflictErr && lastAsst?.id === m.id && <span className="pd-err" role="alert" data-testid="conflict-error" style={{ flexBasis: '100%' }}>{conflictErr}</span>}
                        </div>
                      )
                    })}
                    {res.lead && <div className="lead" data-testid="lead">{res.lead}</div>}
                    <AnswerView res={res} activeCite={activeMsg === m.id ? activeCite : null} onCite={cid => onCite(m.id, cid)}
                      onAsk={send} onShowStandards={() => setStdOpen(true)} compactRefs={compactRefs}
                      canConfirm={!busy && lastAsst?.id === m.id && !noQuota} onConfirmDrawing={() => send('确认')} onOpenDrawing={openDrawing} />
                    {res.scope && res.scope.personal_docs > 0 && libInfo && (
                      <div className="scope-note small muted" data-testid="scope-note" data-scope={res.scope.scope}>
                        检索范围：{libInfo.texts.scope_labels[res.scope.scope]}（个人文件 {res.scope.personal_docs} 本）
                      </div>
                    )}
                    <FeedbackBar sessionId={res.session_id || sid} turnId={res.turn_id} answer={copyTextOf(res)} fb={m.fb}
                      onChange={fb => {
                        setMsgs(ms => ms.map(x => (x.id === m.id ? { ...x, fb } : x)))
                        updateChatSessionFeedback(res.session_id || sidRef.current, res.turn_id, fb)
                      }} />
                  </div>
                )
              })}
              {hasAnswers && !busy && (
                <ResolutionLine value={resolution} error={resError} onPick={pickResolution} />
              )}
            </div>
          </div>

          {!mobile && refCard}

          <div className="composer-wrap">
            <div className="composer-inner">
              {quotaBanner}
              {scopeRow}
              {libraryMissing && <LibraryNotice />}
              <KeyNotice />
              <div className={'composer cmp' + (chatFile ? ' has-file' : '')} data-testid="composer">
                {chatFile && (
                  <span className="nw-chip" data-testid="chat-file">
                    <IconUpload size={14} />
                    <span className="nw-chip-name" data-testid="chat-file-name">{chatFile.name}</span>
                    <button type="button" aria-label="移除图纸" data-testid="chat-file-remove" onClick={() => setChatFile(null)}>×</button>
                  </span>
                )}
                <div className="cmp-row">
                  <button type="button" className="btn btn-secondary nw-btn" data-testid="chat-attach" title="上传图纸后按回车，本窗口变为图纸自查窗口" disabled={busy || loading}
                    onClick={() => chatPick.current?.click()}><IconUpload size={15} />上传图纸</button>
                  <input ref={chatPick} type="file" accept=".dwg" hidden data-testid="chat-file-input" onChange={e => { chooseChatFile(e.target.files?.[0]); e.target.value = '' }} />
                  <textarea ref={area} rows={1} value={input} disabled={(noQuota || libraryBlocked) && !chatFile} maxLength={500} data-testid="input" aria-label="输入问题"
                    placeholder={chatFile ? '按回车开始图纸自查，本窗口将变为图纸自查窗口' : noQuota ? '今天的提问次数已用完' : awaitingClarify ? '补充说明……' : '继续追问……'}
                    onChange={e => { setInput(e.target.value); grow(e.target) }} onKeyDown={onKey} />
                  <button className="btn btn-primary btn-icon" aria-label="发送" data-testid="send" disabled={chatFile ? busy || loading : !input.trim() || busy || noQuota || libraryBlocked || keysMissing || loading}
                    onClick={() => { submitChat(); if (area.current) area.current.style.height = 'auto' }}><IconSend /></button>
                </div>
              </div>
              {chatFileErr && <div className="a-error" role="alert" data-testid="chat-file-error">{chatFileErr}</div>}
              <div className="composer-note" data-testid="composer-note">AI 可能会犯错，结果仅供参考，请以规范原文为准。
                <span data-testid="quota-left"> · {me.remaining === null ? '问答不限次数' : `今日还可提问 ${Math.max(0, me.remaining)} 条`}</span></div>
            </div>
          </div>
        </div>
  )

  const newWindowCol = (
    <div className="chat-col">
      <NewWindow projects={projectsList} projectId={pickedProject} standardsCount={standardsCount} loading={loading}
        quotaText={me.remaining === null ? '问答不限次数' : `今日还可提问 ${Math.max(0, me.remaining)} 条`}
        inputLocked={noQuota || libraryBlocked} disabledText={noQuota || keysMissing || libraryBlocked} disabledReason={libraryBlocked ? '请先生成规范库或选择可用的个人库' : noQuota ? '今天的提问次数已用完' : '请先在设置中填写 API Key'} busy={busy}
        extras={<>{quotaBanner}{scopeRow}{libraryMissing && <LibraryNotice />}<KeyNotice /></>}
        onProject={setPickedProject} onSend={t => { void send(t) }} onStartDrawing={startDrawing} onStandards={() => setStdOpen(true)} />
    </div>
  )

  const projectCol = inProject ? (
    <div className="chat-col" data-testid="project-col">
      <ProjectHome projectId={route.id} me={{ uid: me.uid, username: me.username }} sidebarProject={projectsList.find(p => p.id === route.id) ?? null} memRev={memRev + demoResetRev}
        onOpenEvents={() => go(eventsHash(route.id))} onResetDemo={resetDemoDlg} onProjectChanged={refreshSidebar} onLeft={() => newWindow()}
        quotaText={me.remaining === null ? '问答不限次数' : `今日还可提问 ${Math.max(0, me.remaining)} 条`}
        loading={loading} inputLocked={noQuota || libraryBlocked} disabledText={noQuota || keysMissing || libraryBlocked} disabledReason={libraryBlocked ? '请先生成规范库或选择可用的个人库' : noQuota ? '今天的提问次数已用完' : '请先在设置中填写 API Key'} busy={busy}
        extras={<>{quotaBanner}{libraryMissing && scopeRow}{libraryMissing && <LibraryNotice />}<KeyNotice /></>}
        onSend={sendInProject} onStartDrawing={startDrawing} onOpenWindow={w => { void openWindow(w) }} onOpenDrawing={openDrawing}
        onOpenMemory={p => setMemDlg({ kind: 'project', id: p.id, name: p.name, windows: p.windows })}
        onGone={() => { go(CHAT_HASH); refreshSidebar() }} onUnauthorized={onUnauthorized} />
    </div>
  ) : null

  const eventsCol = route.kind === 'events' ? (
    <div className="chat-col" data-testid="events-col">
      <ProjectEvents projectId={route.id} onBack={() => openProject(route.id)} onOpenWindow={sid => { void openWindow({ id: sid, kind: 'drawing', title: '', updated_at: 0, info_mismatch: false }) }}
        onGone={() => { go(CHAT_HASH); refreshSidebar() }} onUnauthorized={onUnauthorized} />
    </div>
  ) : null

  // 阶段 3 确认页顶栏的返回：图纸窗口在项目里（左栏可查到）或从项目首页打开 → "返回项目"，否则"返回首页"
  useEffect(() => {
    const chatKey = 'chat:' + sid
    const drawingKey = activeDrawingId ? 'drawing:' + activeDrawingId : null
    activateWindow(chatKey, !awayFromChat)
    if (drawingKey) activateWindow(drawingKey, true)
    return () => { activateWindow(chatKey, false); if (drawingKey) activateWindow(drawingKey, false) }
  }, [sid, awayFromChat, activeDrawingId])
  useEffect(() => {
    const timer = setInterval(() => {
      if (awayFromChatRef.current && expiredChat.current !== sidRef.current && windowExpired('chat:' + sidRef.current)) {
        expiredChat.current = sidRef.current
        msgsRef.current = []; resolutionRef.current = null
        setMsgs([]); setProject({}); setResolutionState(null)
      }
      setKeptDrawings(old => {
        const keep = old.filter(x => x.id === activeDrawingId || !windowExpired('drawing:' + x.id))
        const idle = keep.filter(x => x.id !== activeDrawingId && !windowBusy('drawing:' + x.id))
        while (keep.length > 3 && idle.length) {
          const victim = idle.shift()!
          keep.splice(keep.indexOf(victim), 1)
        }
        for (const x of old) if (windowExpired('drawing:' + x.id)) clearDrawingCache(x.id)
        return keep.length === old.length ? old : keep
      })
    }, 1000)
    return () => clearInterval(timer)
  }, [activeDrawingId])
  useEffect(() => {
    if (!awayFromChat && expiredChat.current === sid) doOpenSession(sid)
  }, [awayFromChat, sid, doOpenSession])
  const sidebarWinMap = useMemo(() => {
    const m = new Map<string, SidebarWindow>()
    if (!sidebar) return m
    for (const w of sidebar.windows) m.set(w.id, w)
    for (const pr of sidebar.projects) for (const w of pr.windows) m.set(w.id, w)
    return m
  }, [sidebar])

  const retainedCols = keptDrawings.map(entry => {
    const win = entry.win ?? taskWindows.current.get(entry.id)
    const project = sidebar?.projects.find(p => p.windows.some(w => w.id === win))
    const backProject = sidebar?.projects.find(p => p.id === entry.project)
    const winObj = win ? sidebarWinMap.get(win) : undefined
    const windowName = winObj?.custom ? winObj.title : undefined
    const active = entry.id === activeDrawingId
    return <RetainedDrawing key={entry.id} active={active} host={drawingHost}>
      <div className="chat-col" data-testid="drawing-col">
        <DrawingPane taskId={entry.id} sessionId={win ?? null} windowName={windowName} me={me} mobile={mobile}
          back={backProject ? { label: '‹ 返回项目', onBack: () => openProject(backProject.id) } : { label: '‹ 返回首页', onBack: () => newWindow() }}
          shared={!!project?.shared} projectOwner={!project?.shared || project.role === 'owner'}
          drawingProjectId={project?.id ?? backProject?.id ?? null}
          focusTarget={focusTarget?.taskId === entry.id ? focusTarget : null} onClearFocus={() => setFocusTarget(null)}
          onStarted={drawingStarted} onUnauthorized={onUnauthorized} onNewCheck={openDrawingPage}
          onSeen={t => {
            const targetWin = win ?? taskWindows.current.get(entry.id)
            if (targetWin) {
              const latestId = t.latest_revision_task_id || t.task_id
              setSessionDrawingTask(targetWin, latestId)
              taskWindows.current.set(latestId, targetWin)
            }
          }}
          onQuota={onQuota} onSessionsChanged={refreshSidebar} />
      </div>
    </RetainedDrawing>
  })
  const drawingCol = (
    <div className="chat-col" data-testid="drawing-col">
      <DrawingPane taskId={route.kind === 'drawing' ? route.taskId : null} me={me} mobile={mobile} back={drawingBack} shared={drawingShared} projectOwner={drawingOwner}
        drawingProjectId={drawingProjectId} focusTarget={focusTarget} onClearFocus={() => setFocusTarget(null)}
        initialFile={drawingSeed?.file ?? null} projectId={drawingSeed?.projectId ?? null} ensureSession={ensureDrawingSession}
        onStarted={drawingStarted}
        onUnauthorized={onUnauthorized} onNewCheck={openDrawingPage} onSeen={() => {}} onQuota={onQuota} onSessionsChanged={refreshSidebar} />
    </div>
  )

  const libraryCol = (
    <div className="chat-col" data-testid="library-col">
      <LibraryPane docId={route.kind === 'library' ? route.docId : null} info={libInfo} refreshInfo={refreshLibInfo}
        onOpenDoc={id => go(libraryHash(id))} onBackToList={() => go(LIBRARY_HASH)} onUnauthorized={onUnauthorized} />
    </div>
  )

  const rulesCol = (
    <div className="chat-col" data-testid="my-rules-col">
      <MyRulesPane ruleId={route.kind === 'rules' ? route.ruleId : null} onSelectRule={id => go(id ? rulesHash(id) : RULES_HASH)}
        onLocateOnDrawing={locateOnDrawing} onUnauthorized={onUnauthorized} />
    </div>
  )

  // ---------- 左栏 ----------
  const navActive: NavKey = inLibrary ? 'library' : inRules ? 'rules' : isNewWindow ? 'new' : 'none'
  const currentProject = route.kind === 'project' || route.kind === 'events' ? route.id : null
  const currentWin = inDrawing
    ? (drawingWin ?? (activeDrawingId ? taskWindows.current.get(activeDrawingId) ?? null : null))
    : route.kind === 'chat' && (msgs.length > 0 || loading) ? sid : null
  const sbProps = {
    data: sidebar, currentWin, currentProject, active: navActive, username: me.username, local, libraryCount: libInfo?.used,
    onNewWindow: () => newWindow(), onNewProject: newProjectDlg,
    onLibrary: openLibraryPage, onRules: openRulesPage, onAccount: () => { setDrawer(false); go(ACCOUNT_HASH) }, onSettings: () => { setDrawer(false); go(SETTINGS_HASH) },
    onOpenWindow: (w: SidebarWindow) => { void openWindow(w) }, onOpenProject: (p: SidebarProject) => openProject(p.id),
    onEditProject: editProjectDlg, onResetDemo: resetDemoDlg, onDeleteProject: deleteProjectDlg,
    onMove: (w: SidebarWindow, p: SidebarProject) => { void doMove(w, { id: p.id, name: p.name }) },
    onNewProjectAndMove: (w: SidebarWindow) => setDlg({ kind: 'project', moveWin: w }),
    onRenameWindow: handleRenameWindow,
    onDeleteWindow: (w: SidebarWindow) => setDlg({ kind: 'delWindow', w, error: '', busy: false }),
  }

  return (
    <ViewerContext.Provider value={{ uid: me.uid, username: me.username }}>
    <LibTextsContext.Provider value={libInfo?.texts ?? null}>
    {retainedCols}
    {inAccount || inSettings ? <>{inAccount ? <AccountPage me={me} onLogout={onLogout} {...accountManage} /> : <LocalSettingsPage {...accountManage} />}{dialogs}</> : <Shell testId={inDrawing ? 'drawing-page' : inLibrary ? 'library-shell' : inRules ? 'my-rules-shell' : 'chat-page'}
      sidebar={mobile ? null : sbOpen
        ? <Sidebar {...sbProps} onToggle={() => setSbOpen(() => false)} />
        : <SidebarRail active={navActive} username={me.username} local={local} onToggle={() => setSbOpen(() => true)} onNewWindow={() => newWindow()}
            onLibrary={openLibraryPage} onRules={openRulesPage} onAccount={sbProps.onAccount} onSettings={sbProps.onSettings} />}
      mobileBar={mobile ? { onOpen: () => setDrawer(true), extra: mobileChip } : null}
      center={<><div ref={drawingHost} style={{ display: 'contents' }} />{inEvents ? eventsCol : inProject ? projectCol : inDrawing ? activeDrawingId ? null : drawingCol : inLibrary ? libraryCol : inRules ? rulesCol : isNewWindow ? newWindowCol : chatCol}</>}
      overlays={
        <>
          {mobile && drawer && (
            <>
              <div className="sheet-backdrop" data-testid="drawer-backdrop" onClick={() => setDrawer(false)} />
              <div className="drawer sb-drawer" role="dialog" aria-label="左栏" data-testid="history-drawer">
                <Sidebar {...sbProps} drawer onToggle={() => setDrawer(false)} />
              </div>
            </>
          )}

          {mobile && sheet && !awayFromChat && (() => {
            const c = srcCites.find(x => x.citation_id === activeCite)
            return c ? (
              <>
                <div className="sheet-backdrop" data-testid="sheet-backdrop" onClick={() => setSheet(false)} />
                <div className="sheet" role="dialog" aria-label="引用原文" data-testid="cite-sheet">
                  <div className="grab" />
                  <div className="sh"><h3>引用原文</h3><button className="btn btn-secondary btn-quiet" data-testid="sheet-close" onClick={() => setSheet(false)}>关闭</button></div>
                  <CitationCard c={c} usedBy={usedBy(c.citation_id)} mixed={mixedCites} />
                </div>
              </>
            ) : null
          })()}
          {stdOpen && <StandardsDialog onClose={() => setStdOpen(false)} />}
          {dialogs}
        </>
      }
    />}
    </LibTextsContext.Provider>
    </ViewerContext.Provider>
  )
}
