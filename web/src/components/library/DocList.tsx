// 文件列表：每本规范的名称、编号、状态；排队中 / 处理中按接口建议的间隔轮询并显示进度（已处理页数 / 总页数）。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, libDelete, libDocs, libRetry } from '../../api'
import { useLocalMode } from '../../localMode'
import { formatClock, isActiveStatus, pollMs } from '../../library/context'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../../panelCache'
import type { LibDoc, LibInfo, LibSharedProjectRef } from '../../types'
import { RefreshButton } from '../RefreshButton'
import { DeleteConfirm, ProgressLine, StatusTag, errText } from './common'
import { ShareDialog } from './ShareDialog'

export function DocList({ info, onOpen, onChanged, onUnauthorized, refreshKey }: {
  info: LibInfo
  onOpen: (id: string) => void
  /** 文件数量或状态变化（上传、删除、状态流转）后：让外层刷新 /info（已用本数、是否有可用文件） */
  onChanged: () => void
  onUnauthorized: () => void
  /** 外层上传成功后加一，触发立即重新读取 */
  refreshKey: number
}) {
  const { local } = useLocalMode()
  const initDocs = getPanelCache<LibDoc[]>(panelKeys.libDocs()) ?? null
  const [docs, setDocs] = useState<LibDoc[] | null>(initDocs)
  const [err, setErr] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const [rowErr, setRowErr] = useState<Record<string, string>>({})
  const [deleting, setDeleting] = useState<string | null>(null)
  const [delBusy, setDelBusy] = useState(false)
  const [delErr, setDelErr] = useState('')
  const [sharing, setSharing] = useState<LibDoc | null>(null)
  const seen = useRef<Map<string, string>>(new Map((initDocs ?? []).map(x => [x.doc_id, x.status])))
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])
  const cb = useRef({ onChanged, onUnauthorized })
  cb.current = { onChanged, onUnauthorized }
  const { onChanged: changed, onUnauthorized: unauthorized } = {
    onChanged: () => cb.current.onChanged(), onUnauthorized: () => cb.current.onUnauthorized(),
  }

  const load = useCallback((force = false) => {
    const key = panelKeys.libDocs()
    const cached = getPanelCache<LibDoc[]>(key)
    const hadCache = cached !== undefined
    if (force) {
      setRefreshing(true); setErr('')
    } else if (hadCache) {
      setDocs(prev => prev ?? cached)
    }
    const tok = getPanelToken(key)
    libDocs().then(d => {
      if (!aliveRef.current) return
      setErr('')
      // 状态发生流转（如处理中 → 待确认）时让外层刷新 /info
      let flow = seen.current.size !== d.docs.length && seen.current.size > 0
      for (const x of d.docs) if (seen.current.has(x.doc_id) && seen.current.get(x.doc_id) !== x.status) flow = true
      seen.current = new Map(d.docs.map(x => [x.doc_id, x.status]))
      if (force) {
        setPanelCache(key, d.docs)
        setDocs(d.docs)
        cb.current.onChanged()
      } else {
        const ch = putPanelCache(key, d.docs, tok)
        if (ch !== null && (ch || !hadCache)) setDocs(d.docs)
        if (flow) cb.current.onChanged()
      }
    }).catch(e => {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) { cb.current.onUnauthorized(); return }
      if (force || !hadCache) setErr(errText(e, '网络异常，没有读取到文件列表，请重试。'))
    }).finally(() => {
      if (aliveRef.current && force) setRefreshing(false)
    })
  }, [])

  useEffect(() => { load(false) }, [load, refreshKey])

  const active = !!docs?.some(d => isActiveStatus(d.status))
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => load(false), pollMs(info.poll_interval_s))
    return () => clearInterval(t)
  }, [active, load, info.poll_interval_s])

  const retry = async (id: string) => {
    setRowErr(r => ({ ...r, [id]: '' }))
    try {
      const d = await libRetry(id)
      setDocs(ds => {
        const next = ds ? ds.map(x => (x.doc_id === id ? d : x)) : null
        if (next) setPanelCache(panelKeys.libDocs(), next)
        return next
      })
      seen.current.set(id, d.status)
      changed()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { unauthorized(); return }
      setRowErr(r => ({ ...r, [id]: errText(e) }))
    }
  }

  const remove = async (id: string) => {
    setDelBusy(true); setDelErr('')
    try {
      await libDelete(id)
      setDeleting(null)
      seen.current.delete(id)
      setDocs(ds => {
        const next = ds ? ds.filter(x => x.doc_id !== id) : null
        if (next) setPanelCache(panelKeys.libDocs(), next)
        return next
      })
      changed()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { unauthorized(); return }
      setDelErr(errText(e))
    } finally { setDelBusy(false) }
  }

  const updateShared = (id: string, shares: LibSharedProjectRef[]) => {
    setDocs(ds => {
      const next = ds ? ds.map(x => {
        if (x.doc_id !== id) return x
        if (shares.length > 0) return { ...x, shared_projects: shares }
        const rest = { ...x }
        delete rest.shared_projects
        return rest
      }) : null
      if (next) setPanelCache(panelKeys.libDocs(), next)
      return next
    })
  }

  return (
    <section data-testid="lib-list-section">
      <div className="section-head">
        <h3 style={{ fontSize: 20 }}>我的文件</h3>
        <span className="small muted">{docs ? `${docs.length} 本` : ''}</span>
        <RefreshButton testId="lib-refresh" spinning={refreshing} onClick={() => load(true)} />
        <span className="rule" />
      </div>
      {err && <div className="a-error" role="alert" data-testid="lib-list-error">{err}<button className="btn btn-ghost" onClick={() => load(true)}>重试</button></div>}
      {!docs && !err && <div className="muted small" role="status" data-testid="lib-list-loading">正在读取……</div>}
      {docs?.length === 0 && <div className="muted" data-testid="lib-empty" style={{ padding: '12px 0', lineHeight: 1.8 }}>还没有上传文件。</div>}
      <ul className="lib-list" data-testid="lib-list">
        {docs?.map(d => (
          <li key={d.doc_id} className="lib-doc" data-testid="lib-doc" data-doc={d.doc_id} data-status={d.status}>
            <div className="lib-doc-main">
              <div className="lib-doc-title">
                <button className="lib-doc-open" data-testid="lib-doc-open" title="查看" onClick={() => onOpen(d.doc_id)}>
                  {d.info.name || d.file_name}
                </button>
                <StatusTag doc={d} />
              </div>
              <div className="small muted lib-doc-meta num">
                <span data-testid="lib-doc-code">{d.info.code ? d.info.code : (d.status === 'queued' || d.status === 'processing') ? '' : '编号未识别'}</span>
                {d.file_name && <span>{d.file_name}</span>}
                {d.pages != null && <span>{d.pages} 页</span>}
                {d.created_at != null && <span>{formatClock(d.created_at)}</span>}
                {d.clause_count > 0 && <span>{d.clause_count} 条</span>}
                {!local && d.shared_projects && d.shared_projects.length > 0 && (
                  <span className="lib-shared-to" data-testid="lib-doc-shared">
                    共享到：{d.shared_projects.map(p => p.name).join('、')}
                  </span>
                )}
              </div>
              {isActiveStatus(d.status) && <ProgressLine doc={d} />}
              {d.status === 'failed' && d.error && <div className="lib-error" data-testid="lib-doc-error">{d.error}</div>}
              {(d.notices ?? []).map((n, i) => <div key={i} className="lib-notice small" data-testid="lib-notice">{n}</div>)}
              {d.needs_code && d.status === 'pending_confirm' && <div className="lib-need-code small" data-testid="lib-need-code">{info.texts.code_required}</div>}
              {rowErr[d.doc_id] && <div className="a-error" role="alert">{rowErr[d.doc_id]}</div>}
              {deleting === d.doc_id && (
                <DeleteConfirm text={info.texts.delete_confirm} busy={delBusy} error={delErr}
                  onCancel={() => { setDeleting(null); setDelErr('') }} onConfirm={() => remove(d.doc_id)} />
              )}
            </div>
            <div className="lib-doc-actions">
              <button className="btn btn-secondary" data-testid="lib-doc-view" onClick={() => onOpen(d.doc_id)}>
                {d.status === 'pending_confirm' ? '核对并确认' : '查看'}
              </button>
              {!local && d.status === 'ready' && (
                <button className="btn btn-secondary" data-testid="lib-share-btn" onClick={() => setSharing(d)}>共享</button>
              )}
              {d.actions?.retry && <button className="btn btn-secondary" data-testid="lib-doc-retry" onClick={() => retry(d.doc_id)}>重试</button>}
              <button className="btn btn-ghost" data-testid="lib-doc-delete" disabled={deleting === d.doc_id}
                onClick={() => { setDeleting(d.doc_id); setDelErr('') }}>删除</button>
            </div>
          </li>
        ))}
      </ul>
      {sharing && (
        <ShareDialog
          doc={sharing}
          onClose={() => setSharing(null)}
          onSaved={shares => updateShared(sharing.doc_id, shares)}
          onUnauthorized={unauthorized}
        />
      )}
    </section>
  )
}
