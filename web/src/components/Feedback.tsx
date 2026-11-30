import { useState } from 'react'
import { sendFeedback } from '../api'
import { IconCopy, IconDown, IconUp } from './Icons'

export const REASONS = ['引用不准确', '答非所问', '结论有误', '不够完整', '其他'] as const

/** 👎 的原因选项与补充文字，一起拼进 reason 字段："引用不准确：引用的是旧版条文"。 */
export function buildReason(label: string | null, text: string): string {
  return [label, text.trim()].filter(Boolean).join('：')
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true }
  } catch { /* 走下面的兼容做法 */ }
  // HTTP + IP 访问不是安全上下文，navigator.clipboard 不可用，用选中复制兜底
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.cssText = 'position:fixed;top:-1000px;opacity:0'
  document.body.appendChild(ta)
  ta.select()
  try { return document.execCommand('copy') } catch { return false } finally { ta.remove() }
}

export interface Fb { rating: 1 | -1; reason: string }

export function FeedbackBar({ sessionId, turnId, answer, fb, onChange }: {
  sessionId: string; turnId: number; answer: string; fb?: Fb; onChange: (fb: Fb) => void
}) {
  const [pop, setPop] = useState(false)
  const [label, setLabel] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const [thanks, setThanks] = useState(false)

  const submit = async (rating: 1 | -1, reason: string) => {
    setBusy(true); setErr('')
    try {
      await sendFeedback(sessionId, turnId, rating, reason)
      onChange({ rating, reason })
      setPop(false); setThanks(true)
    } catch (e) { setErr(e instanceof Error ? e.message : '提交失败，请稍后重试') } finally { setBusy(false) }
  }

  return (
    <div className="fb-bar" data-testid="fb-bar">
      <button className={'btn btn-secondary btn-icon' + (fb?.rating === 1 ? ' on' : '')} title="有帮助" aria-label="有帮助" aria-pressed={fb?.rating === 1}
        data-testid="fb-up" disabled={busy} onClick={() => submit(1, '')}><IconUp /></button>
      <button className={'btn btn-secondary btn-icon' + (fb?.rating === -1 || pop ? ' on' : '')} title="没帮助" aria-label="没帮助" aria-pressed={fb?.rating === -1}
        data-testid="fb-down" onClick={() => { setPop(p => !p); setThanks(false) }}><IconDown /></button>
      <button className="btn btn-secondary" style={{ fontSize: 13 }} data-testid="fb-copy"
        onClick={async () => { if (await copyText(answer)) { setCopied(true); setTimeout(() => setCopied(false), 1600) } }}>
        <IconCopy size={15} />{copied ? '已复制' : '复制'}
      </button>
      {thanks && <span className="fb-thanks" role="status" data-testid="fb-thanks">已收到反馈，谢谢</span>}
      {pop && (
        <div className="fb-pop" role="dialog" aria-label="哪里不对" data-testid="fb-pop">
          <div className="hd"><h4>哪里不对？</h4><span className="small muted">可选，帮助我们改进</span></div>
          <div className="reasons">
            {REASONS.map(r => (
              <button key={r} className={'reason' + (label === r ? ' on' : '')} aria-pressed={label === r} onClick={() => setLabel(label === r ? null : r)}>{r}</button>
            ))}
          </div>
          <input className="input" placeholder="用一句话说明（选填）" value={text} maxLength={200} aria-label="补充说明"
            onChange={e => setText(e.target.value)} />
          {err && <span className="small" style={{ color: 'var(--a800)' }}>{err}</span>}
          <div className="foot">
            <button className="btn btn-secondary" onClick={() => setPop(false)}>取消</button>
            <button className="btn btn-primary" disabled={busy} data-testid="fb-submit" onClick={() => submit(-1, buildReason(label, text))}>提交</button>
          </div>
        </div>
      )}
    </div>
  )
}
