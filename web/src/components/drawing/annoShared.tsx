import { useVisibleEffect } from './Retained'
import { cachedDrawing, loadDrawing } from './cache'
// 审图批注的共用部分（前端打磨 11/08，由原 Revision.tsx 拆出）：读取批注数据、逐条反馈、颜色与文字。
// 只按接口字段渲染（GET .../annotations），不拼写、不改写结论。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, getDrawingAnnotations, setItemFeedback } from '../../api'
import type { DrawingAnnotations, FeedbackValue, RecheckVerdict, RevisionRow, TextPart } from '../../types'

export const ANNO_STATUSES = ['问题', '建议', '需核对'] as const
/** 批注框颜色（与批注 PDF / DXF 一致）：三档一律实线，只靠颜色区分；虚线只用于虚线修改建议 */
export const ANNO_COLOR: Record<string, string> = { 问题: '#d40000', 建议: '#f28000', 需核对: '#0040cc' }
export const SUGGEST_COLOR = '#b000b0'
export const FB_LABEL: Record<FeedbackValue, string> = { resolved: '已解决', unresolved: '未解决', disagree: '不认同（我认为没问题）', noted: '已备注' }
export const FB_SHORT: Record<FeedbackValue, string> = { resolved: '已解决', unresolved: '未解决', disagree: '不认同', noted: '已备注' }
export const isHandledValue = (v?: FeedbackValue | null): boolean => v === 'resolved' || v === 'disagree' || v === 'noted'
export const isRowHandled = (row?: { feedback?: { value?: FeedbackValue | null } | null } | null): boolean => isHandledValue(row?.feedback?.value)
export function ActionIcon({ kind }: { kind: 'resolved' | 'disagree' | 'comment' | 'list' | 'same' | 'only' | 'info' | 'trash' | 'undo' | 'edit' }) {
  const paths = { resolved: 'M5 12.5l4.5 4.5L19 7.5', disagree: 'M6 6l12 12M18 6L6 18', comment: 'M4 5h16v11H10l-4 4v-4H4z', list: 'M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01', same: 'M8 3h13v13H8zM8 8H3v13h13v-5', only: 'M12 4a8 8 0 1 0 0 16a8 8 0 1 0 0-16M12 10a2 2 0 1 0 0 4a2 2 0 1 0 0-4', info: 'M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M12 11v6M12 7h.01', trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 10v7M14 10v7', undo: 'M9 5l-5 5 5 5M4 10h10a5 5 0 0 1 0 10h-2', edit: 'M4 20l1-5L16 4l4 4L9 19zM14 6l4 4' }
  return <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[kind]} /></svg>
}
/** 下载按钮的顺序与文字（规则文档 V0.4 第三节）：批注 DXF、批注 PDF、修订清单 Excel / PDF */
export const DOWNLOADS: [string, string][] = [['annotations.dxf', '批注 DXF'], ['annotations.pdf', '批注 PDF'], ['checklist.xlsx', '修订清单 Excel'], ['checklist.pdf', '修订清单 PDF']]

/** 分段文字（前端打磨第三轮 Q5）：推测的类别浅色显示并加小字"推测"，不显示"?"；没有分段时显示原文字 */
export function GuessText({ parts, text, testId }: { parts?: TextPart[]; text: string; testId?: string }) {
  if (!parts?.length) return <span data-testid={testId}>{text}</span>
  return (
    <span data-testid={testId}>
      {parts.map((p, i) => (p.guess
        ? <span key={i} className="pl-guess" data-testid="text-guess">{p.text}<small className="pl-guess-tag">推测</small></span>
        : <span key={i}>{p.text}</span>))}
    </span>
  )
}

/** 复查标签：接口 labels 的键为 "规则编号|object_id" */
export const rowLabel = (labels: Record<string, RecheckVerdict> | undefined, r: RevisionRow) => labels?.[`${r.rule_id}|${r.object_id}`]

export type SendFeedback = (r: RevisionRow, v: FeedbackValue, note: string) => Promise<void>

/** 只比较字段避免模板重复，不改写显示文字；AI 标题不同于原文时仍可查看原文。 */
export function findingDetail(row: Partial<RevisionRow>) {
  const finding = row.finding || ''
  const title = row.brief || row.line2 || finding
  if (!finding || title === finding) return ''
  if (!row.brief && row.line2_source !== 'AI') {
    const compared = title.startsWith('请核对：') ? title.slice('请核对：'.length) : title
    if (compared.startsWith(finding)) return ''
  }
  return finding
}

/** 详细说明入口与反馈同排；合并浮窗未选单处或后台只读时也可独立查看。 */
export function FindingDetails({ row, children, testId, compact = false }: { row: Pick<RevisionRow, 'key'> & Partial<RevisionRow>; children?: React.ReactNode; testId?: string; compact?: boolean }) {
  const [open, setOpen] = useState(false)
  useEffect(() => setOpen(false), [row.key])
  const detail = findingDetail(row)
  return <div className="finding-details" data-anno-keep>
    <div className={'rev-fb' + (compact ? ' compact' : '')} data-testid={testId}>
      {children}
      {detail && <button className="btn btn-ghost btn-sm finding-info" title="详细说明" aria-label="详细说明" aria-expanded={open} data-testid="finding-toggle" onClick={() => setOpen(v => !v)}><ActionIcon kind="info" /></button>}
    </div>
    {detail && open && <div className="small muted finding-full" data-testid="finding-full">{detail}</div>}
  </div>
}

/** 读取某个判定版本的审图批注。通俗说明状态由"生成中"变为完成时重读（第二行换成生成的说明，保留当前选择）。 */
export function useAnnotations({ taskId, version, admin, enabled, explainStatus, context, reloadKey, onUnauthorized }: {
  taskId: string; version?: number; admin: boolean; enabled: boolean; explainStatus?: string; context?: boolean; reloadKey?: number; onUnauthorized?: () => void
}) {
  const [data, setData] = useState<DrawingAnnotations | null>(null)
  const loadedKey = useRef('')
  const [err, setErr] = useState('')
  useVisibleEffect(() => {
    if (!enabled) { setData(null); setErr(''); return }
    let alive = true
    const key = `${taskId}:${admin}:${version}`
    const same = loadedKey.current === key
    loadedKey.current = key
    setData(prev => cachedDrawing<DrawingAnnotations>(taskId, `${admin}:annotations:${version}`) ?? (same ? prev : null)); setErr('')
    loadDrawing(taskId, `${admin}:annotations:${version}`, () => getDrawingAnnotations(taskId, version, admin), true).then(d => { if (alive) setData(d) }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401 && onUnauthorized) { onUnauthorized(); return }
      setErr(e instanceof ApiError ? e.message : '网络异常，没有读取到审图批注，请重试。')
    })
    return () => { alive = false }
  }, [taskId, version, admin, enabled, onUnauthorized, context, reloadKey])

  const lastExplain = useRef(explainStatus)
  useEffect(() => {
    if (lastExplain.current === explainStatus) return
    lastExplain.current = explainStatus
    if (!enabled) return
    let alive = true
    loadDrawing(taskId, `${admin}:annotations:${version}`, () => getDrawingAnnotations(taskId, version, admin), true).then(d => { if (alive) setData(d) }).catch(() => { /* 保持当前内容，下次状态变化再读 */ })
    return () => { alive = false }
  }, [explainStatus, taskId, version, admin, enabled])

  const send = useCallback(async (r: RevisionRow, v: FeedbackValue, note: string) => {
    const got = await setItemFeedback(taskId, r, v, note)
    setData(d => d && ({
      ...d,
      feedback_counts: got.counts,
      rows: d.rows.map(x => x.key === r.key ? {
        ...x,
        feedback: {
          value: got.value,
          note: got.note,
          at: got.at,
          ...(got.proposal_status ? { proposal_status: got.proposal_status } : {}),
          ...(got.proposal !== undefined ? { proposal: got.proposal } : {}),
          ...(got.proposal_message ? { proposal_message: got.proposal_message } : {}),
        },
      } : x),
    }))
    return got
  }, [taskId])
  return { data, err, send }
}

/** 逐条反馈：已解决 / 未解决 / 不认同 / 已备注，同一条以最后一次为准；备注可单独保存，清空且未选 √ / × 时回到未解决。只读（管理后台）时只显示设计师的反馈。 */
export function FeedbackBox({ row, readOnly, onSend, compact = false, onDisagree }: { row: RevisionRow; readOnly: boolean; onSend: SendFeedback; compact?: boolean; onDisagree?: (note: string) => void }) {
  const savedNote = row.feedback?.note ?? ''
  const [note, setNote] = useState(savedNote)
  const [noteOpen, setNoteOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  useEffect(() => { setNote(savedNote) }, [savedNote])
  useEffect(() => { setNote(savedNote); setNoteOpen(false); setErr('') }, [row.key])
  const cur = row.feedback?.value
  if (readOnly) {
    return <FindingDetails row={row} compact={compact}><span className="small" data-testid="fb-readonly">设计师反馈：{cur ? FB_LABEL[cur] : '未反馈'}{row.feedback?.source === 'recheck' ? '（复查确认）' : row.feedback?.note ? `（${row.feedback.note}）` : ''}</span></FindingDetails>
  }
  const send = async (v: FeedbackValue, nextNote = note) => {
    setBusy(true); setErr('')
    try { await onSend(row, v, nextNote) } catch (e) { setErr(e instanceof ApiError ? e.message : '网络异常，反馈没有保存，请重试。') } finally { setBusy(false) }
  }
  const trimmed = note.trim()
  const savedTrimmed = savedNote.trim()
  const noteTargetValue = (): FeedbackValue | null => {
    if (cur === 'resolved' || cur === 'disagree') return note !== savedNote ? cur : null
    if (trimmed) return cur !== 'noted' || trimmed !== savedTrimmed ? 'noted' : null
    if (cur === 'noted') return 'unresolved'
    return null
  }
  const submitNote = () => {
    const v = noteTargetValue()
    if (!v) return
    void send(v, v === 'unresolved' ? '' : note)
  }
  const canSaveNote = noteTargetValue() !== null
  const commentActive = cur === 'noted' || Boolean(savedNote)
  const fbProp = row.feedback?.proposal
  const fbPropStatus = row.feedback?.proposal_status ?? (fbProp ? 'understood' : undefined)
  return (
    <div className={'rev-fb-wrap' + (compact ? ' compact' : '')} data-anno-keep>
      <FindingDetails row={row} testId="fb-box" compact={compact}>

        {(['resolved', 'disagree'] as FeedbackValue[]).map(v => (
          <button key={v} className={'btn btn-ghost btn-sm' + (cur === v ? ' fb-on' : '')} aria-pressed={cur === v} disabled={busy} data-fb="1" data-testid={`fb-${v}`}
            title={FB_LABEL[v]} aria-label={FB_SHORT[v]} onClick={() => { if (v === 'disagree' && cur !== v && onDisagree) onDisagree(note); else void send(cur === v ? 'unresolved' : v) }}><ActionIcon kind={v as 'resolved' | 'disagree'} /></button>
        ))}
        <button className={'btn btn-ghost btn-sm' + (commentActive ? ' fb-on' : '')} title="备注" aria-label="评论" aria-expanded={noteOpen} data-testid="fb-comment" onClick={() => setNoteOpen(o => !o)}><ActionIcon kind="comment" /></button>
        {noteOpen && <span className="rev-note-edit">
          <input className="premise-input rev-note" maxLength={200} placeholder="备注（可单独保存）" value={note} disabled={busy} data-testid="fb-note"
            onChange={e => setNote(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing && canSaveNote) {
                e.preventDefault()
                submitNote()
              }
            }}
            onBlur={e => {
              // 点反馈或保存按钮时由按钮提交，这里不重复提交
              if ((e.relatedTarget as HTMLElement | null)?.dataset?.fb) return
              if (canSaveNote) submitNote()
            }} />
          <button type="button" className="btn btn-secondary btn-sm rev-note-save" data-fb="1" data-testid="fb-note-save" disabled={busy || !canSaveNote} onClick={submitNote}>保存</button>
        </span>}
        {row.feedback?.source === 'recheck' && <span className="small muted" data-testid="fb-recheck">（复查确认）</span>}
        {err && <span className="small a-error" role="alert" data-testid="fb-error">{err}</span>}
      </FindingDetails>
      {!noteOpen && savedNote && (
        <div className="small muted rev-note-preview" data-testid="fb-note-preview">备注：{savedNote}</div>
      )}
      {fbPropStatus === 'understood' && fbProp && (
        <div className="small rev-fb-proposal is-ok" role="status" data-testid="fb-proposal-hint">
          系统理解为：{fbProp.understood_text || (fbProp.kind === 'waive' ? (fbProp.text || `${fbProp.rule_id || fbProp.category} 对此类不检查`) : fbProp.category)}（将作为核对口径，到「查看口径」点“生效”）
          {fbProp.can_apply === false && fbProp.reason && <span className="rev-fb-proposal-why"> · 当前暂不能生效：{fbProp.reason}</span>}
        </div>
      )}
      {fbPropStatus === 'none' && (
        <div className="small muted rev-fb-proposal is-none" role="status" data-testid="fb-proposal-hint">没有识别出口径，这条备注只作记录</div>
      )}
    </div>
  )
}


/** 由规则代码给出的来源标签；AI 说明仅在展开区显示。 */
export function ConclusionNotes({ row }: { row: { notes?: string[]; brief?: string; line2?: string; line2_source?: string } }) {
  return <><div data-testid="conclusion-notes" style={{ display: 'flex', flexWrap: 'wrap', gap: 4, margin: '4px 0' }}>{row.notes?.map(n => <span className="tag tag-neutral" key={n} style={{ background: '#eae7e7', color: '#605d5d', fontSize: 12, borderRadius: 3, padding: '1px 6px' }}>{n}</span>)}</div>
    {row.brief && row.line2_source === 'AI' && <p className="small muted" data-testid="conclusion-ai">{row.line2}</p>}</>
}
