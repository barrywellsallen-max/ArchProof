import { useVisibleEffect } from '../Retained'
// 评论标注与画笔标注的画布层与评论卡片（阶段 3 任务 ④，画板 Ⓓ 的"评论标注 / 画笔标注"；取代图纸助手对话框）。
// - 评论标注：选中工具后在画布上点一处 → 出现可拖动的输入气泡 → 发送后变成带序号的图钉；点图钉展开评论串（用户的话、Agent 的回答、进度与停止 / 重新生成、串内回复）。
// - 画笔标注：按住拖动画出一条线（屏幕上平滑，存世界坐标，超过 500 点抽稀），松开后在线的末端出现输入气泡；线条随评论保存，图钉放在线的末端。
// - 回答一律用结构化渲染组件（AnswerView），与规范检索窗口一致，前端不拼写；评论对应的检查对象由后端按位置找，前端只显示。
// 图钉优先让开批注编号（avoid：批注编号标签的屏幕矩形，由 ResultCanvas 按 MarkLayer 的 layoutLabels 结果换算）。
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { copyTextOf, type AsstMsg } from '../../../chatMsgs'
import { Avatar } from '../../../collab'
import { fmtMDHM } from '../../../format'
import { KeyNotice, useLocalMode } from '../../../localMode'
import { go, RULES_HASH, rulesHash } from '../../../route'
import type { Box4, CommentAnchor, CommentMyRule, Me, RuleProposal } from '../../../types'
import { AnswerView } from '../../AnswerView'
import { FeedbackBar, type Fb } from '../../Feedback'
import { IconSend, IconTrash, IconX } from '../../Icons'
import type { CanvasApi } from '../canvas/PlanCanvas'
import { ReviseButton } from '../Recheck'
import { MAX_STROKE_POINTS, nudgePins, PIN_R, pinPoint, smoothPath, thin, viewIdAt, type Rect } from './commentsModel'
import type { Thread } from './useComments'

/** 还没发送的评论：点（评论标注）或一条线（画笔标注）；坐标是世界坐标 */
export interface Draft { kind: 'point' | 'stroke'; x: number; y: number; view_id: string | null; stroke?: [number, number][] }

export interface CommentActions {
  send: (key: string, text: string, opts?: { regenerateOf?: string }) => Promise<void>
  begin: (anchor: CommentAnchor, text: string) => string
  stop: () => void
  remove?: (key: string) => Promise<void>
  undoChange?: (key: string, changeId: string) => Promise<void>
  setFb: (key: string, msgId: string, fb: Fb) => void
  busy: boolean
  noQuota: boolean
  me: Me
  /** 阶段 5：共享项目里的图纸窗口，评论按作者显示（作者头像与用户名、Agent 的回复归提问的人）；其他情况不显示任何作者 */
  shared?: boolean
  projectOwner?: boolean
  onUnauthorized: () => void
  onOpenProposal?: (p: RuleProposal) => void
  taskId: string
}

const mine = (me: Me) => (me.uid ? { uid: me.uid, username: me.username ?? '' } : null)
const HINT_NEW = '写一句话，Agent 会在这条评论下回复。'

/** 浮在画布上的卡片：默认在锚点（屏幕坐标）右侧，右边放不下换到左边，不超出画布；按住空白处可拖动（拖过后不再跟随锚点） */
function Floating({ at, size, testId, label, resetKey, children }: { at: [number, number]; size: { w: number; h: number }; testId: string; label: string; resetKey: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  const [auto, setAuto] = useState<{ left: number; top: number } | null>(null)
  const [manual, setManual] = useState<{ left: number; top: number } | null>(null)
  const drag = useRef<{ id: number; sx: number; sy: number; ol: number; ot: number } | null>(null)
  useEffect(() => { setManual(null) }, [resetKey])
  const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi))
  useLayoutEffect(() => {
    const el = ref.current
    if (!el || size.w <= 0) return
    el.style.maxHeight = `${Math.max(180, size.h - 12)}px`
    const w = el.offsetWidth, h = el.offsetHeight
    let left = at[0] + PIN_R + 10
    if (left + w > size.w - 4) left = at[0] - PIN_R - 10 - w
    const top = clamp(at[1] - 18, 4, size.h - h - 4)
    left = clamp(left, 4, size.w - w - 4)
    setAuto(a => (a && a.left === left && a.top === top ? a : { left, top }))
  })
  const onDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || (e.target as HTMLElement).closest('button, select, input, textarea, a, label, .cm-msgs')) return
    const el = ref.current
    if (!el) return
    e.preventDefault()
    drag.current = { id: e.pointerId, sx: e.clientX, sy: e.clientY, ol: el.offsetLeft, ot: el.offsetTop }
    el.setPointerCapture?.(e.pointerId)
  }
  const onMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current, el = ref.current
    if (!d || d.id !== e.pointerId || !el) return
    setManual({ left: clamp(d.ol + e.clientX - d.sx, 4, size.w - el.offsetWidth - 4), top: clamp(d.ot + e.clientY - d.sy, 4, size.h - el.offsetHeight - 4) })
  }
  const onUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (drag.current?.id === e.pointerId) { drag.current = null; try { ref.current?.releasePointerCapture(e.pointerId) } catch { /* 已释放 */ } }
  }
  const pos = manual ?? auto
  return (
    <div ref={ref} className="cm-card" role="dialog" aria-label={label} title="按住卡片空白处可拖动" data-nopan="1" data-testid={testId} data-dragged={manual ? '1' : undefined}
      style={{ left: pos?.left ?? 0, top: pos?.top ?? 0, visibility: pos ? 'visible' : 'hidden' }}
      onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}>
      {children}
    </div>
  )
}

/** 输入框 + 发送按钮；Enter 发送（Shift+Enter 换行，输入法组字中不发送） */
function Composer({ value, onChange, onSend, disabled, placeholder, testPrefix, autoFocus }: {
  value: string; onChange: (v: string) => void; onSend: () => void; disabled: boolean; placeholder: string; testPrefix: string; autoFocus?: boolean
}) {
  const area = useRef<HTMLTextAreaElement>(null)
  useEffect(() => { if (autoFocus) area.current?.focus() }, [autoFocus])
  const grow = (el: HTMLTextAreaElement) => { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 110) + 'px' }
  return (
    <div className="composer cm-composer">
      <textarea ref={area} rows={2} value={value} maxLength={500} placeholder={placeholder} aria-label={placeholder} data-testid={`${testPrefix}-input`}
        onChange={e => { onChange(e.target.value); grow(e.target) }}
        onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (value.trim() && !disabled) onSend() } }} />
      <button type="button" className="btn btn-primary btn-icon" aria-label="发送" data-testid={`${testPrefix}-send`} disabled={!value.trim() || disabled} onClick={onSend}><IconSend /></button>
    </div>
  )
}

function QuotaNote({ me, noQuota }: { me: Me; noQuota: boolean }) {
  return (
    <>
      {noQuota && <div className="queue-note" data-testid="cm-quota-banner" role="status">今天的提问次数已用完（每天最多 {me.daily_limit} 条），北京时间明天零点恢复。</div>}
      <KeyNotice />
      <div className="composer-note"><span data-testid="cm-quota">对话按问答次数计 · {me.remaining === null ? '问答不限次数' : `今日还可提问 ${Math.max(0, me.remaining)} 条`}</span></div>
    </>
  )
}

function DraftCard({ draft, at, size, act, onClose, onSent }: { draft: Draft; at: [number, number]; size: { w: number; h: number }; act: CommentActions; onClose: () => void; onSent: (key: string) => void }) {
  const [text, setText] = useState('')
  const { keysMissing } = useLocalMode()
  const disabled = act.busy || act.noQuota || keysMissing
  const submit = () => {
    const a: CommentAnchor = { view_id: draft.view_id, x: draft.x, y: draft.y, kind: draft.kind, ...(draft.stroke ? { stroke: draft.stroke } : {}) }
    onSent(act.begin(a, text))
  }
  return (
    <Floating at={at} size={size} testId="cm-card" label={draft.kind === 'stroke' ? '画笔标注' : '评论标注'} resetKey={`draft-${draft.x}-${draft.y}`}>
      <div className="cm-head" data-kind="draft">
        <b>{draft.kind === 'stroke' ? '画笔标注' : '评论标注'}</b>
        <span className="grow" />
        <button type="button" className="btn btn-ghost btn-sm pop-close" aria-label="关闭" data-testid="cm-close" onClick={onClose}><IconX size={14} /></button>
      </div>
      <div className="small muted">{draft.kind === 'stroke' ? '已圈出一个范围。' : ''}{HINT_NEW}</div>
      <Composer value={text} onChange={setText} onSend={submit} disabled={disabled} placeholder="写一句话……" testPrefix="cm" autoFocus />
      <QuotaNote me={act.me} noQuota={act.noQuota} />
    </Floating>
  )
}

/** 阶段 7（画板 Ⓐ S8Comment.dc.html）：评论轮次带 my_rule 字段时的回复卡片（收录成功 / 读不出属性 / 无法整理）。 */
function CommentMyRuleCard({ mr }: { mr: CommentMyRule }) {
  if (mr.result !== 'saved') {
    return (
      <div className="cm-my-rule-plain" data-testid="cm-my-rule-unsupported" data-result={mr.result}>
        {mr.message || '图纸自查暂无该项数据，无法制定规则'}
      </div>
    )
  }
  const counts = mr.trial?.counts
  const passCount = counts?.满足 ?? counts?.未发现问题 ?? 0
  const failCount = counts?.问题 ?? 0
  const suggestCount = counts?.建议 ?? 0
  const checkCount = counts?.需核对 ?? 0
  const unreadableCount = counts?.读不出 ?? 0
  const status = mr.status || '待验收'
  const stCls = status === '已验收' ? 'mr-tag mr-tag-ok' : status === '已暂停' ? 'mr-tag mr-tag-paused' : 'mr-tag mr-tag-pending'
  return (
    <div className="cm-my-rule-card" data-testid="cm-my-rule-saved" data-rule-id={mr.rule_id ?? ''}>
      <span className="small muted">已收录到「我的规则」</span>
      <div className="cm-my-rule-info">
        <div className="cm-my-rule-head">
          <span className="cm-my-rule-name" data-testid="cm-my-rule-name">{mr.name}</span>
          <span className={stCls} data-testid="cm-my-rule-status">{status}</span>
          {mr.source_label && <span className="mr-tag mr-tag-src" data-testid="cm-my-rule-source">{mr.source_label}</span>}
        </div>
        {mr.summary && <span className="num" data-testid="cm-my-rule-summary">{mr.summary}</span>}
        {mr.scope_warnings?.map(hint => <span className="small muted" key={hint}>{hint}</span>)}
      </div>
      {counts && (
        <div className="cm-my-rule-stats" data-testid="cm-my-rule-stats">
          <span className="mr-stat mr-stat-pass"><b className="num">{passCount}</b><span className="small">满足</span></span>
          {failCount > 0 && <span className="mr-stat mr-stat-fail"><b className="num">{failCount}</b><span className="small">问题</span></span>}
          {suggestCount > 0 && <span className="mr-stat mr-stat-warn"><b className="num">{suggestCount}</b><span className="small">建议</span></span>}
          <span className="mr-stat mr-stat-check"><b className="num">{checkCount}</b><span className="small">需核对</span></span>
          <span className="mr-stat mr-stat-none"><b className="num">{unreadableCount}</b><span className="small">读不出</span></span>
        </div>
      )}
      <button
        type="button"
        className="btn btn-primary mr-btn-pri cm-my-rule-go"
        data-testid="cm-my-rule-go"
        onClick={() => go(mr.rule_id ? rulesHash(mr.rule_id) : RULES_HASH)}
      >
        去「我的规则」验收 ›
      </button>
    </div>
  )
}

function ThreadCard({ th, n, at, size, act, onClose }: { th: Thread; n: number; at: [number, number]; size: { w: number; h: number }; act: CommentActions; onClose: () => void }) {
  const [text, setText] = useState('')
  const [delConfirm, setDelConfirm] = useState(false)
  const [delBusy, setDelBusy] = useState(false)
  const [delErr, setDelErr] = useState('')
  const [undoBusyId, setUndoBusyId] = useState('')
  const [undoErr, setUndoErr] = useState<{ id: string; msg: string } | null>(null)
  const { keysMissing } = useLocalMode()
  const box = useRef<HTMLDivElement>(null)
  const pending = th.msgs.some(m => m.role === 'pending')
  const disabled = act.busy || act.noQuota || keysMissing
  const lastAsst = [...th.msgs].reverse().find((m): m is AsstMsg => m.role === 'assistant')
  const rootMsg = th.msgs.find(m => m.role === 'user')
  const canDelete = !!act.remove && th.id != null && !pending && (!act.shared || !!act.projectOwner || (!!rootMsg?.author?.uid && rootMsg.author.uid === act.me.uid))
  useEffect(() => { setDelConfirm(false); setDelErr(''); setUndoErr(null) }, [th.key])
  useEffect(() => { box.current?.scrollTo({ top: box.current.scrollHeight }) }, [th.msgs.length, th.msgs[th.msgs.length - 1]?.role])
  const reply = () => { const t = text; setText(''); void act.send(th.key, t) }
  const doDelete = async () => {
    if (!act.remove || delBusy) return
    setDelBusy(true); setDelErr('')
    try {
      await act.remove(th.key)
      onClose()
    } catch (e) {
      setDelErr(e instanceof Error ? e.message : '删除评论失败，请重试')
    } finally { setDelBusy(false) }
  }
  const doUndo = async (changeId: string) => {
    if (!act.undoChange || undoBusyId) return
    setUndoBusyId(changeId); setUndoErr(null)
    try {
      await act.undoChange(th.key, changeId)
    } catch (e) {
      setUndoErr({ id: changeId, msg: e instanceof Error ? e.message : '撤销失败，请重试' })
    } finally { setUndoBusyId('') }
  }
  return (
    <Floating at={at} size={size} testId="cm-thread" label={`评论 ${n}`} resetKey={th.key}>
      <div className="cm-head" data-kind="thread">
        <span className="cm-pin-mini" aria-hidden="true">{n}</span>
        <b data-testid="cm-thread-title">评论 {n}</b>
        <span className="grow" />
        {canDelete && (
          <button type="button" className="btn btn-ghost btn-sm cm-del-btn" aria-label="删除评论" title="删除评论" data-testid="cm-delete" disabled={delBusy}
            onClick={() => { setDelErr(''); setDelConfirm(c => !c) }}><IconTrash size={14} /></button>
        )}
        <button type="button" className="btn btn-ghost btn-sm pop-close" aria-label="关闭" data-testid="cm-close" onClick={onClose}><IconX size={14} /></button>
      </div>
      {delConfirm && (
        <div className="cm-del-confirm" role="alertdialog" data-testid="cm-delete-confirm">
          <span>删除这条评论及回复？（不退回提问次数，已生效口径不受影响）</span>
          {delErr && <div className="small a-error" role="alert" data-testid="cm-delete-error">{delErr}</div>}
          <div className="cm-del-actions">
            <button type="button" className="btn btn-secondary btn-sm" data-testid="cm-delete-cancel" disabled={delBusy} onClick={() => setDelConfirm(false)}>取消</button>
            <button type="button" className="btn btn-sm mem-danger" data-testid="cm-delete-yes" disabled={delBusy} onClick={() => void doDelete()}>{delBusy ? '删除中…' : '确认删除'}</button>
          </div>
        </div>
      )}
      <div className="cm-msgs" ref={box} data-testid="cm-msgs">
        {th.msgs.map((m, idx) => {
          // 阶段 5：作者（后端 turns[].author；刚发出的评论还没有，按当前登录人补）。不是共享窗口时 who 为 null，下面各处与原来逐字节相同
          const who = !act.shared ? null : m.role === 'user' ? (m.author ?? mine(act.me)) : m.role === 'assistant' ? (m.author ?? mine(act.me)) : null
          if (m.role === 'user') return (
            <div className="user-wrap" key={m.id}>
              {who && <div className="cm-author" data-testid="cm-author" data-author={who.username}><Avatar name={who.username} size="sm" /><strong>{who.username}</strong>{m.at ? <span className="when">{fmtMDHM(m.at)}</span> : null}</div>}
              <div className="user-bubble" data-testid="cm-user-msg">{m.text}</div>
            </div>
          )
          if (m.role === 'legacy') return <div className="box" key={m.id}><div style={{ fontSize: 14, lineHeight: 1.8, whiteSpace: 'pre-wrap' }}>{m.text}</div></div>
          if (m.role === 'pending') return (
            <div className="cm-pending" key={m.id} data-testid="cm-pending" role="status">
              <span className="cm-spinner" aria-hidden="true" />
              <span>{m.queued ? '排队中…' : '正在生成…'}</span>
              <button type="button" className="btn btn-secondary btn-sm" data-testid="stop" onClick={act.stop}>停止生成</button>
            </div>
          )
          if (m.role === 'note') {
            const latestStopped = !!m.regenerate && idx === th.msgs.length - 1
            return (
              <div className="box" key={m.id} data-testid={`cm-note-${m.kind}`} role={m.kind === 'info' ? 'status' : 'alert'}>
                <div className="title-row"><h4>{m.kind === 'limit' ? '今天的提问次数已用完' : m.kind === 'info' ? '提示' : '这一轮没有得到结果'}</h4></div>
                <div style={{ fontSize: 14, lineHeight: 1.8, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <span>{m.text}</span>
                  {latestStopped && (
                    <button type="button" className="btn btn-secondary" style={{ fontSize: 13 }} disabled={act.busy || keysMissing} data-testid="cm-regenerate"
                      onClick={() => void act.send(th.key, m.regenerate!.text, { regenerateOf: m.regenerate!.requestId })}>重新生成</button>
                  )}
                </div>
                {m.retry && <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} disabled={act.busy} data-testid="cm-retry" onClick={() => void act.send(th.key, m.retry!)}>重试</button>}
              </div>
            )
          }
          const res = m.res
          return (
            <div className="assistant" key={m.id} data-testid="cm-assistant-msg" data-mode={res.answer_mode}>
              {who && <div className="cm-author" data-testid="cm-agent-author"><Avatar name="Agent" size="sm" agent /><strong>Agent</strong><span className="muted">回复 {who.username}</span></div>}
              {res.my_rule ? (
                <CommentMyRuleCard mr={res.my_rule} />
              ) : (
                <AnswerView res={res} activeCite={null} onCite={() => {}} onAsk={t => void act.send(th.key, t)} onShowStandards={() => {}} compactRefs
                  canConfirm={!act.busy && lastAsst?.id === m.id && !act.noQuota} onConfirmDrawing={() => void act.send(th.key, '确认')} hideDrawingOpen />
              )}
              {res.drawing?.upload && lastAsst?.id === m.id && (
                <div className="as-upload" data-testid="cm-revise">
                  <ReviseButton taskId={res.drawing.upload.task_id} primary label={`选择修改后的图纸（作为第 ${res.drawing.upload.revision} 版）`} onUnauthorized={act.onUnauthorized} testId="cm-revise-upload" />
                </div>
              )}
              {res.applied_change && (
                <div
                  className={`cm-change-bar${res.applied_change.status === 'undone' ? ' is-undone' : ''}`}
                  data-testid="cm-applied-change"
                  data-status={res.applied_change.status}
                >
                  <div className="cm-change-head">
                    {res.applied_change.status === 'processing' && (
                      <span className="small muted"><span className="cm-spinner" style={{ display: 'inline-block', verticalAlign: '-3px', marginRight: 6 }} aria-hidden="true" />后台处理中…</span>
                    )}
                    {res.applied_change.status === 'applied' && (
                      <span className="small muted">已更新审查结果{res.applied_change.version != null ? `（第 ${res.applied_change.version} 版）` : ''}</span>
                    )}
                    {res.applied_change.status === 'undone' && (
                      <span className="tag cm-change-undone" data-testid="cm-change-undone">已撤销</span>
                    )}
                    {res.applied_change.status === 'failed' && (
                      <span className="small cm-change-err">{res.applied_change.error || '处理失败'}</span>
                    )}
                    {res.applied_change.status === 'applied' && res.applied_change.undo_allowed && act.undoChange && (
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        data-testid="cm-change-undo"
                        disabled={undoBusyId === res.applied_change.change_id}
                        onClick={() => void doUndo(res.applied_change!.change_id)}
                      >
                        {undoBusyId === res.applied_change.change_id ? '撤销中…' : '撤销这次改动'}
                      </button>
                    )}
                  </div>
                  {undoErr && undoErr.id === res.applied_change.change_id && (
                    <div className="small cm-change-err" role="alert" data-testid="cm-change-error">{undoErr.msg}</div>
                  )}
                </div>
              )}
              {res.rule_proposal && (res.rule_proposal.adopted || act.onOpenProposal) && (
                <div
                  className={`cm-proposal${res.rule_proposal.adopted ? ' is-adopted' : ''}`}
                  data-testid="cm-rule-proposal"
                  data-adopted={res.rule_proposal.adopted ? '1' : undefined}
                  role="region"
                  aria-label="核对口径提议"
                >
                  <span className="cm-proposal-text" data-testid="cm-proposal-text">
                    {res.rule_proposal.understood_text
                      ? `系统理解为：${res.rule_proposal.understood_text}`
                      : res.rule_proposal.kind === 'waive'
                        ? `记为核对口径：${res.rule_proposal.text || `${res.rule_proposal.rule_id || res.rule_proposal.category} 对此类不检查`}？`
                        : res.rule_proposal.kind === 'door'
                          ? `记为核对口径：门另一侧按「${res.rule_proposal.category}」？`
                          : `记为核对口径：${res.rule_proposal.category}？`}
                  </span>
                  {res.rule_proposal.adopted ? (
                    <span className="tag tag-ok cm-proposal-adopted" data-testid="cm-proposal-adopted">已记为口径</span>
                  ) : (
                    act.onOpenProposal && <button type="button" className="btn btn-primary btn-sm" data-testid="cm-proposal-open" onClick={() => act.onOpenProposal!(res.rule_proposal!)}>打开</button>
                  )}
                </div>
              )}
              <FeedbackBar sessionId={res.session_id} turnId={res.turn_id} answer={copyTextOf(res)} fb={m.fb} onChange={fb => act.setFb(th.key, m.id, fb)} />
            </div>
          )
        })}
      </div>
      <Composer value={text} onChange={setText} onSend={reply} disabled={disabled || pending} placeholder="回复这条评论……" testPrefix="cm-reply" />
      <QuotaNote me={act.me} noQuota={act.noQuota} />
    </Floating>
  )
}

/** 画布层：画笔线条、选中工具时的捕获层、图钉、输入气泡与评论卡片 */
export function CommentLayer({ api, tool, views, threads, openKey, onOpen, draft, onDraft, avoid, act }: {
  api: CanvasApi; tool: string; views: { view_id: string; box: Box4 }[]
  threads: Thread[]; openKey: string | null; onOpen: (key: string | null) => void
  draft: Draft | null; onDraft: (d: Draft | null) => void
  avoid: () => Rect[]; act: CommentActions
}) {
  const cap = useRef<HTMLDivElement>(null)
  const apiRef = useRef(api)
  apiRef.current = api
  const pen = useRef<{ id: number; pts: [number, number][] } | null>(null)
  const [live, setLive] = useState<[number, number][] | null>(null)
  const capturing = tool === 'comment' || tool === 'pen'

  // Esc：先关输入气泡（没发送的内容与线条丢弃），再关评论卡片
  useVisibleEffect(() => {
    if (!draft && !openKey) return
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') { if (draft) onDraft(null); else onOpen(null) } }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [draft, openKey, onDraft, onOpen])

  const local = (e: { clientX: number; clientY: number }): [number, number] => {
    const r = cap.current!.getBoundingClientRect()
    return [e.clientX - r.left, e.clientY - r.top]
  }
  const worldOf = (p: [number, number]) => apiRef.current.toWorld(p[0], p[1])

  const onClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (tool !== 'comment' || e.button !== 0) return
    const [x, y] = worldOf(local(e))
    onOpen(null)
    onDraft({ kind: 'point', x, y, view_id: viewIdAt(views, x, y) })
  }
  const onDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (tool !== 'pen' || e.button !== 0) return
    e.stopPropagation()               // 画笔拖动不平移画布
    e.currentTarget.setPointerCapture?.(e.pointerId)
    pen.current = { id: e.pointerId, pts: [local(e)] }
    setLive([local(e)])
  }
  const onMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const p = pen.current
    if (!p || p.id !== e.pointerId) return
    const q = local(e)
    const last = p.pts[p.pts.length - 1]
    if (Math.hypot(q[0] - last[0], q[1] - last[1]) < 2) return
    p.pts.push(q)
    setLive(p.pts.slice())
  }
  const onUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const p = pen.current
    if (!p || p.id !== e.pointerId) return
    pen.current = null
    setLive(null)
    try { e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* 已释放 */ }
    let len = 0
    for (let i = 1; i < p.pts.length; i++) len += Math.hypot(p.pts[i][0] - p.pts[i - 1][0], p.pts[i][1] - p.pts[i - 1][1])
    if (p.pts.length < 2 || len < 8) return          // 点了一下或几乎没动：不算一条线
    const world = thin(p.pts.map(worldOf), MAX_STROKE_POINTS)
    const xs = world.map(w => w[0]), ys = world.map(w => w[1])
    const end = world[world.length - 1]
    onOpen(null)
    onDraft({ kind: 'stroke', x: end[0], y: end[1], view_id: viewIdAt(views, (Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2), stroke: world })
  }

  const scr = (pts: [number, number][]) => pts.map(p => api.toScreen(p[0], p[1]))
  const pins = useMemo(() => threads.map((t, i) => {
    const [px, py] = pinPoint(t.anchor)
    const [sx, sy] = api.toScreen(px, py)
    return { id: t.key, n: i + 1, x: sx, y: sy }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [threads, api])
  const placed = nudgePins(pins.filter(p => p.x > -30 && p.x < api.size.w + 30 && p.y > -30 && p.y < api.size.h + 30), avoid())
  const open = threads.find(t => t.key === openKey) ?? null
  const openN = open ? threads.indexOf(open) + 1 : 0
  const draftAt = draft ? api.toScreen(...(draft.kind === 'stroke' && draft.stroke ? draft.stroke[draft.stroke.length - 1] : [draft.x, draft.y]) as [number, number]) : null
  const openAt = open ? (placed.get(open.key) ?? api.toScreen(...pinPoint(open.anchor))) : null

  return (
    <>
      {(threads.length > 0 || draft?.kind === 'stroke' || live) && <svg className="cm-strokes" width={api.size.w} height={api.size.h} aria-hidden="true" data-testid="cm-strokes">
        {threads.filter(t => t.anchor.kind === 'stroke' && t.anchor.stroke).map(t => (
          <path key={t.key} className={'cm-stroke' + (t.key === openKey ? ' on' : '')} d={smoothPath(scr(t.anchor.stroke!))} data-testid="cm-stroke" data-thread={t.id ?? ''} />
        ))}
        {draft?.kind === 'stroke' && draft.stroke && <path className="cm-stroke draft" d={smoothPath(scr(draft.stroke))} data-testid="cm-stroke-draft" />}
        {live && <path className="cm-stroke draft" d={smoothPath(live)} data-testid="cm-stroke-live" />}
      </svg>}
      {capturing && (
        <div ref={cap} className={'cm-capture ' + tool} data-testid="cm-capture" data-tool={tool}
          onClick={onClick} onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp} />
      )}
      {draft?.kind === 'point' && draftAt && <span className="cm-pin ghost" style={{ left: draftAt[0], top: draftAt[1] }} data-testid="cm-pin-draft" aria-hidden="true" />}
      {threads.map((t, i) => {
        const at = placed.get(t.key)
        if (!at) return null
        const on = t.key === openKey
        const busy = t.msgs.some(m => m.role === 'pending')
        return (
          <button key={t.key} type="button" className={'cm-pin' + (on ? ' on' : '') + (busy ? ' busy' : '')} style={{ left: at[0], top: at[1] }} data-testid="cm-pin" data-n={i + 1} data-thread={t.id ?? ''}
            data-kind={t.anchor.kind} aria-pressed={on} aria-label={`评论 ${i + 1}`} title={t.anchor.object?.label || '图上空白处'}
            onClick={e => { e.stopPropagation(); onDraft(null); onOpen(on ? null : t.key) }}>{i + 1}</button>
        )
      })}
      {draft && draftAt && <DraftCard draft={draft} at={draftAt} size={api.size} act={act} onClose={() => onDraft(null)} onSent={key => { onDraft(null); onOpen(key) }} />}
      {!draft && open && openAt && <ThreadCard th={open} n={openN} at={openAt} size={api.size} act={act} onClose={() => onOpen(null)} />}
    </>
  )
}
