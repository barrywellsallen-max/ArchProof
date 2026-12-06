import { useContext } from 'react'
import { RetainedActive } from './Retained'
import { useWindowWork, windowBusy, drawingHistory } from '../../keepAlive'
import { WindowLoading } from '../WindowLoading'
import { clearDrawingCache } from './cache'
// 某次图纸检查（#/drawing/{task_id}）：轮询进度 → 完成后显示结果；失败、超时、已过期、任务不存在各给出接口提供的说明。
// 刷新页面后按 task_id 重新读取，回到原处。
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { ApiError, getDrawingTask, skipDrawingConfirm } from '../../api'
import { CHAT_HASH, drawingHash, go } from '../../route'
import type { DrawingFocusTarget, DrawingTask, Me, Quota } from '../../types'
import { StepTrack } from '../Progress'
import { DrawingConfirmPage } from './confirm/ConfirmPage'
import { ConditionCard, ReadyCard } from './confirm/WaitingCards'
import { isActive, pollDelay } from './common'
import { FileName } from './FileName'
import { DrawingResultView } from './Result'
import { RulesEntry } from './RulesEntry'

export const EXPLAIN_GENERATING = '生成中'
/** 说明生成中时重读结果的间隔：3 秒（端到端测试的 __JZ_POLL_MS 优先） */
const explainPollMs = () => (window as unknown as { __JZ_POLL_MS?: number }).__JZ_POLL_MS || 3000

type Phase = { kind: 'loading' } | { kind: 'task'; task: DrawingTask } | { kind: 'error'; message: string; notFound: boolean }

function Notice({ title, tag, text, onNewCheck, testId }: { title: string; tag: string; text: string; onNewCheck: () => void; testId: string }) {
  return (
    <div className="page-body" data-testid={testId}>
      <div className="page-inner" style={{ maxWidth: 760 }}>
        <div className="box" role="alert">
          <div className="title-row"><h4>{title}</h4><span className="tag tag-grey">{tag}</span></div>
          <div style={{ fontSize: 15, lineHeight: 1.85 }} data-testid="task-notice-text">{text}</div>
          <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} data-testid="new-check" onClick={onNewCheck}>重新上传</button>
        </div>
      </div>
    </div>
  )
}

/** 等待页（前端打磨 11/08）：与规范检索的等待样式统一——分步骤圆点 + 连线（读图 → 识别房间与疏散 → 规则判定 → 生成批注），
 *  当前步骤高亮、其余"等待"，下方一行"一次检查通常需要 N 秒"与已用时。步骤、状态与 N 都来自接口 progress 字段，前端不推算；
 *  通俗说明已改为后台补出，不作为等待步骤。旧后端没有 progress 时只显示阶段文字。 */
function Waiting({ task, startedAt, ready, windowName }: { task: DrawingTask; startedAt: number; ready?: ReactNode; windowName?: string }) {
  const pg = task.progress
  const queued = task.status === 'queued'
  // 阶段 3（画板 Ⓐ）：五步（读图 → 识别功能格局 → 等你确认 → 规则判定 → 生成说明）优先；旧后端没有时退回原四步。"等你确认"为当前步时状态文字写"等你确认"
  const s3 = pg?.stage3_steps ?? task.stage3_steps
  const steps = (s3 ?? pg?.steps)?.map(s => (s.key === 'confirm' && s.status === 'now' ? { ...s, stateText: '等你确认' } : s))
  return (
    <div className="page-body" data-testid="drawing-progress" data-status={task.status} data-confirm={ready ? 'pending' : undefined}>
      <div className="page-inner" style={{ maxWidth: 760 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <h1 className="page-title" style={{ fontSize: 28 }} data-testid="progress-file" title={windowName ? `原文件：${task.file_name}` : undefined}>
            {windowName ? windowName : <FileName name={task.file_name} />}
          </h1><RulesEntry />
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} role="status" aria-live="polite">
          {queued && <div className="queue-note" data-testid="progress-queued">排队中：前面的图纸检查完成后开始，请稍候</div>}
          {s3 && <ConditionCard task={task} />}
          {steps
            ? <StepTrack steps={steps} note={pg ? `一次检查通常需要 ${pg.typical_seconds} 秒，请稍候` : ''} startedAt={startedAt} elapsedSeconds={pg ? undefined : Math.round(task.seconds ?? 0)} doneMark={!!s3} />
            : <div className="progress"><div className="prog-row"><span style={{ fontSize: 17 }} data-testid="progress-stage">{task.stage}</span></div>
                <div className="indeterminate" aria-hidden="true"><span /></div></div>}
          {ready}
        </div>
      </div>
    </div>
  )
}

export function DrawingTaskView({ taskId, sessionId, windowName, me, back, shared, projectOwner, drawingProjectId, focusTarget, onClearFocus, onUnauthorized, onNewCheck, onSeen, onQuota, onSessionsChanged }: {
  taskId: string
  sessionId?: string | null
  windowName?: string
  me: Me
  mobile?: boolean
  /** 确认页与结果页顶栏的返回：项目里的窗口"‹ 返回项目"，否则"‹ 返回首页"（阶段 3 任务 ②、③） */
  back?: { label: string; onBack: () => void }
  /** 阶段 5：这份图纸的窗口在有其他成员的项目里（评论显示作者）；不确定时不传 */
  shared?: boolean
  projectOwner?: boolean
  /** 阶段 7：所在项目 id（用于结果页判断项目勾选的我的规则是否变化） */
  drawingProjectId?: string | null
  focusTarget?: DrawingFocusTarget | null
  onClearFocus?: () => void
  onUnauthorized: () => void
  onNewCheck: () => void
  /** 读到任务（含状态变化）时通知外框刷新历史记录 */
  onSeen: (task: DrawingTask) => void
  onQuota: (q: Quota) => void
  onSessionsChanged: () => void
}) {
  const [phase, setPhase] = useState<Phase>({ kind: 'loading' })
  const active = useContext(RetainedActive)
  const root = useRef<HTMLDivElement>(null)
  const [newer, setNewer] = useState<DrawingTask | null>(null)
  const phaseRef = useRef(phase)
  phaseRef.current = phase
  const sharedBefore = useRef(shared)
  useEffect(() => { if (sharedBefore.current !== shared) { clearDrawingCache(taskId); sharedBefore.current = shared } }, [shared, taskId])
  const [switching, setSwitching] = useState(false)
  const [confirming, setConfirming] = useState(false)       // 阶段 3：已进入确认页（再次打开待确认的任务回到等待页的"识别完成"卡片）
  const [editing, setEditing] = useState(false)               // 阶段 3 任务 ③：结果页"回到功能格局修改"（确认页的修改模式，返回时回到结果页）
  const editingRef = useRef(false)
  editingRef.current = confirming || editing
  const [readyBusy, setReadyBusy] = useState(false)
  const [readyErr, setReadyErr] = useState('')
  const startedAt = useRef(Date.now())
  const lastStatus = useRef('')
  const latestSeen = useRef<number | undefined>(undefined)
  const seen = useRef(onSeen)
  seen.current = onSeen
  // 确认页沿用既有的离页保存草稿、再次点击“识别完成”进入流程。
  // 结果画布保留；编辑页切走后关闭，避免旧基准草稿因实例常驻而跳过恢复检查。
  useEffect(() => () => { setConfirming(false); setEditing(false) }, [])
  useEffect(() => {
    if (!active && !windowBusy('drawing:' + taskId)) { setConfirming(false); setEditing(false) }
  }, [active, taskId])

  // 轮询：前 30 秒每 2 秒一次，之后每 5 秒一次；status 不是 queued / running 时停止
  useEffect(() => {
    let alive = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const t0 = Date.now()
    startedAt.current = t0
    const tick = async () => {
      try {
        let t = await getDrawingTask(taskId)
        const before = phaseRef.current
        if (active && !drawingHistory(taskId) && before.kind === 'task' && t.latest_revision_task_id && t.latest_revision_task_id !== taskId && before.task.latest_revision_task_id !== t.latest_revision_task_id) t = await getDrawingTask(t.latest_revision_task_id)
        if (!alive) return
        if (t.files_expired || t.status === 'expired' || (latestSeen.current !== undefined && latestSeen.current !== t.latest_version)) clearDrawingCache(taskId)
        latestSeen.current = t.latest_version
        const prev = phaseRef.current
        const changed = prev.kind === 'task' && (prev.task.task_id !== t.task_id || prev.task.latest_version !== t.latest_version || prev.task.latest_revision_task_id !== t.latest_revision_task_id)
        const editingNow = root.current?.querySelector('input:focus,textarea:focus,[role="dialog"],[data-testid="anno-popup"]')
        if (changed && (editingNow || editingRef.current)) setNewer(t)
        else if (t.task_id !== taskId) { go(drawingHash(t.task_id)); return }
        else setPhase({ kind: 'task', task: t })
        if (lastStatus.current !== t.status) { lastStatus.current = t.status; seen.current(t) }      // 只在状态变化时通知外框
        if (isActive(t.status)) timer = setTimeout(tick, pollDelay(Date.now() - t0))
      } catch (e) {
        if (!alive) return
        if (e instanceof ApiError) {
          if (e.status === 401) { onUnauthorized(); return }
          if (e.status === 404) onSessionsChanged()
          setPhase({ kind: 'error', message: e.message, notFound: e.status === 404 })
        } else {
          // 网络抖动：保持当前画面，继续轮询
          timer = setTimeout(tick, pollDelay(Date.now() - t0))
        }
      }
    }
    if (active || (phaseRef.current.kind === 'task' && isActive(phaseRef.current.task.status))) tick()
    return () => { alive = false; if (timer) clearTimeout(timer) }
  }, [taskId, onUnauthorized, active])

  // 通俗说明后台补出（V0.4.1）：结果已显示、说明仍在生成时，每 3 秒重读当前显示的版本，完成后第二行自动替换
  const shown = phase.kind === 'task' ? phase.task : null
  const explainPending = shown?.status === 'done' && shown.result?.explain?.status === EXPLAIN_GENERATING
  const shownVersion = shown?.version
  useWindowWork('drawing:' + taskId, !!shown && (isActive(shown.status) || !!explainPending))
  useEffect(() => {
    if (!explainPending) return
    let alive = true
    const timer = setTimeout(async () => {
      try {
        const t = await getDrawingTask(taskId, shownVersion)
        if (alive) setPhase(p => (p.kind === 'task' && p.task.version === shownVersion ? { kind: 'task', task: t } : p))
      } catch (e) {
        if (alive && e instanceof ApiError && e.status === 401) onUnauthorized()
      }
    }, explainPollMs())
    return () => { alive = false; clearTimeout(timer) }
  }, [explainPending, shown, shownVersion, taskId, onUnauthorized])

  const pickVersion = useCallback(async (v: number) => {
    setSwitching(true)
    try {
      const t = await getDrawingTask(taskId, v)
      setPhase({ kind: 'task', task: t })
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onUnauthorized()
    } finally { setSwitching(false) }
  }, [taskId, onUnauthorized])

  // 重新检查完成（建筑信息表单，或图纸助手里确认后的重新检查）：结果切到新版本
  const rechecked = useCallback((t: DrawingTask) => {
    setPhase({ kind: 'task', task: t })
    seen.current(t)
  }, [])
  const refreshLatest = useCallback(async () => {
    try { rechecked(await getDrawingTask(taskId)) } catch (e) { if (e instanceof ApiError && e.status === 401) onUnauthorized() }
  }, [taskId, onUnauthorized, rechecked])

  // 阶段 5：确认页上冲突后"刷新查看对方的修改"：页面改用最新一版的任务；第一次确认时对方已经确认过（不再是待确认）→ 改用"修改功能格局"模式，确认页与未提交的修改都保留
  const confirmRefreshed = useCallback((nt: DrawingTask) => {
    rechecked(nt)
    if (nt.confirm?.status !== 'pending') { setConfirming(false); setEditing(true) }
  }, [rechecked])

  // 阶段 3：确认状态为待确认时跳过确认；其余状态（跳过、已确认、旧任务）直接进结果页
  const skipReady = async () => {
    setReadyBusy(true); setReadyErr('')
    try {
      await skipDrawingConfirm(taskId)
      await refreshLatest()
      onSessionsChanged()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onUnauthorized()
      else setReadyErr(e instanceof ApiError ? e.message : '操作失败，请稍后重试')
    } finally { setReadyBusy(false) }
  }

  if (phase.kind === 'loading') {
    return <div className="page-body" style={{ position: 'relative' }}><WindowLoading /></div>
  }
  if (phase.kind === 'error') {
    return <Notice testId="drawing-task-error" title="没有找到这份检查" tag={phase.notFound ? '任务不存在' : '读取失败'} text={phase.message} onNewCheck={onNewCheck} />
  }
  const t = phase.task
  if (isActive(t.status)) return <Waiting task={t} startedAt={startedAt.current} windowName={windowName} />
  if (t.status === 'expired') {
    return <Notice testId="drawing-expired" title={t.file_name || '图纸检查'} tag="已过期" text={t.detail || ''} onNewCheck={onNewCheck} />
  }
  if (t.status === 'failed' || t.status === 'timeout') {
    return <Notice testId="drawing-failed" title={t.file_name || '图纸检查'} tag={t.status === 'timeout' ? '处理超时' : '处理失败'} text={t.error || ''} onNewCheck={onNewCheck} />
  }
  if (!t.result) {
    return <Notice testId="drawing-failed" title={t.file_name || '图纸检查'} tag="暂无结果" text={t.detail || t.error || ''} onNewCheck={onNewCheck} />
  }
  if (t.confirm?.status === 'pending' && !t.files_expired) {
    if (confirming) {
      return <DrawingConfirmPage task={t} windowName={windowName} backLabel={back?.label ?? '‹ 返回首页'} onBack={back?.onBack ?? (() => go(CHAT_HASH))} onUnauthorized={onUnauthorized}
        onTaskRefreshed={confirmRefreshed}
        onSkipped={() => { setConfirming(false); void refreshLatest().then(onSessionsChanged) }}
        onSubmitted={nt => { setConfirming(false); rechecked(nt); onSessionsChanged() }} />
    }
    return <Waiting task={t} startedAt={startedAt.current} windowName={windowName} ready={<ReadyCard confirm={t.confirm} busy={readyBusy} error={readyErr} onConfirm={() => setConfirming(true)} onSkip={() => void skipReady()} />} />
  }
  const backBar = back ?? { label: '‹ 返回首页', onBack: () => go(CHAT_HASH) }
  // 阶段 3 任务 ③：结果页"回到功能格局修改"——带上这一版现有的确认进确认页，提交后回到结果页显示新版本（图纸助手对话框随方案第 1.4 节去掉；任务 ④：在图上评论标注 / 画笔标注，Agent 在评论下回复）
  if (editing && !t.files_expired) {
    return <DrawingConfirmPage task={t} windowName={windowName} mode="again" backLabel="‹ 返回审查结果" onBack={() => setEditing(false)} onUnauthorized={onUnauthorized}
      onTaskRefreshed={confirmRefreshed} onSkipped={() => setEditing(false)} onSubmitted={nt => { setEditing(false); rechecked(nt); onSessionsChanged() }} />
  }
  return (
    <div ref={root} className="drawing-split" data-testid="drawing-split">
      {newer && <button className="btn" style={{ position: 'absolute', top: 8, left: '40%', zIndex: 30 }} onClick={() => { if (newer.task_id !== taskId) go(drawingHash(newer.task_id)); else setPhase({ kind: 'task', task: newer }); setNewer(null) }}>已有新版本，点此更新</button>}
      <DrawingResultView task={t} windowName={windowName} switching={switching} onPickVersion={pickVersion} onRechecked={rechecked} onUnauthorized={onUnauthorized} back={backBar} onEditLayout={() => setEditing(true)} onRefresh={() => refreshLatest()}
        drawingProjectId={drawingProjectId} focusTarget={focusTarget} onClearFocus={onClearFocus}
        comments={{ me, sessionId, onQuota, onSessionsChanged, onRefresh: () => void refreshLatest(), shared, projectOwner }} />
    </div>
  )
}
