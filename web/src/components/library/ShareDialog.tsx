// 我的规范库项目共享弹窗：勾选要共享到的项目；新增共享时须勾选确认框，仅取消共享不要求确认。
import { useCallback, useEffect, useState } from 'react'
import { ApiError, libDocShares, libSaveDocShares } from '../../api'
import type { LibDoc, LibShareCandidate, LibSharedProjectRef } from '../../types'
import { IconX } from '../Icons'
import { Dlg } from '../ProjectDialogs'

function shareErrorText(e: unknown, fallback: string): string {
  if (!(e instanceof ApiError)) return fallback
  switch (e.code) {
    case 'not_member':
      return '有项目你已不在其中，请刷新后重试'
    case 'doc_not_ready':
      return '文件还不能检索，确认后再共享'
    case 'doc_not_found':
      return '没有这个文件，或文件已删除'
    case 'confirm_required':
      return '新增共享项目时，请先勾选确认框'
    default:
      return e.message || fallback
  }
}

export function ShareDialog({ doc, onClose, onSaved, onUnauthorized }: {
  doc: LibDoc
  onClose: () => void
  onSaved: (shares: LibSharedProjectRef[]) => void
  onUnauthorized: () => void
}) {
  const docTitle = doc.info.name || doc.file_name || '未命名规范'
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')
  const [candidates, setCandidates] = useState<LibShareCandidate[]>([])
  const [initialIds, setInitialIds] = useState<Set<string>>(() => new Set())
  const [selected, setSelected] = useState<Set<string>>(() => new Set())
  const [confirmed, setConfirmed] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveErr, setSaveErr] = useState('')

  const load = useCallback(async () => {
    setLoading(true); setLoadErr(''); setSaveErr('')
    try {
      const d = await libDocShares(doc.doc_id)
      const init = new Set(d.shares.map(s => s.project_id))
      setInitialIds(init)
      setSelected(new Set(init))
      setCandidates(d.candidates)
      setConfirmed(false)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setLoadErr(shareErrorText(e, '网络异常，没有读取到可共享的项目，请重试。'))
    } finally { setLoading(false) }
  }, [doc.doc_id, onUnauthorized])

  useEffect(() => { void load() }, [load])

  const hasAdded = [...selected].some(id => !initialIds.has(id))
  const changed = selected.size !== initialIds.size || [...selected].some(id => !initialIds.has(id))
  const canSave = !loading && !loadErr && !saving && changed && (!hasAdded || confirmed)

  const toggle = (pid: string) => {
    setSaveErr('')
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(pid)) next.delete(pid)
      else next.add(pid)
      if (![...next].some(id => !initialIds.has(id))) setConfirmed(false)
      return next
    })
  }

  const save = async () => {
    if (!canSave) return
    setSaving(true); setSaveErr('')
    try {
      const res = await libSaveDocShares(doc.doc_id, [...selected], hasAdded ? confirmed : undefined)
      onSaved(res.shares)
      onClose()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setSaveErr(shareErrorText(e, '网络异常，没有保存共享设置，请重试。'))
    } finally { setSaving(false) }
  }

  return (
    <Dlg label={`共享《${docTitle}》`} testId="lib-share-dialog" onEsc={onClose} width={520}>
      <div className="mb-head">
        <h2 className="grow" data-testid="lib-share-title">共享《{docTitle}》</h2>
        <button type="button" className="btn btn-secondary btn-icon btn-quiet" aria-label="关闭" data-testid="lib-share-close" disabled={saving} onClick={onClose}>
          <IconX size={16} />
        </button>
      </div>
      <p className="lib-share-desc" data-testid="lib-share-desc">
        勾选的项目里，成员可以在项目窗口中检索、引用这本规范；只有你能删除、改编号或取消共享。
      </p>

      {loading && <div className="muted small" role="status">正在读取……</div>}
      {loadErr && (
        <div className="a-error" role="alert" data-testid="lib-share-load-error">
          {loadErr}
          <button type="button" className="btn btn-ghost" onClick={() => void load()}>重试</button>
        </div>
      )}

      {!loading && !loadErr && candidates.length === 0 && (
        <div className="muted" data-testid="lib-share-empty" style={{ padding: '12px 0' }}>你还没有加入任何项目</div>
      )}

      {!loading && !loadErr && candidates.length > 0 && (
        <ul className="lib-share-list" data-testid="lib-share-list">
          {candidates.map(c => (
            <li key={c.project_id}>
              <label className="lib-share-item" data-testid={`lib-share-item-${c.project_id}`}>
                <input
                  type="checkbox"
                  checked={selected.has(c.project_id)}
                  disabled={saving}
                  data-testid={`lib-share-proj-${c.project_id}`}
                  onChange={() => toggle(c.project_id)}
                />
                <span className="lib-share-name">{c.name}</span>
                <span className={'lib-share-role' + (c.role === 'owner' ? ' is-owner' : '')}>
                  {c.role === 'owner' ? '你是所有者' : '你是成员'}
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}

      {!loading && !loadErr && hasAdded && (
        <label className="lib-agree lib-share-confirm" data-testid="lib-share-confirm-row">
          <input
            type="checkbox"
            checked={confirmed}
            disabled={saving}
            data-testid="lib-share-confirm"
            onChange={e => { setConfirmed(e.target.checked); setSaveErr('') }}
          />
          <span>我确认有权让这些项目成员使用该文件</span>
        </label>
      )}

      {saveErr && <div className="pd-err" role="alert" data-testid="lib-share-error">{saveErr}</div>}

      <div className="pd-actions">
        <button type="button" className="btn btn-secondary pd-btn" disabled={saving} data-testid="lib-share-cancel" onClick={onClose}>取消</button>
        <button type="button" className="btn btn-primary pd-btn" disabled={!canSave} data-testid="lib-share-save" onClick={() => void save()}>
          {saving ? '正在保存……' : '保存'}
        </button>
      </div>
    </Dlg>
  )
}
