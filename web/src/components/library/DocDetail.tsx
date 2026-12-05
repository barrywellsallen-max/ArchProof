// 文件详情：规范信息（可改）、与官方库的关系提示、处理进度；待确认时显示识别结果（目录、条文数、疑似异常页、条文预览）并在确认后才进入检索；
// 可用后可浏览目录与条文。提示、状态、错误文字一律取接口字段。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, libConfirm, libDelete, libDoc, libPatch, libReocr, libRetry } from '../../api'
import { formatClock, isActiveStatus, pollMs } from '../../library/context'
import type { LibDoc, LibInfo, LibSpecInfo } from '../../types'
import { IconWarn } from '../Icons'
import { ClauseBrowser } from './ClauseBrowser'
import { ClauseItem, DeleteConfirm, ProgressLine, StatusTag, codeLacksYear, errText } from './common'

type Draft = Partial<LibSpecInfo>

export function DocDetail({ docId, info, onBack, onChanged, onUnauthorized }: {
  docId: string
  info: LibInfo
  onBack: () => void
  onChanged: () => void
  onUnauthorized: () => void
}) {
  const [doc, setDoc] = useState<LibDoc | null>(null)
  const [missing, setMissing] = useState(false)
  const [loadErr, setLoadErr] = useState('')
  const [draft, setDraft] = useState<Draft>({})
  const [saveErr, setSaveErr] = useState('')
  const [saving, setSaving] = useState(false)
  const [confirmErr, setConfirmErr] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [browse, setBrowse] = useState(false)
  const [tocOpen, setTocOpen] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [delBusy, setDelBusy] = useState(false)
  const [delErr, setDelErr] = useState('')
  const [retryErr, setRetryErr] = useState('')
  const [reocrBusy, setReocrBusy] = useState<number | null>(null)
  const [reocrErr, setReocrErr] = useState('')
  const prevStatus = useRef<string | null>(null)
  const cb = useRef({ onChanged, onUnauthorized })
  cb.current = { onChanged, onUnauthorized }

  const fail = useCallback((e: unknown): boolean => {
    if (e instanceof ApiError && e.status === 401) { cb.current.onUnauthorized(); return true }
    return false
  }, [])

  const load = useCallback(() => {
    libDoc(docId).then(d => {
      setLoadErr(''); setDoc(d)
      if (prevStatus.current && prevStatus.current !== d.status) cb.current.onChanged()      // 状态流转：让外层刷新 /info
      prevStatus.current = d.status
    }).catch(e => {
      if (fail(e)) return
      if (e instanceof ApiError && e.status === 404) { setMissing(true); return }
      setLoadErr(errText(e, '网络异常，没有读取到文件，请重试。'))
    })
  }, [docId, fail])

  useEffect(() => { setDoc(null); setMissing(false); setDraft({}); prevStatus.current = null; load() }, [docId, load])

  const active = !!doc && isActiveStatus(doc.status)
  useEffect(() => {
    if (!active) return
    const t = setInterval(load, pollMs(info.poll_interval_s))
    return () => clearInterval(t)
  }, [active, load, info.poll_interval_s])

  if (missing) {
    return (
      <div className="lib-detail" data-testid="lib-detail">
        <button className="btn btn-ghost lib-back" data-testid="lib-back" onClick={onBack}>← 返回我的规范库</button>
        <div className="box" role="alert" data-testid="lib-missing"><div style={{ lineHeight: 1.85 }}>没有这个文件，或文件已删除。</div></div>
      </div>
    )
  }
  if (!doc) {
    return (
      <div className="lib-detail" data-testid="lib-detail">
        <button className="btn btn-ghost lib-back" data-testid="lib-back" onClick={onBack}>← 返回我的规范库</button>
        {loadErr
          ? <div className="a-error" role="alert">{loadErr}<button className="btn btn-ghost" onClick={load}>重试</button></div>
          : <div className="muted small" role="status" data-testid="lib-detail-loading">正在读取……</div>}
      </div>
    )
  }

  const isReadonly = !!doc.readonly
  const val = (k: keyof LibSpecInfo) => draft[k] ?? doc.info[k]
  const changed = (['name', 'code', 'implement_date'] as const).filter(k => draft[k] !== undefined && draft[k] !== doc.info[k])
  const canEdit = !isReadonly && !!doc.actions?.edit && !saving
  const review = isReadonly ? null : doc.review
  const showReview = !isReadonly && !!review && (doc.status === 'pending_confirm' || doc.status === 'ready')

  const save = async () => {
    if (!changed.length) return
    setSaving(true); setSaveErr('')
    try {
      const patch: Draft = {}
      for (const k of changed) patch[k] = draft[k]!
      const d = await libPatch(doc.doc_id, patch)      // 改完要重建索引：状态回到排队中，轮询到处理完
      setDoc(d); setDraft({}); prevStatus.current = d.status
      onChanged()
    } catch (e) {
      if (!fail(e)) setSaveErr(errText(e))
    } finally { setSaving(false) }
  }

  const confirm = async () => {
    setConfirming(true); setConfirmErr('')
    try {
      const d = await libConfirm(doc.doc_id)
      setDoc(d); prevStatus.current = d.status
      onChanged()
    } catch (e) {
      if (fail(e)) return
      setConfirmErr(errText(e))
      load()
    } finally { setConfirming(false) }
  }

  const retry = async () => {
    setRetryErr('')
    try { const d = await libRetry(doc.doc_id); setDoc(d); prevStatus.current = d.status; onChanged() } catch (e) { if (!fail(e)) setRetryErr(errText(e)) }
  }

  // 重新识别这一页（11/06）：文件回到排队中，轮询到处理完后回到原状态
  const reocr = async (page: number) => {
    setReocrBusy(page); setReocrErr('')
    try { const d = await libReocr(doc.doc_id, page); setDoc(d); prevStatus.current = d.status; onChanged() } catch (e) { if (!fail(e)) setReocrErr(errText(e)) } finally { setReocrBusy(null) }
  }
  const canReocr = !isReadonly && !!doc.actions?.reocr && !active
  const reocrBtn = (page: number) => canReocr && (
    <button className="btn btn-ghost btn-sm lib-reocr" title={info.texts.reocr_hint} disabled={reocrBusy !== null}
      data-testid="lib-reocr" data-page={page} onClick={() => reocr(page)}>
      {reocrBusy === page ? '正在提交……' : (info.texts.reocr_button || '重新识别这一页')}
    </button>
  )

  const remove = async () => {
    setDelBusy(true); setDelErr('')
    try { await libDelete(doc.doc_id); onChanged(); onBack() } catch (e) { if (!fail(e)) setDelErr(errText(e)); setDelBusy(false) }
  }

  const c = review?.counts
  const notices = doc.notices ?? []
  return (
    <div className="lib-detail" data-testid="lib-detail" data-status={doc.status} data-readonly={isReadonly ? '1' : undefined}>
      <button className="btn btn-ghost lib-back" data-testid="lib-back" onClick={onBack}>← 返回我的规范库</button>

      <div className="lib-detail-head">
        <h2 className="lib-detail-title" data-testid="lib-detail-title">{doc.info.name || doc.file_name || ''}</h2>
        {isReadonly ? (
          <span className="tag lib-shared-badge" data-testid="lib-shared-badge">
            {doc.uploader?.username || '项目成员'} 上传 · 共享到本项目
          </span>
        ) : (
          <StatusTag doc={doc} />
        )}
      </div>
      {isReadonly ? (
        <div className="small muted num lib-doc-meta" data-testid="lib-readonly-meta">
          <span data-testid="lib-detail-code">{doc.info.code || '编号未识别'}</span>
          {doc.info.implement_date && <span>实施日期 {doc.info.implement_date}</span>}
          {doc.clause_count > 0 && <span>{doc.clause_count} 条</span>}
        </div>
      ) : (
        <div className="small muted num lib-doc-meta">
          {doc.file_name && <span>{doc.file_name}</span>}
          {doc.pages != null && <span>{doc.pages} 页</span>}
          {doc.created_at != null && <span>上传于 {formatClock(doc.created_at)}</span>}
          {doc.confirmed_at && <span>确认于 {formatClock(doc.confirmed_at)}</span>}
        </div>
      )}

      {!isReadonly && active && <ProgressLine doc={doc} />}
      {!isReadonly && doc.status === 'failed' && (
        <div className="box" role="alert" data-testid="lib-failed">
          <div style={{ lineHeight: 1.85 }} data-testid="lib-doc-error">{doc.error}</div>
          {retryErr && <div className="a-error" role="alert">{retryErr}</div>}
          {doc.actions?.retry && <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} data-testid="lib-retry" onClick={retry}>重试</button>}
        </div>
      )}

      {notices.length > 0 && (
        <div className="lib-notices" data-testid="lib-notices">
          {notices.map((n, i) => <div key={i} className="warn" data-testid="lib-notice"><IconWarn /><span>{n}</span></div>)}
        </div>
      )}

      {!isReadonly && doc.status !== 'failed' && (
        <section className="lib-info" data-testid="lib-info">
          <div className="section-head"><h3 style={{ fontSize: 19 }}>规范信息</h3><span className="rule" />{doc.status === 'pending_confirm' && <span className="small muted">可修改</span>}</div>
          <label className="lib-field"><span>规范名称</span>
            <input className="input" value={val('name')} disabled={!canEdit} maxLength={60} data-testid="lib-name" onChange={e => setDraft(d => ({ ...d, name: e.target.value }))} /></label>
          <label className={'lib-field' + (doc.needs_code ? ' need' : '')}><span>规范编号</span>
            <input className="input" value={val('code')} disabled={!canEdit} data-testid="lib-code" aria-invalid={doc.needs_code || undefined}
              placeholder={doc.needs_code ? '例如 GB 50096-2011' : undefined} onChange={e => setDraft(d => ({ ...d, code: e.target.value }))} />
            {doc.needs_code && <span className="lib-need-code" role="alert" data-testid="lib-code-required">{info.texts.code_required}</span>}
            {codeLacksYear(val('code')) && <span className="lib-year-hint" role="status" data-testid="lib-code-year-hint">建议补全年份，便于判断时效</span>}
          </label>
          <label className="lib-field"><span>实施日期</span>
            <input className="input" type="date" value={val('implement_date')} disabled={!canEdit} data-testid="lib-date" onChange={e => setDraft(d => ({ ...d, implement_date: e.target.value }))} /></label>
          {saveErr && <div className="a-error" role="alert" data-testid="lib-save-error">{saveErr}</div>}
          {doc.actions?.edit && (
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <button className="btn btn-secondary" disabled={!changed.length || saving} data-testid="lib-save" onClick={save}>{saving ? '正在保存……' : '保存修改'}</button>
              {changed.length > 0 && <button className="btn btn-ghost" onClick={() => setDraft({})}>放弃修改</button>}
            </div>
          )}
        </section>
      )}

      {showReview && review && c && (
        <section className="lib-review" data-testid="lib-review">
          <div className="section-head"><h3 style={{ fontSize: 19 }}>识别结果</h3><span className="rule" /></div>
          {doc.status === 'pending_confirm' && <div className="lib-hint" data-testid="lib-confirm-hint">{info.texts.confirm_hint}</div>}
          {!!review.incomplete_text && (
            <div className="warn lib-incomplete" role="alert" data-testid="lib-incomplete"><IconWarn /><span>{review.incomplete_text}</span></div>
          )}

          <div className="lib-stats num" data-testid="lib-stats">
            <div><b data-testid="lib-clause-count">{review.clause_count}</b><span>条文数</span></div>
            <div><b>{c.pages_text}</b><span>文字层页数</span></div>
            <div><b data-testid="lib-ocr-pages">{c.pages_ocr}</b><span>OCR 页数</span></div>
            <div><b>{c.figure_shots}</b><span>表格截图</span></div>
          </div>
          {c.excluded_pages.length > 0 && <div className="small muted" data-testid="lib-excluded">已排除的条文说明页：第 {c.excluded_pages.join('、')} 页</div>}

          <div className="lib-suspect" data-testid="lib-suspect">
            <h4>疑似识别异常的页（{review.suspect_pages.length}）</h4>
            {review.suspect_pages.length === 0
              ? <div className="small muted" data-testid="lib-suspect-none">未发现疑似识别异常的页。</div>
              : <ul>{review.suspect_pages.map(p => <li key={p.page} data-testid="lib-suspect-page"><b className="num">第 {p.page} 页</b>　{p.reasons.join('；')}{reocrBtn(p.page)}</li>)}</ul>}
            {review.reocr && (
              <div className="small muted" data-testid="lib-reocr-left">
                {info.texts.reocr_hint ? info.texts.reocr_hint + '。' : ''}本文件还可重新识别 {review.reocr.remaining} 次（共 {review.reocr.limit} 次）。
              </div>
            )}
            {reocrErr && <div className="a-error" role="alert" data-testid="lib-reocr-error">{reocrErr}</div>}
            {review.reocr && review.reocr.history.length > 0 && (
              <ul className="small muted" data-testid="lib-reocr-history">
                {review.reocr.history.map((h, i) => (
                  <li key={i}>第 {h.page} 页已重新识别：{h.adopted ? `采用新结果（${h.before} 字 → ${h.after} 字）` : `新结果不比原结果完整，保留原结果（${h.before} 字）`}</li>
                ))}
              </ul>
            )}
          </div>

          {review.toc_check?.has_toc && (
            <div className="lib-toc-check" data-testid="lib-toc-check">
              <h4>与目次核对</h4>
              {review.toc_check.missing.length === 0 && review.toc_check.title_mismatch.length === 0
                ? <div className="small muted" data-testid="lib-toc-check-ok">目次中的章、节与附录都已识别。</div>
                : <ul>
                  {review.toc_check.missing.map(m => (
                    <li key={m.kind + m.id} data-testid="lib-toc-missing">{m.text}{m.page_est ? reocrBtn(m.page_est) : null}</li>
                  ))}
                  {review.toc_check.title_mismatch.map(m => <li key={'t' + m.kind + m.id} data-testid="lib-toc-mismatch">{m.text}</li>)}
                </ul>}
              {review.toc_check.per_chapter.length > 0 && (
                <details data-testid="lib-toc-per-chapter"><summary className="small">按目次逐章的条文数</summary>
                  <ul className="small num">{review.toc_check.per_chapter.map(c => (
                    <li key={c.kind + c.id}>{c.kind === '附录' ? `附录 ${c.id}` : `第 ${c.id} 章`}　{c.title}：{c.in_body ? `${c.clauses} 条` : '正文未识别'}</li>
                  ))}</ul>
                </details>
              )}
            </div>
          )}

          <div>
            <button className="btn btn-ghost" aria-expanded={tocOpen} data-testid="lib-toc-toggle" onClick={() => setTocOpen(o => !o)}>
              {tocOpen ? '收起' : '展开'}章节目录（{review.toc.length} 章）
            </button>
            {tocOpen && (
              <ul className="lib-toc" data-testid="lib-toc">
                {review.toc.map(ch => (
                  <li key={ch.编号 + ch.标题}>
                    <span data-testid="lib-toc-chapter"><b className="num">{ch.编号}</b>　{ch.标题}</span>
                    {ch.节.length > 0 && <ul>{ch.节.map(s => <li key={s.编号} data-testid="lib-toc-section"><span className="num">{s.编号}</span>　{s.标题}</li>)}</ul>}
                  </li>
                ))}
              </ul>
            )}
          </div>

          {review.preview.length > 0 && (
            <div className="lib-preview" data-testid="lib-preview">
              <h4>条文预览</h4>
              {review.preview.map(p => <ClauseItem key={p.record_id} c={p} />)}
            </div>
          )}
        </section>
      )}

      {!isReadonly && doc.status === 'pending_confirm' && (
        <div className="lib-confirm" data-testid="lib-confirm-box">
          {doc.needs_code && <div className="warn" role="alert" data-testid="lib-confirm-need-code"><IconWarn /><span>{info.texts.code_required}</span></div>}
          {confirmErr && <div className="a-error" role="alert" data-testid="lib-confirm-error">{confirmErr}</div>}
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <button className="btn btn-primary" disabled={!doc.actions?.confirm || confirming} data-testid="lib-confirm" onClick={confirm}>
              {confirming ? '正在确认……' : '确认可用'}
            </button>
            {!!review?.incomplete_text && <span className="small lib-incomplete-hint" data-testid="lib-confirm-incomplete">{info.texts.incomplete_confirm_hint || '缺失部分不会被检索到'}</span>}
          </div>
        </div>
      )}

      {isReadonly ? (
        <section className="lib-review" data-testid="lib-shared-clauses">
          <div className="section-head"><h3 style={{ fontSize: 19 }}>已识别条文</h3><span className="rule" /></div>
          <ClauseBrowser docId={doc.doc_id} onUnauthorized={onUnauthorized} readonly />
        </section>
      ) : (
        <>
          {doc.actions?.view && (
            <div>
              <button className="btn btn-secondary" aria-expanded={browse} data-testid="lib-browse-toggle" onClick={() => setBrowse(b => !b)}>
                {browse ? '收起条文' : `浏览全部条文${doc.clause_count ? `（${doc.clause_count} 条）` : ''}`}
              </button>
              {browse && <ClauseBrowser docId={doc.doc_id} onUnauthorized={onUnauthorized} />}
            </div>
          )}

          <div className="lib-danger">
            {deleting
              ? <DeleteConfirm text={info.texts.delete_confirm} busy={delBusy} error={delErr} onCancel={() => { setDeleting(false); setDelErr('') }} onConfirm={remove} />
              : <button className="btn btn-ghost" data-testid="lib-delete" onClick={() => setDeleting(true)}>删除这个文件</button>}
          </div>
        </>
      )}
    </div>
  )
}
