import { useEffect, useState, type ReactNode } from 'react'
import type { StageKey, StageStatus } from '../types'

export const STAGE_LIST: { key: StageKey; label: string }[] = [
  { key: 'understand', label: '理解问题' },
  { key: 'retrieve', label: '检索条文' },
  { key: 'verify', label: '核对原文' },
  { key: 'compose', label: '生成回答' },
]

const STATE_LABEL: Record<StageStatus, string> = { todo: '等待', now: '进行中', done: '已完成', skipped: '无需此步' }

/** 已用时（真实计时，每 0.5 秒刷新） */
function Elapsed({ startedAt }: { startedAt: number }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 500); return () => clearInterval(t) }, [])
  return <span className="num" data-testid="elapsed">已用时 {Math.max(0, Math.floor((now - startedAt) / 1000))} 秒</span>
}

/** 分步进度条：圆点 + 连线，当前步骤高亮、其余"等待"，下方一行说明与已用时。
 *  规范检索的等待（Progress）与图纸检查的等待页共用这一个组件，样式一致（前端打磨 11/08）。步骤与状态都来自后端，不用定时器伪造。 */
export function StepTrack({ steps, note, startedAt, elapsedSeconds, doneMark = false }: {
  /** stateText：覆盖默认的状态文字（图纸等待页的"等你确认"）；elapsedSeconds：已结束时显示固定用时，不再计时；doneMark：已完成的步骤圆点显示"✓"（图纸等待页，画板 Ⓐ；规范检索的等待不变） */
  steps: { key: string; label: string; status: StageStatus; stateText?: string }[]; note: ReactNode; startedAt: number; elapsedSeconds?: number; doneMark?: boolean
}) {
  return (
    <div className="progress">
      <div className="steps" role="list">
        {steps.map((s, i) => (
          <div className={`step ${s.status}`} key={s.key} role="listitem" data-testid={`step-${s.key}`} data-status={s.status}>
            <div className="dot-col">
              <span className="dot">{doneMark && s.status === 'done' ? '✓' : i + 1}</span>
              <span className="name">{s.label}</span>
              <span className="st">{s.stateText ?? STATE_LABEL[s.status]}</span>
            </div>
            {i < steps.length - 1 && <span className="line" />}
          </div>
        ))}
      </div>
      <div className="foot"><span data-testid="progress-note">{note}</span>{elapsedSeconds == null ? <Elapsed startedAt={startedAt} /> : <span className="num" data-testid="elapsed">已用时 {elapsedSeconds} 秒</span>}</div>
    </div>
  )
}

/** 等待状态（状态 i）：四个阶段按后端实际进展点亮，不用定时器伪造；"已用时"只是真实计时。 */
export function Progress({ stages, queued, startedAt, onStop }: {
  stages: Record<StageKey, StageStatus>; queued: boolean; startedAt: number; onStop: () => void
}) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-testid="progress">
      {queued && <div className="queue-note" role="status" data-testid="queue-note">当前使用人数较多，请稍候</div>}
      <StepTrack steps={STAGE_LIST.map(s => ({ ...s, status: stages[s.key] }))} note="一次回答通常需要 15–30 秒，请稍候" startedAt={startedAt} />
      <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <button className="btn btn-secondary" style={{ fontSize: 13 }} data-testid="stop" onClick={onStop}>停止生成</button>
      </div>
    </div>
  )
}
