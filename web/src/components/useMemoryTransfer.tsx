import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, confirmMemoryImport, downloadAllMemories, downloadProjectMemories, previewMemoryImport } from '../api'
import type { MemoryImportPreview, SidebarProject } from '../types'
import { IconCheck, IconFile } from './Icons'

export function useMemoryTransfer({ projects, fixedProject, onUnauthorized, onImported }: {
  projects: Pick<SidebarProject, 'id' | 'name'>[]
  fixedProject?: string
  onUnauthorized: () => void
  onImported: () => void
}) {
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

  const targetId = fixedProject ?? target
  useEffect(() => { if (!targetId && projects.length) setTarget(projects[0].id) }, [projects, targetId])

  const doExport = async (p: Pick<SidebarProject, 'id' | 'name'>) => {
    setMsg(''); setErr('')
    try { const name = await downloadProjectMemories(p.id, p.name ? `${p.name}_项目记忆.md` : '项目记忆.md'); setMsg(`已导出「${name}」`) }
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
    if (!preview || !targetId) return
    setBusy(true); setErr(''); setMsg('')
    try {
      const r = await confirmMemoryImport(preview.token, targetId, preview.items.filter(i => picked.has(i.idx)).map(i => i.idx))
      const name = projects.find(p => p.id === targetId)?.name ?? ''
      const skipped = r.skipped.length ? `；跳过 ${r.skipped.length} 条（${Array.from(new Set(r.skipped.map(s => s.reason))).join('、')}）` : ''
      setMsg(`已导入 ${r.imported} 条记忆${name ? `到「${name}」` : ''}${skipped}`)
      setPreview(null); onImported()
    } catch (e) { if (!unauth(e)) setErr(e instanceof Error ? e.message : '没有导入成功，请重试') }
    finally { setBusy(false) }
  }

  const nPicked = preview ? preview.items.filter(i => picked.has(i.idx)).length : 0

  const importControl = (
    <>
      <button type="button" className="btn btn-primary" data-testid="mm-import" disabled={busy || projects.length === 0} title={projects.length === 0 ? '先新建一个项目，再导入记忆' : undefined}
        onClick={() => pick.current?.click()}>导入记忆文件</button>
      <input ref={pick} type="file" accept=".md,text/markdown" hidden data-testid="mm-file-input" onChange={e => { void choose(e.target.files?.[0]); e.target.value = '' }} />
    </>
  )
  const transferFeedback = (
    <>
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
            {!fixedProject && <>
              <label className="small" htmlFor="mm-target" style={{ color: 'var(--n800)' }}>导入到</label>
              <select id="mm-target" className="input mm-select" value={target} data-testid="mm-target" onChange={e => setTarget(e.target.value)}>
                {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </>}
            <span className="grow" />
            <button type="button" className="btn btn-secondary" data-testid="mm-cancel" onClick={() => { setPreview(null); setErr('') }}>取消</button>
            <button type="button" className="btn btn-primary" data-testid="mm-confirm" disabled={busy || nPicked === 0 || !targetId} onClick={doImport}>导入 {nPicked} 条</button>
          </div>
        </div>
      )}

      {msg && <div className="acc-ok" role="status" data-testid="mm-msg"><IconCheck /> {msg}</div>}
      {err && <div className="pd-err" role="alert" data-testid="mm-error">{err}</div>}

    </>
  )
  return { importControl, transferFeedback, busy, doExport, doExportAll }
}
