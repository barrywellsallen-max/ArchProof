// 审图批注的共用部分（前端打磨 11/08，由原 Revision.tsx 拆出）：读取批注数据、逐条反馈、颜色与文字。
// 只按接口字段渲染（GET .../annotations），不拼写、不改写结论。
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, getDrawingAnnotations, setItemFeedback } from '../../api'
import type { DrawingAnnotations, FeedbackValue, RecheckVerdict, RevisionRow, TextPart } from '../../types'

export const ANNO_STATUSES = ['问题', '建议', '需核对'] as const
/** 批注框颜色（与批注 PDF / DXF 一致）：三档一律实线，只靠颜色区分；虚线只用于虚线修改建议 */
export const ANNO_COLOR: Record<string, string> = { 问题: '#d40000', 建议: '#f28000', 需核对: '#0040cc' }
export const SUGGEST_COLOR = '#b000b0'
export const FB_LABEL: Record<FeedbackValue, string> = { resolved: '已解决', unresolved: '未解决', disagree: '不认同（我认为没问题）' }
export const FB_SHORT: Record<FeedbackValue, string> = { resolved: '已解决', unresolved: '未解决', disagree: '不认同' }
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

/** 读取某个判定版本的审图批注。通俗说明状态由"生成中"变为完成时重读（第二行换成生成的说明，保留当前选择）。 */
export function useAnnotations({ taskId, version, admin, enabled, explainStatus, onUnauthorized }: {
  taskId: string; version?: number; admin: boolean; enabled: boolean; explainStatus?: string; onUnauthorized?: () => void
}) {
  const [data, setData] = useState<DrawingAnnotations | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    if (!enabled) { setData(null); setErr(''); return }
    let alive = true
    setData(null); setErr('')
    getDrawingAnnotations(taskId, version, admin).then(d => { if (alive) setData(d) }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401 && onUnauthorized) { onUnauthorized(); return }
      setErr(e instanceof ApiError ? e.message : '网络异常，没有读取到审图批注，请重试。')
    })
    return () => { alive = false }
  }, [taskId, version, admin, enabled, onUnauthorized])

  const lastExplain = useRef(explainStatus)
  useEffect(() => {
    if (lastExplain.current === explainStatus) return
    lastExplain.current = explainStatus
    if (!enabled) return
    let alive = true
    getDrawingAnnotations(taskId, version, admin).then(d => { if (alive) setData(d) }).catch(() => { /* 保持当前内容，下次状态变化再读 */ })
    return () => { alive = false }
  }, [explainStatus, taskId, version, admin, enabled])

  const send: SendFeedback = useCallback(async (r, v, note) => {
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
  }, [taskId])
  return { data, err, send }
}

/** 逐条反馈：已解决 / 未解决 / 不认同，同一条以最后一次为准；备注选填。只读（管理后台）时只显示设计师的反馈。 */
export function FeedbackBox({ row, readOnly, onSend, compact = false }: { row: RevisionRow; readOnly: boolean; onSend: SendFeedback; compact?: boolean }) {
  const [note, setNote] = useState(row.feedback?.note ?? '')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  useEffect(() => { setNote(row.feedback?.note ?? '') }, [row.feedback?.note])
  const cur = row.feedback?.value
  if (readOnly) {
    return <div className="rev-fb small" data-testid="fb-readonly">设计师反馈：{cur ? FB_LABEL[cur] : '未反馈'}{row.feedback?.source === 'recheck' ? '（复查确认）' : row.feedback?.note ? `（${row.feedback.note}）` : ''}</div>
  }
  const send = async (v: FeedbackValue) => {
    setBusy(true); setErr('')
    try { await onSend(row, v, note) } catch (e) { setErr(e instanceof ApiError ? e.message : '网络异常，反馈没有保存，请重试。') } finally { setBusy(false) }
  }
  const fbProp = row.feedback?.proposal
  const fbPropStatus = row.feedback?.proposal_status ?? (fbProp ? 'understood' : undefined)
  return (
    <div className={'rev-fb-wrap' + (compact ? ' compact' : '')} data-anno-keep>
      <div className={'rev-fb' + (compact ? ' compact' : '')} data-testid="fb-box">
        <span className="small muted">处理结果</span>
        {(Object.keys(FB_LABEL) as FeedbackValue[]).map(v => (
          <button key={v} className={'btn btn-ghost btn-sm' + (cur === v ? ' fb-on' : '')} aria-pressed={cur === v} disabled={busy} data-fb="1" data-testid={`fb-${v}`}
            title={FB_LABEL[v]} onClick={() => send(v)}>{compact ? FB_SHORT[v] : FB_LABEL[v]}</button>
        ))}
        <input className="premise-input rev-note" maxLength={200} placeholder="备注（选填）" value={note} disabled={busy} data-testid="fb-note"
          onChange={e => setNote(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && cur && note !== (row.feedback?.note ?? '')) {
              e.preventDefault()
              void send(cur)
            }
          }}
          onBlur={e => {
            // 点反馈按钮时备注随按钮一起提交，这里不重复提交
            if ((e.relatedTarget as HTMLElement | null)?.dataset?.fb) return
            if (cur && note !== (row.feedback?.note ?? '')) void send(cur)
          }} />
        {row.feedback?.source === 'recheck' && <span className="small muted" data-testid="fb-recheck">（复查确认）</span>}
        {err && <span className="small a-error" role="alert" data-testid="fb-error">{err}</span>}
      </div>
      {!cur && note.trim() && (
        <div className="small muted rev-fb-proposal" data-testid="fb-note-guide">填好备注后请点上方“已解决 / 未解决 / 不认同”保存</div>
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
