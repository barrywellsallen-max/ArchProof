// 浏览全部条文：分页读取（每次 50 条）+ 按条文号查看单条（含表格截图）。
import { useCallback, useEffect, useState } from 'react'
import { ApiError, libClause, libClauses } from '../../api'
import type { LibClause } from '../../types'
import { ClauseItem, errText } from './common'

const PAGE = 50

export function ClauseBrowser({ docId, onUnauthorized, readonly = false }: { docId: string; onUnauthorized: () => void; readonly?: boolean }) {
  const [items, setItems] = useState<LibClause[]>([])
  const [total, setTotal] = useState<number | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [find, setFind] = useState('')
  const [found, setFound] = useState<LibClause[] | null>(null)
  const [findErr, setFindErr] = useState('')

  const more = useCallback(async (offset: number) => {
    setBusy(true); setErr('')
    try {
      const d = await libClauses(docId, offset, PAGE)
      setItems(cur => (offset === 0 ? d.items : [...cur, ...d.items]))
      setTotal(d.total)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setErr(errText(e))
    } finally { setBusy(false) }
  }, [docId, onUnauthorized])

  useEffect(() => { setItems([]); setTotal(null); void more(0) }, [more])

  const lookup = async () => {
    const q = find.trim()
    if (!q) return
    setFindErr(''); setFound(null)
    try { setFound((await libClause(docId, q)).items) } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setFindErr(errText(e))
    }
  }

  return (
    <div className="lib-browser" data-testid="lib-browser">
      <form className="lib-find" onSubmit={e => { e.preventDefault(); void lookup() }}>
        <input className="input" value={find} placeholder="输入条文号，例如 2.1.2" aria-label="按条文号查看" data-testid="lib-find-input"
          onChange={e => { setFind(e.target.value); if (!e.target.value) { setFound(null); setFindErr('') } }} />
        <button className="btn btn-secondary" type="submit" disabled={!find.trim()} data-testid="lib-find-btn">查看这一条</button>
      </form>
      {findErr && <div className="a-error" role="alert" data-testid="lib-find-error">{findErr}</div>}
      {found && (
        <div data-testid="lib-found">
          {found.map(c => <ClauseItem key={c.record_id} c={c} hideFigures={readonly} />)}
        </div>
      )}
      {!found && (
        <>
          {err && <div className="a-error" role="alert">{err}</div>}
          <div className="lib-clauses" data-testid="lib-clauses">
            {items.map(c => <ClauseItem key={c.record_id} c={c} hideFigures={readonly} />)}
          </div>
          <div className="small muted num" data-testid="lib-clauses-count">已显示 {items.length}{total != null ? ` / ${total}` : ''} 条记录</div>
          {total != null && items.length < total && (
            <button className="btn btn-secondary" style={{ alignSelf: 'flex-start' }} disabled={busy} data-testid="lib-more" onClick={() => more(items.length)}>
              {busy ? '正在读取……' : '显示更多'}
            </button>
          )}
        </>
      )}
    </div>
  )
}
