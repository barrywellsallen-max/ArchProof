// 项目首页（阶段 2 任务 ⑤，画板 Project.dc.html，路由 #/project/{id}）：
// 标题与说明 → "在本项目中新开窗口"输入框（项目固定为本项目，"上传图纸"同样可用）→ 窗口列表；右上角悬浮卡片"项目概览"（项目信息 / 项目记忆 / 图纸，可折叠、整卡可收起）。
// 数据来自 GET /api/projects/{id}；图纸段的问题 / 建议 / 需核对数来自对应检查任务（取不到时只显示文件名与版本）。
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { ApiError, getDrawingRules, getDrawingTask, getMembers, getProject, listProjectCheckRules, patchProject, staleOf } from '../api'
import { Avatar, StaleDialog } from '../collab'
import { FloatCard, FloatSection } from '../components/FloatCard'
import { displayedIssueCounts } from '../components/drawing/common'
import { IconWinDrawing, IconWinQa } from '../components/Icons'
import { MembersDialog } from '../components/MembersDialog'
import { RefreshButton } from '../components/RefreshButton'
import { fmtMDHM } from '../format'
import { useLocalMode } from '../localMode'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../panelCache'
import { PROJECT_FIELDS, type CheckRule, type DrawingRules, type IssueCounts, type Member, type ProjectDetail, type SidebarProject, type SidebarWindow } from '../types'
import { ProjectGrid } from '../components/ProjectPanel'
import { NwBox } from './NewWindow'

type Fold = { info: boolean; mem: boolean; dwg: boolean; members: boolean }

export function ProjectHome({ projectId, me, sidebarProject, memRev, quotaText, loading, inputLocked, disabledText, disabledReason, busy, extras, onSend, onStartDrawing, onOpenWindow, onOpenDrawing, onOpenMemory, onOpenEvents, onResetDemo, onProjectChanged, onLeft, onGone, onUnauthorized }: {
  projectId: string
  /** 当前登录的人（成员一栏里认出"你"、单成员项目只显示所有者自己） */
  me: { uid: string; username: string | null }
  /** 左栏里的这个项目（窗口列表以它为准：已按"图纸助手对话不单列"过滤；没有时用接口返回的窗口） */
  sidebarProject: SidebarProject | null
  /** 记忆弹窗里增删改后加一，用来重新读取项目概览里的记忆 */
  memRev: number
  quotaText: string
  loading: boolean
  inputLocked: boolean
  disabledText: boolean
  disabledReason?: string
  busy: boolean
  extras?: ReactNode
  onSend: (text: string, projectId: string) => void
  onStartDrawing: (file: File, projectId: string | null) => void
  onOpenWindow: (w: SidebarWindow) => void
  onOpenDrawing: (taskId: string) => void
  onOpenMemory: (p: { id: string; name: string; windows: { qa: number; drawing: number } }) => void
  /** 阶段 5：操作记录页 */
  onOpenEvents: () => void
  /** 示例项目：打开重置示例确认框 */
  onResetDemo: (p: { id: string; name: string }) => void
  /** 阶段 5：添加 / 移除成员后刷新左栏 */
  onProjectChanged: () => void
  /** 阶段 5：成员退出项目后（回到新窗口页并刷新左栏） */
  onLeft: () => void
  /** 项目不存在或已删除（404） */
  onGone: () => void
  onUnauthorized: () => void
}) {
  const [stale, setStale] = useState<{ by: string; message: string } | null>(null)
  const [refreshBusy, setRefreshBusy] = useState(false)
  const [pageRefreshing, setPageRefreshing] = useState(false)
  const [memRefreshing, setMemRefreshing] = useState(false)
  const [memErr, setMemErr] = useState('')
  const [infoRevision, setInfoRevision] = useState(0)
  const [detail, setDetail] = useState<ProjectDetail | null>(() => getPanelCache<ProjectDetail>(panelKeys.project(projectId)) ?? null)
  const [rules, setRules] = useState<CheckRule[]>(() => getPanelCache<CheckRule[]>(panelKeys.projectCheckRules(projectId)) ?? [])
  const [drawingRules, setDrawingRules] = useState<DrawingRules | null>(() => getPanelCache<DrawingRules>(panelKeys.drawingRules()) ?? null)
  const [error, setError] = useState('')
  const [open, setOpen] = useState(true)
  const [fold, setFold] = useState<Fold>({ info: true, mem: true, dwg: true, members: true })
  const { local } = useLocalMode()
  const [members, setMembers] = useState<Member[] | null>(() => getPanelCache<Member[]>(panelKeys.members(projectId)) ?? null)
  const [memDlgOpen, setMemDlgOpen] = useState(false)
  const [rev, setRev] = useState(0)
  const [counts, setCounts] = useState<Record<string, IssueCounts | null>>(() => getPanelCache<Record<string, IssueCounts | null>>(panelKeys.projectDrawingCounts(projectId)) ?? {})
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])
  const sbKey = sidebarProject ? `${sidebarProject.updated_at}:${sidebarProject.name}:${sidebarProject.demo ? 1 : 0}:${sidebarProject.windows.map(w => `${w.id}:${w.title}`).join(',')}` : ''

  useEffect(() => {
    let alive = true
    const pk = panelKeys.project(projectId)
    const cached = getPanelCache<ProjectDetail>(pk)
    const hadCache = !!cached
    if (hadCache) setDetail(cached)
    else setDetail(null)
    setError('')
    setMemErr('')
    const tok = getPanelToken(pk)
    getProject(projectId).then(d => {
      if (!alive) return
      const ch = putPanelCache(pk, d, tok)
      if (ch === null) return
      if (ch || !hadCache) setDetail(d)
    }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.status === 404) { onGone(); return }
      if (!hadCache) setError(e instanceof Error ? e.message : '没有读取到项目，请重试')
    })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, memRev, sbKey, rev])

  useEffect(() => {
    let alive = true
    const rk = panelKeys.projectCheckRules(projectId)
    const cached = getPanelCache<CheckRule[]>(rk)
    const hadCache = cached !== undefined
    setRules(hadCache ? cached : [])
    const tok = getPanelToken(rk)
    listProjectCheckRules(projectId).then(d => {
      if (!alive) return
      const ch = putPanelCache(rk, d.rules, tok)
      if (ch === null) return
      if (ch || !hadCache) setRules(d.rules)
    }).catch(e => {
      if (alive && e instanceof ApiError && e.status === 401) onUnauthorized()
    })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, memRev, sbKey, rev])

  // 图纸保留期一行取自 GET /api/drawing/rules（在线默认"图纸文件保留 24 小时，检查结果保留 7 天。"）；
  // 删除开关关闭时不写对应半句，两段都关闭或取不到时不显示；本地版没有保留期功能，不显示。
  useEffect(() => {
    let alive = true
    const dk = panelKeys.drawingRules()
    const cached = getPanelCache<DrawingRules>(dk)
    if (cached) setDrawingRules(cached)
    const tok = getPanelToken(dk)
    getDrawingRules().then(d => {
      if (!alive) return
      const ch = putPanelCache(dk, d, tok)
      if (ch !== null && (ch || !cached)) setDrawingRules(d)
    }).catch(() => { /* 取不到时不显示保留期 */ })
    return () => { alive = false }
  }, [])

  // 阶段 5：项目有其他成员时读成员列表（头像与用户名）；单成员项目不请求，成员一栏只显示自己
  const shared = !!detail?.shared
  useEffect(() => {
    if (local || !shared) { setMembers(null); return }
    let alive = true
    const mk = panelKeys.members(projectId)
    const cached = getPanelCache<Member[]>(mk)
    const hadCache = cached !== undefined
    if (hadCache) setMembers(cached)
    const tok = getPanelToken(mk)
    getMembers(projectId).then(d => {
      if (!alive) return
      const ch = putPanelCache(mk, d.members, tok)
      if (ch === null) return
      if (ch || !hadCache) setMembers(d.members)
    }).catch(e => { if (alive && e instanceof ApiError && e.status === 401) onUnauthorized() })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, shared, detail?.member_count, local])

  // 图纸段的三个数字：来自各系列最新一版的检查结果；取不到（排队中、已过期、接口出错）就只显示文件名与版本
  const dkey = (detail?.drawings ?? []).map(d => `${d.task_id}:${d.status}`).join('|')
  useEffect(() => {
    let alive = true
    const ck = panelKeys.projectDrawingCounts(projectId)
    const cached = getPanelCache<Record<string, IssueCounts | null>>(ck)
    if (cached) setCounts(cached)
    for (const d of (detail?.drawings ?? []).slice(0, 4)) {
      if (d.status !== 'done' || !d.task_id) continue
      getDrawingTask(d.task_id).then(t => {
        if (!alive) return
        setCounts(c => {
          const next = { ...c, [d.task_id]: displayedIssueCounts(t.result) }
          putPanelCache(ck, next)
          return next
        })
      }).catch(() => {})
    }
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dkey, projectId])

  const refreshProjectPage = useCallback(async () => {
    if (pageRefreshing) return
    setPageRefreshing(true); setError(''); setMemErr('')
    try {
      const [d, rResp] = await Promise.all([
        getProject(projectId),
        listProjectCheckRules(projectId).catch(e => {
          if (e instanceof ApiError && e.status === 401) throw e
          return null
        }),
      ])
      if (!aliveRef.current) return
      setPanelCache(panelKeys.project(projectId), d)
      setDetail(d)
      if (rResp) {
        setPanelCache(panelKeys.projectCheckRules(projectId), rResp.rules)
        setRules(rResp.rules)
      }
      if (!local && d.shared) {
        try {
          const mResp = await getMembers(projectId)
          if (aliveRef.current) {
            setPanelCache(panelKeys.members(projectId), mResp.members)
            setMembers(mResp.members)
          }
        } catch (e) {
          if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
        }
      }
      const nextCounts: Record<string, IssueCounts | null> = {}
      await Promise.all((d.drawings ?? []).slice(0, 4).map(async dwg => {
        if (dwg.status !== 'done' || !dwg.task_id) return
        try {
          const t = await getDrawingTask(dwg.task_id)
          nextCounts[dwg.task_id] = displayedIssueCounts(t.result)
        } catch { /* 保留旧数字 */ }
      }))
      if (aliveRef.current && Object.keys(nextCounts).length > 0) {
        setCounts(prev => {
          const merged = { ...prev, ...nextCounts }
          setPanelCache(panelKeys.projectDrawingCounts(projectId), merged)
          return merged
        })
      }
    } catch (e) {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.status === 404) { onGone(); return }
      setError(e instanceof Error ? e.message : '刷新项目失败，请重试')
    } finally {
      if (aliveRef.current) setPageRefreshing(false)
    }
  }, [local, onGone, onUnauthorized, pageRefreshing, projectId])

  const refreshOverviewMemories = useCallback(async () => {
    if (memRefreshing) return
    setMemRefreshing(true); setMemErr('')
    try {
      const [d, rResp] = await Promise.all([
        getProject(projectId),
        listProjectCheckRules(projectId).catch(e => {
          if (e instanceof ApiError && e.status === 401) throw e
          return null
        }),
      ])
      if (!aliveRef.current) return
      setPanelCache(panelKeys.project(projectId), d)
      setDetail(d)
      if (rResp) {
        setPanelCache(panelKeys.projectCheckRules(projectId), rResp.rules)
        setRules(rResp.rules)
      }
    } catch (e) {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setMemErr(e instanceof Error ? e.message : '刷新项目记忆失败，请重试')
    } finally {
      if (aliveRef.current) setMemRefreshing(false)
    }
  }, [memRefreshing, onUnauthorized, projectId])

  const windows: SidebarWindow[] = sidebarProject?.windows ?? detail?.windows ?? []
  const name = detail?.name ?? sidebarProject?.name ?? ''
  const isDemo = !local && !!(detail?.demo ?? sidebarProject?.demo)
  const memTotal = (detail?.memories_total ?? detail?.memories?.length ?? 0) + rules.length
  const overviewMemories = [...(detail?.memories ?? []).map(m => ({ id: m.id, text: m.text, rule: false })), ...rules.map(r => ({ id: r.rule_id, text: r.text, rule: true }))]
  const role: 'owner' | 'member' = detail?.role === 'member' ? 'member' : 'owner'
  const shownMembers: { uid: string; username: string; role: string }[] = shared
    ? (members ?? [])
    : [{ uid: me.uid, username: me.username ?? '', role: 'owner' }]
  const toggle = (k: keyof Fold) => setFold(f => ({ ...f, [k]: !f[k] }))
  const winCounts = { qa: windows.filter(w => w.kind !== 'drawing').length, drawing: windows.filter(w => w.kind === 'drawing').length }
  const retentionText = (() => {
    const r = drawingRules
    if (local || !r || !r.auto_delete) return ''
    const hours = r.retention_hours
    const hoursText = hours >= 48 && hours % 24 === 0 ? `${hours / 24} 天` : `${hours} 小时`
    const parts: string[] = []
    if (r.auto_delete.files && hours > 0) parts.push(`图纸文件保留 ${hoursText}`)
    if (r.auto_delete.results && (r.result_retention_days ?? 0) > 0) parts.push(`检查结果保留 ${r.result_retention_days} 天`)
    return parts.length ? parts.join('，') + '。' : ''
  })()

  return (
    <main className={'ph' + (open ? ' ph-open' : '')} data-testid="project-home" data-pid={projectId}>
      <div className="ph-main">
        <div className="ph-head">
          <span className="small muted">项目{shared && !local && <> · <span className="ph-shared" data-testid="ph-shared">共享</span></>}</span>
          <div className="ph-title-row">
            <h1 data-testid="ph-name">{name || '　'}</h1>
            {isDemo && <span className="sb-demo ph-demo" data-testid="ph-demo">示例</span>}
            <RefreshButton testId="project-refresh" spinning={pageRefreshing} onClick={() => void refreshProjectPage()} />
            {isDemo && (
              <button type="button" className="btn btn-secondary ph-reset-demo" data-testid="ph-reset-demo" onClick={() => onResetDemo({ id: projectId, name })}>
                重置示例
              </button>
            )}
          </div>
          {detail?.description ? <p className="muted" data-testid="ph-desc">{detail.description}</p> : null}
        </div>
        {error && <div className="pd-err" role="alert" data-testid="ph-error">{error}</div>}

        {extras}
        <NwBox projects={sidebarProject ? [sidebarProject] : []} projectId={projectId} fixedProject
          placeholder="在本项目中新开窗口：直接输入规范问题，或上传图纸" sideNote="会带上本项目的信息与记忆" rows={2}
          loading={loading} inputLocked={inputLocked} disabledText={disabledText} disabledReason={disabledReason} busy={busy}
          onSend={t => onSend(t, projectId)} onStartDrawing={onStartDrawing} />
        <p className="small muted ph-quota" data-testid="ph-quota">{quotaText}</p>

        <section>
          <div className="ph-sec-head"><h3>窗口</h3><span className="small muted num" data-testid="ph-win-count">{windows.length} 个</span></div>
          {windows.length === 0
            ? <div className="muted ph-empty" data-testid="ph-win-empty">项目里还没有窗口。在上面的输入框里提问或上传图纸，就会在这里出现。</div>
            : (
              <ul className="ph-wins" data-testid="ph-wins">
                {windows.map(w => (
                  <li key={w.id}>
                    <button type="button" className="ph-win" data-testid="ph-window" data-wid={w.id} data-kind={w.kind} onClick={() => onOpenWindow(w)}>
                      <span className={'tag ' + (w.kind === 'drawing' ? 'ph-tag-dwg' : 'ph-tag-qa')}>
                        {w.kind === 'drawing' ? <IconWinDrawing size={12} /> : <IconWinQa size={12} />}{w.kind === 'drawing' ? '图纸自查' : '规范检索'}
                      </span>
                      <span className="ph-win-title">{w.title || '（空）'}</span>
                      {shared && !local && w.kind !== 'drawing' && <span className="small muted" data-testid="ph-win-private">仅自己可见</span>}
                      {shared && !local && w.kind === 'drawing' && w.uploader?.username && <span className="small muted" data-testid="ph-win-uploader">{w.uploader.username} 上传</span>}
                      <span className="small muted num">{fmtMDHM(w.updated_at)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
        </section>
      </div>

      <FloatCard label="项目概览" open={open} onOpen={() => setOpen(true)} onClose={() => setOpen(false)}
        headExtra={local ? undefined : <button type="button" className="btn btn-ghost small ov-events" data-testid="ov-events" onClick={onOpenEvents}>操作记录</button>}
        testId="overview-card" openTestId="overview-open" closeTestId="overview-close">
        {!local && (
          <FloatSection title={<>成员 <span className="small muted num" data-testid="ov-members-count">{shared ? (members?.length ?? detail?.member_count ?? 0) : 1} 人</span></>} open={fold.members} onToggle={() => toggle('members')} testId="ov-members"
            right={<button type="button" className="btn btn-secondary small ov-members-btn" data-testid="ov-members-manage" onClick={() => setMemDlgOpen(true)}>{role === 'owner' && !isDemo ? '管理成员' : '查看成员'}</button>}>
            <div className="ov-members" data-testid="ov-members-list">
              <span className="av-stack" aria-hidden="true">{shownMembers.map(m => <Avatar key={m.uid} name={m.username} />)}</span>
              <span className="small muted" data-testid="ov-members-names">{shownMembers.map(m => m.username).join('、')}</span>
            </div>
          </FloatSection>
        )}
        <FloatSection title="项目信息" open={fold.info} onToggle={() => toggle('info')} testId="ov-info">
          {detail && <ProjectGrid prefix="ov" revision={infoRevision} project={detail.info} changed={{}} onPatch={async (field, value) => {
            const info = Object.fromEntries(PROJECT_FIELDS.map(f => [f, f === field ? value : detail.info[f] ?? null]))
            try {
              const saved = await patchProject(projectId, { info, base_updated_at: detail.updated_at })
              setDetail(d => {
                const next = d ? { ...d, ...saved } : d
                if (next) setPanelCache(panelKeys.project(projectId), next)
                return next
              })
              onProjectChanged(); return saved.info
            }
            catch (e) { const st = staleOf(e); if (st) setStale(st); throw e }
          }} />}
        </FloatSection>
        <FloatSection title="项目记忆" open={fold.mem} onToggle={() => toggle('mem')} testId="ov-mem"
          right={<span className="panel-head-row"><RefreshButton testId="ov-mem-refresh" spinning={memRefreshing} onClick={() => void refreshOverviewMemories()} /><button type="button" className="btn btn-ghost small" data-testid="ov-mem-manage" onClick={() => onOpenMemory({ id: projectId, name, windows: winCounts })}>管理</button></span>}>
          {memErr && <div className="pd-err" role="alert" data-testid="ov-mem-error">{memErr}</div>}
          {memTotal === 0
            ? <div className="muted small" data-testid="ov-mem-empty">还没有记忆。对话中提到的项目事实、检查范围与回答偏好会自动记入。</div>
            : (
              <ul className="ov-mems">
                {overviewMemories.slice(0, 3).map(m => <li key={`${m.rule}:${m.id}`} data-testid="ov-mem-item">{m.rule && <span className="tag tag-grey mem-tag">核对口径</span>}{m.text}</li>)}
              </ul>
            )}
          {memTotal > 0 && <div className="small muted num" data-testid="ov-mem-more">共 {memTotal} 条</div>}
        </FloatSection>
        <FloatSection title="图纸" open={fold.dwg} onToggle={() => toggle('dwg')} testId="ov-dwg">
          {(detail?.drawings ?? []).length === 0
            ? <div className="muted small" data-testid="ov-dwg-empty">项目里还没有图纸。</div>
            : (
              <>
                {(detail?.drawings ?? []).map(d => {
                  const c = counts[d.task_id]
                  return (
                    <button type="button" className="ov-dwg" key={d.series_id} data-testid="ov-drawing" onClick={() => d.task_id && onOpenDrawing(d.task_id)}>
                      <span className="ov-dwg-name" data-testid="ov-drawing-name">{d.title}</span>
                      <span className="ov-dwg-tags">
                        <span className="small muted">第 {d.revision} 版</span>
                        {d.pending_confirm && <span className="sb-mismatch" data-testid="ov-pending-confirm" title="图纸已识别完成，等你确认功能格局">待确认功能格局</span>}
                        {c && (
                          <>
                            <span className="tag ov-t-fail" data-testid="ov-count-issue">问题 {c.问题}</span>
                            <span className="tag ov-t-warn" data-testid="ov-count-advice">建议 {c.建议}</span>
                            <span className="tag ov-t-blue" data-testid="ov-count-check">需核对 {c.需核对}</span>
                          </>
                        )}
                      </span>
                    </button>
                  )
                })}
                {retentionText && <span className="small muted" data-testid="ov-retention">{retentionText}</span>}
              </>
            )}
        </FloatSection>
      </FloatCard>
      {stale && <StaleDialog kind="project" {...stale} busy={refreshBusy} onCancel={() => setStale(null)} onRefresh={async () => {
        setRefreshBusy(true)
        try { const fresh = await getProject(projectId); setPanelCache(panelKeys.project(projectId), fresh); setDetail(fresh); setInfoRevision(x => x + 1); setStale(null); onProjectChanged() }
        catch (e) { setError(e instanceof Error ? e.message : '刷新失败') }
        finally { setRefreshBusy(false) }
      }} />}
      {memDlgOpen && !local && (
        <MembersDialog projectId={projectId} projectName={name} role={role} demo={isDemo} meUid={me.uid} onClose={() => setMemDlgOpen(false)}
          onChanged={() => { setRev(x => x + 1); onProjectChanged() }} onLeft={() => { setMemDlgOpen(false); onLeft() }} onUnauthorized={onUnauthorized} />
      )}
    </main>
  )
}
