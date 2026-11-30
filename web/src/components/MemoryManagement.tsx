// 个人中心 / 本地版设置的"记忆管理"分区（画板 Account.dc.html、LocalSettings.dc.html）：
// 项目表（项目 / 记忆条数 / 最近写入 / 查看与编辑 / 导出）+ 导入记忆文件（预览 → 选条目与项目 → 导入）+ 未放入项目的窗口记忆入口。
// 全部走任务 ③ 的接口（docs/检索模块设计.md 第 7.10 节）；格式不对、超限等一律显示后端的 detail。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, confirmMemoryImport, downloadAllMemories, downloadProjectMemories, getProject, listMemories, previewMemoryImport } from '../api'
import { fmtMDHM } from '../format'
import type { MemoryImportPreview, MemoryScope, ProjectDetail, SidebarProject, SidebarWindow } from '../types'
import { IconCheck, IconFile } from './Icons'
import { MemoryDialog } from './MemoryDialog'

export function MemoryManagement({ projects, windows, onUnauthorized }: {
  projects: SidebarProject[]
  /** 未放入项目的窗口（左栏数据）：用来统计窗口记忆 */
  windows: SidebarWindow[]
  onUnauthorized: () => void
}) {
  const [details, setDetails] = useState<Record<string, ProjectDetail>>({})
  const [winMem, setWinMem] = useState<{ id: string; title: string; n: number }[] | null>(null)
  const [winOpen, setWinOpen] = useState(false)
  const [rev, setRev] = useState(0)
  const [scope, setScope] = useState<MemoryScope | null>(null)
  const [preview, setPreview] = useState<MemoryImportPreview | null>(null)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [target, setTarget] = useState('')
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const pick = useRef<HTMLInputElement>(null)

  const unauth = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return true }
    return false
  }, [onUnauthorized])

  const key = projects.map(p => `${p.id}:${p.updated_at}`).join('|')
  useEffect(() => {
    let alive = true
    Promise.all(projects.map(p => getProject(p.id).catch(e => { unauth(e); return null })))
      .then(list => { if (alive) setDetails(Object.fromEntries(list.filter((d): d is ProjectDetail => !!d).map(d => [d.id, d]))) })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, rev])

  const wkey = windows.filter(w => w.kind !== 'drawing').map(w => `${w.id}:${w.updated_at}`).join('|')
  useEffect(() => {
    let alive = true
    const qa = windows.filter(w => w.kind !== 'drawing')
    Promise.all(qa.map(w => listMemories({ kind: 'window', id: w.id, title: w.title }).then(d => ({ id: w.id, title: w.title, n: d.memories.length })).catch(() => null)))
      .then(list => { if (alive) setWinMem(list.filter((x): x is { id: string; title: string; n: number } => !!x && x.n > 0)) })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wkey, rev])

  useEffect(() => { if (!target && projects.length) setTarget(projects[0].id) }, [projects, target])

  const total = (d?: ProjectDetail) => d?.memories_total ?? d?.memories?.length ?? 0
  const lastWrite = (d?: ProjectDetail) => {
    const t = d?.memories?.[0]?.updated_at
    return t ? fmtMDHM(t) : '—'
  }

  const doExport = async (p: SidebarProject) => {
    setMsg(''); setErr('')
    try { const name = await downloadProjectMemories(p.id, `${p.name}_项目记忆.md`); setMsg(`已导出「${name}」`) }
    catch (e) { if (!unauth(e)) setErr(e instanceof Error ? e.message : '没有导出成功，请重试') }
  }

  const doExportAll = async () => {
    setMsg(''); setErr('')
    try { const name = await downloadAllMemories('全部项目记忆.zip'); setMsg(`已导出「${name}」`) }
    catch (e) { if (!unauth(e)) setErr(e instanceof Error ? e.message : '没有导出成功，请重试') }
  }

  const choose = async (f: File | null | undefined) => {
    if (!f) return
    setMsg(''); setErr(''); setBusy(true)
    try {
      const p = await previewMemoryImport(f)
      setPreview(p); setPicked(new Set(p.items.map(i => i.idx)))
    } catch (e) { if (!unauth(e)) { setPreview(null); setErr(e instanceof Error ? e.message : '没有读取到这个文件，请重试') } }
    finally { setBusy(false) }
  }

  const doImport = async () => {
    if (!preview || !target) return
    setBusy(true); setErr(''); setMsg('')
    try {
      const r = await confirmMemoryImport(preview.token, target, preview.items.filter(i => picked.has(i.idx)).map(i => i.idx))
      const name = projects.find(p => p.id === target)?.name ?? ''
      const skipped = r.skipped.length ? `；跳过 ${r.skipped.length} 条（${Array.from(new Set(r.skipped.map(s => s.reason))).join('、')}）` : ''
      setMsg(`已导入 ${r.imported} 条记忆到「${name}」${skipped}`)
      setPreview(null); setRev(x => x + 1)
    } catch (e) { if (!unauth(e)) setErr(e instanceof Error ? e.message : '没有导入成功，请重试') }
    finally { setBusy(false) }
  }

  const winTotal = (winMem ?? []).reduce((n, w) => n + w.n, 0)
  const nPicked = preview ? preview.items.filter(i => picked.has(i.idx)).length : 0
  const detailsLoaded = projects.length === 0 || projects.every(p => !!details[p.id])
  const hasAnyProjectMemory = projects.some(p => total(details[p.id]) > 0)

  return (
    <section className="acc-sec" data-testid="acc-memory">
      <div className="acc-sec-head">
        <h2>记忆管理</h2>
        <span style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="btn btn-primary" data-testid="mm-import" disabled={busy || projects.length === 0} title={projects.length === 0 ? '先新建一个项目，再导入记忆' : undefined}
            onClick={() => pick.current?.click()}>导入记忆文件</button>
          <button type="button" className="btn btn-secondary" data-testid="memory-export-all"
            disabled={busy || projects.length === 0 || (detailsLoaded && !hasAnyProjectMemory)}
            title={projects.length === 0 || (detailsLoaded && !hasAnyProjectMemory) ? '还没有可导出的项目记忆' : undefined}
            onClick={() => { void doExportAll() }}>导出全部项目记忆</button>
          <input ref={pick} type="file" accept=".md,text/markdown" hidden data-testid="mm-file-input" onChange={e => { void choose(e.target.files?.[0]); e.target.value = '' }} />
        </span>
      </div>

      {preview && (
        <div className="mm-import" data-testid="mm-preview">
          <div className="mm-import-head">
            <IconFile size={18} />
            <strong data-testid="mm-preview-file">{preview.file_name}</strong>
            <span className="small muted num" data-testid="mm-preview-meta">{preview.items.length} 条记忆{preview.exported_by ? ` · 导出人 ${preview.exported_by}` : ''}{preview.exported_at ? ` · ${preview.exported_at}` : ''}</span>
          </div>
          <ul className="mm-items" data-testid="mm-preview-items">
            {preview.items.map(i => (
              <li key={i.idx}>
                <label className="mm-item">
                  <input type="checkbox" checked={picked.has(i.idx)} data-testid="mm-preview-check"
                    onChange={e => setPicked(s => { const n = new Set(s); if (e.target.checked) n.add(i.idx); else n.delete(i.idx); return n })} />
                  <span className="tag tag-grey">{i.category}</span><span className="grow">{i.text}</span>
                  {i.source && <span className="small muted">{i.source}</span>}
                </label>
              </li>
            ))}
          </ul>
          <div className="mm-import-foot">
            <label className="small" htmlFor="mm-target" style={{ color: 'var(--n800)' }}>导入到</label>
            <select id="mm-target" className="input mm-select" value={target} data-testid="mm-target" onChange={e => setTarget(e.target.value)}>
              {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
            <span className="grow" />
            <button type="button" className="btn btn-secondary" data-testid="mm-cancel" onClick={() => { setPreview(null); setErr('') }}>取消</button>
            <button type="button" className="btn btn-primary" data-testid="mm-confirm" disabled={busy || nPicked === 0 || !target} onClick={doImport}>导入 {nPicked} 条</button>
          </div>
        </div>
      )}

      {msg && <div className="acc-ok" role="status" data-testid="mm-msg"><IconCheck /> {msg}</div>}
      {err && <div className="pd-err" role="alert" data-testid="mm-error">{err}</div>}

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
