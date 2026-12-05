// 项目共享给我的规范列表（只在在线版、且后端返回有内容时显示）。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, libSharedDocs } from '../../api'
import { formatClock } from '../../library/context'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../../panelCache'
import type { LibSharedProjectGroup } from '../../types'
import { RefreshButton } from '../RefreshButton'
import { errText } from './common'

export function SharedDocList({ onOpen, onUnauthorized, refreshKey }: {
  onOpen: (id: string) => void
  onUnauthorized: () => void
  refreshKey: number
}) {
  const [projects, setProjects] = useState<LibSharedProjectGroup[]>(() => getPanelCache<LibSharedProjectGroup[]>(panelKeys.libSharedDocs()) ?? [])
  const [err, setErr] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])

  const load = useCallback((force = false) => {
    const key = panelKeys.libSharedDocs()
    const cached = getPanelCache<LibSharedProjectGroup[]>(key)
    const hadCache = cached !== undefined
    if (force) {
      setRefreshing(true); setErr('')
    } else if (hadCache) {
      setProjects(cached)
    }
    const tok = getPanelToken(key)
    libSharedDocs().then(d => {
      if (!aliveRef.current) return
      setErr('')
      const list = (d.projects || []).filter(p => p.docs && p.docs.length > 0)
      if (force) {
        setPanelCache(key, list)
        setProjects(list)
      } else {
        const ch = putPanelCache(key, list, tok)
        if (ch !== null && (ch || !hadCache)) setProjects(list)
      }
    }).catch(e => {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.status === 404) { setPanelCache(key, []); setProjects([]); setErr(''); return }
      if (force || !hadCache) setErr(errText(e, '网络异常，没有读取到共享规范，请重试。'))
    }).finally(() => {
      if (aliveRef.current && force) setRefreshing(false)
    })
  }, [onUnauthorized])

  useEffect(() => { load(false) }, [load, refreshKey])

  if (projects.length === 0 && !err) return null

  const docCount = new Set(projects.flatMap(p => p.docs.map(d => d.doc_id))).size

  return (
    <section data-testid="lib-shared-section">
      <div className="section-head">
        <h3 style={{ fontSize: 20 }}>项目共享给我的</h3>
        {projects.length > 0 && <span className="small muted" data-testid="lib-shared-count">{docCount} 本</span>}
        <RefreshButton testId="lib-shared-refresh" spinning={refreshing} onClick={() => load(true)} />
        <span className="rule" />
      </div>
      {err && <div className="a-error" role="alert" data-testid="lib-shared-error">{err}<button className="btn btn-ghost" onClick={() => load(true)}>重试</button></div>}
      {projects.length > 0 && (
      <div className="lib-shared-groups">
        {projects.map(p => (
          <div key={p.project_id} className="lib-shared-group" data-testid="lib-shared-group" data-project={p.project_id}>
            <div className="lib-shared-proj" data-testid="lib-shared-project-name">{p.name}</div>
            <ul className="lib-list">
              {p.docs.map(d => (
                <li key={`${p.project_id}:${d.doc_id}`} className="lib-doc" data-testid="lib-shared-doc" data-doc={d.doc_id}>
                  <div className="lib-doc-main">
                    <div className="lib-doc-title">
                      <button className="lib-doc-open" data-testid="lib-shared-doc-open" title="查看" onClick={() => onOpen(d.doc_id)}>
                        {d.title}
                      </button>
                    </div>
                    <div className="small muted lib-doc-meta num">
                      <span data-testid="lib-shared-doc-code">{d.code || '编号未识别'}</span>
                      <span data-testid="lib-shared-doc-uploader">{d.uploader.username} 上传</span>
                      <span data-testid="lib-shared-doc-project">{p.name}</span>
                      {d.shared_at != null && <span>共享于 {formatClock(d.shared_at)}</span>}
                    </div>
                  </div>
                  <div className="lib-doc-actions">
                    <button className="btn btn-secondary" data-testid="lib-shared-doc-view" onClick={() => onOpen(d.doc_id)}>查看</button>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      )}
    </section>
  )
}
