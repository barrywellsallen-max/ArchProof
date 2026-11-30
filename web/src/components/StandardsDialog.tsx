import { Fragment, useEffect, useState } from 'react'
import { dismissRegNotice, getStandards } from '../api'
import { fmtStamp } from '../format'
import { useLocalMode } from '../localMode'
import type { StandardInfo } from '../types'

function statusOf(s: StandardInfo): { text: string; cls: string } {
  if (s.whole_abolished) return { text: '整本已废止', cls: 'tag tag-outline' }
  if (s.partial_deprecation) return { text: '现行有效（部分条文已废止）', cls: 'tag tag-neutral' }
  return { text: s.status, cls: 'tag tag-neutral' }
}

/** 已收录规范清单（数据来自 GET /api/standards）。 */
export function StandardsDialog({ onClose }: { onClose: () => void }) {
  const { local } = useLocalMode()
  const [list, setList] = useState<StandardInfo[] | null>(null)
  const [checkedAt, setCheckedAt] = useState<string | number | null>(null)   // 阶段 6：时效最近核对时间，只有抓取成功过才有
  const [err, setErr] = useState('')
  const [open, setOpen] = useState<string | null>(null)                      // 展开的"有新动态"行（规范编号）
  const [dismissErr, setDismissErr] = useState('')
  const load = () => getStandards().then(d => { setList(d.standards); setCheckedAt(d.last_checked_at ?? null) }).catch(e => setErr(e instanceof Error ? e.message : '加载失败'))
  useEffect(() => { load() }, [])
  const dismiss = async (id: number) => {
    setDismissErr('')
    try { await dismissRegNotice(id); setOpen(null); await load() } catch (e) { setDismissErr(e instanceof Error ? e.message : '操作失败') }
  }
  // 没有任何公告、也没有核对时间时，弹窗与阶段 6 之前完全一样（不多"时效"一列）
  const timely = checkedAt != null || !!list?.some(s => s.notice)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div className="backdrop" onClick={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className={'dialog' + (timely ? ' dialog-wide' : '')} role="dialog" aria-label="已收录规范清单" data-testid="standards-dialog">
        <div className="dh"><h3>已收录规范清单{list ? `（${list.length} 本）` : ''}</h3><button className="btn btn-secondary" onClick={onClose}>关闭</button></div>
        <div className="body">
          {err && <div className="muted">{err}</div>}
          {!list && !err && <div className="muted">加载中……</div>}
          {list && checkedAt != null && <div className="small muted num std-checked" data-testid="std-checked">时效最近核对：{fmtStamp(checkedAt)}</div>}
          {list && (
            <table className="std-table">
              <thead><tr><th>编号</th><th>名称</th><th>状态</th>{timely && <th>时效</th>}<th className="eff">实施日期</th></tr></thead>
              <tbody>
                {list.map(s => {
                  const st = statusOf(s)
                  const n = s.notice
                  const isOpen = !!n && open === s.code
                  return (
                    <Fragment key={s.code}>
                    <tr data-testid="std-row" className={isOpen ? 'std-open' : undefined}>
                      <td className="code">{s.code}</td>
                      <td>《{s.name}》
                        {s.whole_abolished && <div className="small muted">不参与问答检索，可按条文号精确查询</div>}
                        {s.partial_deprecation && <div className="small muted">{s.partial_deprecation.count} 条强制性条文已被 {s.partial_deprecation.by} 自 {s.partial_deprecation.since} 起废止</div>}
                      </td>
                      <td><span className={st.cls}>{st.text}</span></td>
                      {timely && (
                        <td>
                          {n ? (
                            <button className="tag tag-outline std-notice-btn" data-testid="std-notice-tag" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : s.code)}>
                              {local ? '有新动态' : '有新动态 · 核对中'}
                            </button>
                          ) : <span className="muted small" data-testid="std-no-notice">无新动态</span>}
                        </td>
                      )}
                      <td className="eff num">{s.effective_date}</td>
                    </tr>
                    {isOpen && n && (
                      <tr data-testid="std-notice-detail" className="std-notice-row">
                        <td colSpan={timely ? 5 : 4}>
                          <div className="std-notice">
                            <strong>{n.title}</strong>
                            <span className="small muted num">{[n.change_type, n.published_date].filter(Boolean).join(' · ')}</span>
                            <a className="small" href={n.source_url} target="_blank" rel="noopener noreferrer" data-testid="std-notice-link">打开公告原文</a>
                            <span data-testid="std-notice-text">{local
                              ? '请核对后用新版 PDF 重新生成规范库（python -m retrieval.regbuild），重新生成后这条提示会自动消失。'
                              : '写入完成前，回答仍按当前收录的条文。'}</span>
                            {local && <button className="btn btn-secondary std-dismiss" data-testid="std-dismiss" onClick={() => dismiss(n.id)}>已处理，不再提示</button>}
                            {dismissErr && <span className="small" role="alert" data-testid="std-dismiss-err">{dismissErr}</span>}
                          </div>
                        </td>
                      </tr>
                    )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  )
}
