import { useState } from 'react'
import { ApiError, applyPendingProposals, dismissPendingProposal } from '../../../api'
import type { ApplyProposalsResp, PendingProposal } from '../../../types'
import { Dlg } from '../../ProjectDialogs'
import { useStale } from '../stale'

interface Props {
  taskId: string
  proposals: PendingProposal[]
  onApplied: (res: ApplyProposalsResp) => void
  onDismissed: (proposalId: string) => void
  onClose: () => void
  onUnauthorized?: () => void
}

/** V0.9 第五节：点击顶栏"重新审查"打开的待生效口径提议确认弹窗；V0.10 兼容 kind="waive" 且"问题"提议须单独标红再勾一次确认 */
const needsFailConfirm = (p: PendingProposal) =>
  p.can_apply && p.kind === 'waive' && ((p.fail_count ?? 0) > 0 || p.original_status === '问题')

export function RejudgeDialog({ taskId, proposals, onApplied, onDismissed, onClose, onUnauthorized }: Props) {
  const stale = useStale()
  const [checked, setChecked] = useState<Set<string>>(() => new Set(proposals.filter(p => p.can_apply).map(p => p.id)))
  const [failConfirmed, setFailConfirmed] = useState<Set<string>>(() => new Set())
  const [busyId, setBusyId] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [err, setErr] = useState('')

  const selectedIds = proposals.filter(p => p.can_apply && checked.has(p.id)).map(p => p.id)
  const unconfirmedFail = proposals.some(p => checked.has(p.id) && needsFailConfirm(p) && !failConfirmed.has(p.id))

  const toggle = (id: string) => {
    setChecked(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }
  const toggleFail = (id: string) => {
    setFailConfirmed(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const dismiss = async (id: string) => {
    if (submitting || busyId) return
    setBusyId(id)
    setErr('')
    try {
      await dismissPendingProposal(taskId, id)
      setChecked(prev => {
        if (!prev.has(id)) return prev
        const next = new Set(prev)
        next.delete(id)
        return next
      })
      onDismissed(id)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setErr(e instanceof ApiError ? e.message : '忽略提议失败')
    } finally {
      setBusyId(null)
    }
  }

  const submit = async () => {
    if (!selectedIds.length || unconfirmedFail || submitting || busyId) return
    setSubmitting(true)
    setErr('')
    try {
      const confirmFailIds = selectedIds.filter(id => failConfirmed.has(id))
      const res = await applyPendingProposals(taskId, {
        proposal_ids: selectedIds,
        ...(confirmFailIds.length ? { confirm_fail_ids: confirmFailIds } : {}),
        ...(stale.base != null ? { base_version: stale.base } : {}),
      })
      onApplied(res)
    } catch (e) {
      if (stale.report(e)) { onClose(); return }
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setErr(e instanceof ApiError ? e.message : '重新审查失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dlg label="生效口径建议" testId="rejudge-dialog" onEsc={() => { if (!submitting && !busyId) onClose() }} width={640}>
      <div className="dh">
        <h3>生效口径建议</h3>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onClose} disabled={submitting || !!busyId}>关闭</button>
      </div>
      <div className="body rj-body">
        {proposals.length === 0 ? (
          <p className="muted">当前没有待生效的口径提议。</p>
        ) : (
          <ul className="rj-list" data-testid="rj-list">
            {proposals.map(p => {
              const failNeed = needsFailConfirm(p)
              return (
              <li
                key={p.id}
                className={`rj-item${p.can_apply ? '' : ' disabled'}${failNeed ? ' rj-item-fail' : ''}`}
                data-testid={`rj-item-${p.id}`}
                data-can-apply={p.can_apply ? '1' : '0'}
              >
                <div className="rj-item-body">
                  <label className="rj-row">
                    <input
                      type="checkbox"
                      checked={p.can_apply && checked.has(p.id)}
                      disabled={!p.can_apply || submitting || !!busyId}
                      data-testid={`rj-check-${p.id}`}
                      onChange={() => toggle(p.id)}
                    />
                    <div className="rj-main">
                      <div className="rj-target">
                        <strong>{p.target_place || p.label || p.object_id}</strong>
                        <span className="rj-arrow">
                          {p.kind === 'waive'
                            ? ` → 不适用：${p.text || p.category}`
                            : p.kind === 'door'
                              ? ` → 门一侧记为「${p.category}」`
                              : ` → 记为「${p.category}」`}
                        </span>
                      </div>
                      {p.understood_text && (
                        <div className="rj-understood small" data-testid={`rj-understood-${p.id}`}>
                          系统理解为：{p.understood_text}
                        </div>
                      )}
                      <div className="rj-meta small muted">
                        <span>{p.source_label || (p.source_type === 'feedback' ? '问题清单备注' : `评论 #${p.comment_no}`)}</span>
                        {p.author?.username && <span> · {p.author.username}</span>}
                        {p.summary && <span>：「{p.summary}」</span>}
                      </div>
                      {!p.can_apply && p.reason && (
                        <div className="rj-reason" data-testid={`rj-reason-${p.id}`}>{p.reason}</div>
                      )}
                    </div>
                  </label>
                  {failNeed && checked.has(p.id) && (
                    <div className="rj-fail-warn" role="alert" data-testid={`rj-fail-warn-${p.id}`}>
                      <div>{p.fail_warning || `将把 ${p.fail_count || 1} 处强制性条文问题改为未发现问题`}</div>
                      <label className="rj-fail-check">
                        <input
                          type="checkbox"
                          checked={failConfirmed.has(p.id)}
                          disabled={submitting || !!busyId}
                          data-testid={`rj-fail-confirm-${p.id}`}
                          onChange={() => toggleFail(p.id)}
                        />
                        <span>我已核对并确认将上述强制性条文问题改为未发现问题</span>
                      </label>
                    </div>
                  )}
                </div>
                {!p.can_apply && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm rj-dismiss"
                    data-testid={`rj-dismiss-${p.id}`}
                    disabled={submitting || !!busyId}
                    onClick={() => void dismiss(p.id)}
                  >
                    {busyId === p.id ? '忽略中…' : '忽略'}
                  </button>
                )}
              </li>
              )
            })}
          </ul>
        )}
        <p className="small muted rj-notice" data-testid="rj-notice">评论里的普通文字不会改变审查结论，只有勾选的核对口径会生效</p>
        {err && <p className="err" role="alert" data-testid="rj-err">{err}</p>}
      </div>
      <div className="rj-foot">
        <button type="button" className="btn btn-secondary" data-testid="rj-cancel" disabled={submitting || !!busyId} onClick={onClose}>取消</button>
        <button
          type="button"
          className="btn btn-primary"
          data-testid="rj-confirm"
          disabled={submitting || !!busyId || selectedIds.length === 0 || unconfirmedFail}
          onClick={() => void submit()}
        >
          {submitting ? '正在生效…' : `确认生效（${selectedIds.length}）`}
        </button>
      </div>
    </Dlg>
  )
}
