// 项目操作记录（阶段 5，画板 S5Log Ⓓ，路由 #/project/{id}/events）：项目里的改动逐条记，所有成员都能看（单成员项目也记）。
// 接口 GET /api/projects/{pid}/events（docs/检索模块设计.md 第 7.15 节）：按成员、按图纸筛选，"加载更多"用 next_before；
// 一条记录的文字（summary）由后端写好，前端照原样显示；本地单用户模式没有这个页面。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, getMembers, getProject, getProjectEvents } from '../api'
import { Avatar } from '../collab'
import { RefreshButton } from '../components/RefreshButton'
import { fmtMDHM } from '../format'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../panelCache'
import type { Member, ProjectDetail, ProjectEvent } from '../types'

interface CachedEvents { events: ProjectEvent[]; next: number | null }

/** 事件种类 → 小标签文字（kind 的前缀决定） */
export function kindLabel(kind: string): string {
  if (kind.startsWith('member_')) return '成员'
  if (kind === 'drawing_upload' || kind === 'drawing_revise') return '上传'
  if (kind === 'drawing_delete') return '删除'
  if (kind === 'recheck') return '重新检查'
  if (kind.startsWith('confirm')) return '确认'
  if (kind.startsWith('rule_')) return '口径'
  if (kind === 'project_info') return '项目信息'
  if (kind.startsWith('memory_')) return '记忆'
  return '其他'
}

export function ProjectEvents({ projectId, onBack, onOpenWindow, onGone, onUnauthorized }: {
  projectId: string
  onBack: () => void
  /** 点记录里的图纸窗口链接 */
  onOpenWindow: (sessionId: string) => void
  onGone: () => void
  onUnauthorized: () => void
}) {
  const initEvents = getPanelCache<CachedEvents>(panelKeys.events(projectId, '', ''))
  const [detail, setDetail] = useState<ProjectDetail | null>(() => getPanelCache<ProjectDetail>(panelKeys.project(projectId)) ?? null)
  const [members, setMembers] = useState<Member[]>(() => getPanelCache<Member[]>(panelKeys.members(projectId)) ?? [])
  const [uid, setUid] = useState('')
  const [seriesId, setSeriesId] = useState('')
  const [events, setEvents] = useState<ProjectEvent[] | null>(() => initEvents?.events ?? null)
  const [next, setNext] = useState<number | null>(() => initEvents?.next ?? null)
  const [error, setError] = useState('')
  const [more, setMore] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])

  const fail = useCallback((e: unknown, fallback: string) => {
    if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
    if (e instanceof ApiError && e.status === 404 && e.code === 'project_not_found') { onGone(); return }
    setError(e instanceof Error ? e.message : fallback)
  }, [onGone, onUnauthorized])

  useEffect(() => {
    let alive = true
    const pk = panelKeys.project(projectId)
    const mk = panelKeys.members(projectId)
    const cachedP = getPanelCache<ProjectDetail>(pk)
    const cachedM = getPanelCache<Member[]>(mk)
    if (cachedP) setDetail(cachedP)
    if (cachedM) setMembers(cachedM)
    const pTok = getPanelToken(pk)
    const mTok = getPanelToken(mk)
    getProject(projectId).then(d => {
      if (!alive) return
      const ch = putPanelCache(pk, d, pTok)
      if (ch !== null && (ch || !cachedP)) setDetail(d)
    }).catch(e => { if (alive && !cachedP) fail(e, '没有读取到项目，请重试') })
    getMembers(projectId).then(d => {
      if (!alive) return
      const ch = putPanelCache(mk, d.members, mTok)
      if (ch !== null && (ch || !cachedM)) setMembers(d.members)
    }).catch(() => { /* 筛选项取不到时只剩"全部成员" */ })
    return () => { alive = false }
  }, [projectId, fail])

  useEffect(() => {
    let alive = true
    const ek = panelKeys.events(projectId, uid, seriesId)
    const cached = getPanelCache<CachedEvents>(ek)
    const hadCache = !!cached
    if (hadCache) {
      setEvents(cached.events)
      setNext(cached.next)
    } else {
      setEvents(null)
      setNext(null)
    }
    setError('')
    const tok = getPanelToken(ek)
    getProjectEvents(projectId, { uid, seriesId }).then(d => {
      if (!alive) return
      const payload: CachedEvents = { events: d.events, next: d.next_before }
      const ch = putPanelCache(ek, payload, tok)
      if (ch === null) return
      if (ch || !hadCache) { setEvents(d.events); setNext(d.next_before) }
    }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.status === 404 && e.code === 'project_not_found') { onGone(); return }
      if (!hadCache) { setEvents([]); fail(e, '没有读取到操作记录，请重试') }
    })
    return () => { alive = false }
  }, [projectId, uid, seriesId, fail, onGone, onUnauthorized])

  const doRefresh = async () => {
    if (refreshing) return
    setRefreshing(true); setError('')
    try {
      const ek = panelKeys.events(projectId, uid, seriesId)
      const [evResp, projResp, memResp] = await Promise.all([
        getProjectEvents(projectId, { uid, seriesId }),
        getProject(projectId).catch(() => null),
        getMembers(projectId).catch(() => null),
      ])
      if (!aliveRef.current) return
      const payload: CachedEvents = { events: evResp.events, next: evResp.next_before }
      setPanelCache(ek, payload)
      setEvents(evResp.events)
      setNext(evResp.next_before)
      if (projResp) { setPanelCache(panelKeys.project(projectId), projResp); setDetail(projResp) }
      if (memResp) { setPanelCache(panelKeys.members(projectId), memResp.members); setMembers(memResp.members) }
    } catch (e) {
      if (!aliveRef.current) return
      fail(e, '刷新操作记录失败，请重试')
    } finally {
      if (aliveRef.current) setRefreshing(false)
    }
  }

  const loadMore = async () => {
    if (next == null || more) return
    setMore(true)
    try { const d = await getProjectEvents(projectId, { uid, seriesId, before: next }); setEvents(e => [...(e ?? []), ...d.events]); setNext(d.next_before) }
    catch (e) { fail(e, '没有读取到更多记录，请重试') } finally { setMore(false) }
  }

  const name = detail?.name ?? ''
  return (
    <main className="pe" data-testid="events-page" data-pid={projectId}>
      <div className="pe-inner">
        <button type="button" className="btn btn-ghost pe-back" data-testid="events-back" onClick={onBack}>‹ {name || '返回项目'}</button>
        <div className="pe-title">
          <h1>操作记录</h1>
          <RefreshButton testId="events-refresh" spinning={refreshing} onClick={() => void doRefresh()} />
          <span className="small muted">所有成员可看 · 不记对话和评论内容</span>
        </div>

        <div className="pe-filters" role="group" aria-label="按成员筛选">
          <button type="button" className={'chip' + (uid === '' ? ' on' : '')} aria-pressed={uid === ''} data-testid="events-who-all" onClick={() => setUid('')}>全部成员</button>
          {members.map(m => (
            <button key={m.uid} type="button" className={'chip' + (uid === m.uid ? ' on' : '')} aria-pressed={uid === m.uid} data-testid="events-who" data-uid={m.uid} onClick={() => setUid(m.uid)}>
              <Avatar name={m.username} size="sm" />{m.username}
            </button>
          ))}
          <span className="grow" />
          <label className="small muted pe-series">图纸
            <select className="input" value={seriesId} data-testid="events-series" aria-label="按图纸筛选" onChange={e => setSeriesId(e.target.value)}>
              <option value="">全部</option>
              {(detail?.drawings ?? []).map(d => <option key={d.series_id} value={d.series_id}>{d.title}</option>)}
            </select>
          </label>
        </div>

        {error && <div className="pd-err" role="alert" data-testid="events-error">{error}</div>}
        {events === null && <div className="muted small" role="status" data-testid="events-loading">正在读取……</div>}
        <ul className="pe-list" data-testid="events-list">
          {(events ?? []).map(ev => {
            const sid = ev.target?.session_id
            const label = [ev.target?.file_name, ev.target?.revision ? `第 ${ev.target.revision} 版` : ''].filter(Boolean).join(' · ')
            return (
              <li className="pe-row" key={ev.id} data-testid="event-row" data-kind={ev.kind}>
                <span className="small muted num pe-time">{fmtMDHM(ev.created_at)}</span>
                <Avatar name={ev.username} />
                <div className="pe-body">
                  <span className="pe-text"><span className="pe-kind" data-testid="event-kind">{kindLabel(ev.kind)}</span>
                    {!ev.kind.startsWith('member_') && <strong data-testid="event-who">{ev.username} </strong>}<span data-testid="event-summary">{ev.summary}</span></span>
                  {sid && <button type="button" className="btn btn-ghost small pe-link" data-testid="event-link" onClick={() => onOpenWindow(sid)}>{label || '打开图纸窗口'}</button>}
                </div>
              </li>
            )
          })}
        </ul>
        {events !== null && events.length === 0 && !error && <p className="muted pe-empty" data-testid="events-empty">没有符合筛选的记录。</p>}
        {next != null && <div className="pe-more"><button type="button" className="btn btn-secondary" data-testid="events-more" disabled={more} onClick={() => void loadMore()}>{more ? '正在加载……' : '加载更多'}</button></div>}
      </div>
    </main>
  )
}
