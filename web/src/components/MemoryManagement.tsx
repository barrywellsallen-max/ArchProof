// 个人中心 / 本地版设置的"记忆管理"分区（画板 Account.dc.html、LocalSettings.dc.html）：
// 项目表（项目 / 记忆条数 / 最近写入 / 查看与编辑 / 导出）+ 导入记忆文件（预览 → 选条目与项目 → 导入）+ 未放入项目的窗口记忆入口。
// 全部走任务 ③ 的接口（docs/检索模块设计.md 第 7.10 节）；格式不对、超限等一律显示后端的 detail。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, getProject, listMemories } from '../api'
import { fmtMDHM } from '../format'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../panelCache'
import type { MemoryItem, MemoryScope, ProjectDetail, SidebarProject, SidebarWindow } from '../types'
import { useMemoryTransfer } from './useMemoryTransfer'
import { MemoryDialog } from './MemoryDialog'
import { RefreshButton } from './RefreshButton'

export function MemoryManagement({ projects, windows, onUnauthorized }: {
  projects: SidebarProject[]
  /** 未放入项目的窗口（左栏数据）：用来统计窗口记忆 */
  windows: SidebarWindow[]
  onUnauthorized: () => void
}) {
  const readCachedDetails = useCallback((list: SidebarProject[]) => {
    const map: Record<string, ProjectDetail> = {}
    for (const p of list) {
      const d = getPanelCache<ProjectDetail>(panelKeys.project(p.id))
      if (d) map[p.id] = d
    }
    return map
  }, [])
  const readCachedWinMem = useCallback((list: SidebarWindow[]) => {
    const qa = list.filter(w => w.kind !== 'drawing')
    if (qa.length === 0) return []
    const out: { id: string; title: string; n: number }[] = []
    for (const w of qa) {
      const m = getPanelCache<MemoryItem[]>(panelKeys.memories({ kind: 'window', id: w.id, title: w.title }))
      if (!m) return null
      if (m.length > 0) out.push({ id: w.id, title: w.title, n: m.length })
    }
    return out
  }, [])

  const [details, setDetails] = useState<Record<string, ProjectDetail>>(() => readCachedDetails(projects))
  const [winMem, setWinMem] = useState<{ id: string; title: string; n: number }[] | null>(() => readCachedWinMem(windows))
  const [winOpen, setWinOpen] = useState(false)
  const [rev, setRev] = useState(0)
  const [scope, setScope] = useState<MemoryScope | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [refreshErr, setRefreshErr] = useState('')
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])
  const { importControl, transferFeedback, busy, doExport, doExportAll } = useMemoryTransfer({
    projects, onUnauthorized, onImported: () => setRev(x => x + 1),
  })

  const key = projects.map(p => `${p.id}:${p.updated_at}`).join('|')
  useEffect(() => {
    let alive = true
    const cached = readCachedDetails(projects)
    if (Object.keys(cached).length > 0) setDetails(prev => ({ ...prev, ...cached }))
    Promise.all(projects.map(p => {
      const pk = panelKeys.project(p.id)
      const tok = getPanelToken(pk)
      return getProject(p.id).then(d => {
        const ch = putPanelCache(pk, d, tok)
        return { d, ch }
      }).catch(e => { if (e instanceof ApiError && e.status === 401) onUnauthorized(); return null })
    }))
      .then(list => {
        if (!alive) return
        const fresh = list.filter((x): x is { d: ProjectDetail; ch: boolean | null } => !!x && x.ch !== null)
        if (!fresh.length) return
        setDetails(prev => {
          let changed = false
          const next = { ...prev }
          for (const { d, ch } of fresh) {
            if (ch || !prev[d.id]) { next[d.id] = d; changed = true }
          }
          return changed ? next : prev
        })
      })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, rev])

  const wkey = windows.filter(w => w.kind !== 'drawing').map(w => `${w.id}:${w.updated_at}`).join('|')
  useEffect(() => {
    let alive = true
    const cachedWin = readCachedWinMem(windows)
    if (cachedWin !== null) setWinMem(cachedWin)
    const qa = windows.filter(w => w.kind !== 'drawing')
    Promise.all(qa.map(w => {
      const s: MemoryScope = { kind: 'window', id: w.id, title: w.title }
      const mk = panelKeys.memories(s)
      const tok = getPanelToken(mk)
      return listMemories(s).then(d => {
        putPanelCache(mk, d.memories, tok)
        return { id: w.id, title: w.title, n: d.memories.length }
      }).catch(() => null)
    }))
      .then(list => {
        if (!alive) return
        const next = list.filter((x): x is { id: string; title: string; n: number } => !!x && x.n > 0)
        setWinMem(prev => (prev && JSON.stringify(prev) === JSON.stringify(next) ? prev : next))
      })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wkey, rev])

  const doRefresh = async () => {
    if (refreshing) return
    setRefreshing(true); setRefreshErr('')
    try {
      const qa = windows.filter(w => w.kind !== 'drawing')
      const [projList, winList] = await Promise.all([
        Promise.all(projects.map(p => getProject(p.id))),
        Promise.all(qa.map(w => listMemories({ kind: 'window', id: w.id, title: w.title }).then(d => ({ w, memories: d.memories })))),
      ])
      if (!aliveRef.current) return
      const nextDetails: Record<string, ProjectDetail> = {}
      for (const d of projList) {
        setPanelCache(panelKeys.project(d.id), d)
        nextDetails[d.id] = d
      }
      setDetails(nextDetails)
      const nextWin: { id: string; title: string; n: number }[] = []
      for (const { w, memories } of winList) {
        setPanelCache(panelKeys.memories({ kind: 'window', id: w.id, title: w.title }), memories)
        if (memories.length > 0) nextWin.push({ id: w.id, title: w.title, n: memories.length })
      }
      setWinMem(nextWin)
    } catch (e) {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setRefreshErr(e instanceof Error ? e.message : '刷新失败，请重试')
    } finally {
      if (aliveRef.current) setRefreshing(false)
    }
  }

  const total = (d?: ProjectDetail) => d?.memories_total ?? d?.memories?.length ?? 0
  const lastWrite = (d?: ProjectDetail) => {
    const t = d?.memories?.[0]?.updated_at
    return t ? fmtMDHM(t) : '—'
  }

  const winTotal = (winMem ?? []).reduce((n, w) => n + w.n, 0)
  const detailsLoaded = projects.length === 0 || projects.every(p => !!details[p.id])
  const hasAnyProjectMemory = projects.some(p => total(details[p.id]) > 0)

  return (
    <section className="acc-sec" data-testid="acc-memory">
      <div className="acc-sec-head">
        <div className="panel-head-row">
          <h2>记忆管理</h2>
          <RefreshButton testId="mm-refresh" spinning={refreshing} onClick={() => void doRefresh()} />
        </div>
        <span style={{ display: 'flex', gap: 8 }}>
          {importControl}
          <button type="button" className="btn btn-secondary" data-testid="memory-export-all"
            disabled={busy || projects.length === 0 || (detailsLoaded && !hasAnyProjectMemory)}
            title={projects.length === 0 || (detailsLoaded && !hasAnyProjectMemory) ? '还没有可导出的项目记忆' : undefined}
            onClick={() => { void doExportAll() }}>导出全部项目记忆</button>
        </span>
      </div>

      {refreshErr && <div className="pd-err" role="alert" data-testid="mm-error">{refreshErr}</div>}
      {transferFeedback}

      {projects.length === 0 ? <div className="muted" data-testid="mm-empty">还没有项目，也就没有项目记忆。新建项目后，项目里的对话会自动记下项目事实、检查范围与回答偏好。</div> : (
        <div className="acc-table-wrap">
          <table className="acc-table" data-testid="mm-table">
            <thead><tr><th>项目</th><th>记忆</th><th>最近写入</th><th><span className="sr-only">操作</span></th></tr></thead>
            <tbody>
              {projects.map(p => {
                const d = details[p.id]
                const n = total(d)
                return (
                  <tr key={p.id} data-testid="mm-row" data-pid={p.id}>
                    <td style={{ fontWeight: 600 }} data-testid="mm-name">{p.name}</td>
                    <td className="num" data-testid="mm-count">{d ? `${n} 条` : '…'}</td>
                    <td className="num muted" data-testid="mm-last">{d ? lastWrite(d) : '…'}</td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <button type="button" className="btn btn-ghost" data-testid="mm-view"
                        onClick={() => setScope({ kind: 'project', id: p.id, name: p.name, windows: { qa: p.windows.filter(w => w.kind !== 'drawing').length, drawing: p.windows.filter(w => w.kind === 'drawing').length } })}>查看与编辑</button>
                      <button type="button" className="btn btn-secondary" data-testid="mm-export" disabled={!d || n === 0} title={n === 0 ? '这个项目还没有记忆' : undefined} onClick={() => doExport(p)}>导出</button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      {winMem !== null && winTotal > 0 && (
        <div className="mm-win" data-testid="mm-windows">
          <div className="mm-win-row">
            <span>未放入项目的窗口：<span data-testid="mm-win-text">{winMem.length} 个窗口共 {winTotal} 条窗口记忆</span></span>
            <button type="button" className="btn btn-ghost" data-testid="mm-win-view" aria-expanded={winOpen} onClick={() => setWinOpen(o => !o)}>{winOpen ? '收起' : '查看'}</button>
          </div>
          {winOpen && (
            <ul className="mm-win-list">
              {winMem.map(w => (
                <li key={w.id}>
                  <span className="grow">{w.title || '（空）'}</span><span className="small muted num">{w.n} 条</span>
                  <button type="button" className="btn btn-ghost" data-testid="mm-win-open" onClick={() => setScope({ kind: 'window', id: w.id, title: w.title })}>查看与编辑</button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {scope && <MemoryDialog scope={scope} onClose={() => { setScope(null); setRev(x => x + 1) }} onUnauthorized={onUnauthorized} />}
    </section>
  )
}
