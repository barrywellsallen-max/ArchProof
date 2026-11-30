import type { ReactNode } from 'react'
import type { Avg, Ratio } from './api'

export const pct = (r: number | null | undefined) => (r == null ? '—' : `${(r * 100).toFixed(1)}%`)

export const MODE_LABEL: Record<string, string> = {
  FULL: '完整回答', LIMITED: '有限回答', FALLBACK: '无回答', CLARIFY: '追问', OUTLINE: '目录', DEPRECATED: '整本废止',
  GET_CLAUSE: '条文直查', SEARCH: '条文列表', CHAT: '闲聊', NOT_FOUND: '未找到',
}
/** 图纸状态（日志筛选）：代码 → 中文，与后端 drawing_status 一致 */
export const DRAWING_STATUS: [string, string][] = [
  ['queued', '排队中'], ['running', '处理中'], ['done', '完成'], ['failed', '失败'], ['timeout', '超时'],
  ['unsupported', '格式不支持'], ['incomplete', '导出不完整'], ['partial', '读取不全'], ['expired', '已过期'],
]
/** 个人规范库文件的状态（与用户端接口 texts.status_labels 一致）：后台没有该接口，这里写死对照 */
export const LIB_STATUS: [string, string][] = [
  ['queued', '排队中'], ['processing', '处理中'], ['pending_confirm', '待确认'], ['ready', '可用'], ['failed', '失败'], ['in_official', '已收录于官方库'],
]
export const MODULE_LABEL: Record<string, string> = { qa: '规范检索', drawing: '图纸自查' }
export const RES_LABEL: Record<string, string> = { resolved: '已解决', partial: '部分解决', unresolved: '未解决', skipped: '跳过' }

export function fmtTime(ts: number | null | undefined): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' })
}
export function fmtDate(ts: number | null | undefined): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', timeZone: 'Asia/Shanghai' })
}

/** 比例：百分比 + "分子 / 分母"；分母不足 20 时标注"样本较少，仅供参考"。 */
export function RatioView({ r, testId }: { r: Ratio; testId?: string }) {
  return (
    <span className="ratio" data-testid={testId}>
      <b className="num">{pct(r.rate)}</b>
      <span className="frac num" data-testid={testId ? `${testId}-frac` : undefined}>{r.num} / {r.den}</span>
      {r.small && <span className="small-sample" data-testid={testId ? `${testId}-small` : undefined}>样本较少，仅供参考</span>}
    </span>
  )
}

export function AvgView({ a, unit, testId }: { a: Avg; unit: string; testId?: string }) {
  return (
    <span className="ratio" data-testid={testId}>
      <b className="num">{a.value == null ? '—' : a.value.toFixed(1)}</b><span className="small muted"> {unit}</span>
      <span className="frac num" data-testid={testId ? `${testId}-frac` : undefined}>{a.num} / {a.den}</span>
      {a.small && <span className="small-sample" data-testid={testId ? `${testId}-small` : undefined}>样本较少，仅供参考</span>}
    </span>
  )
}

export function Card({ title, children, testId, hint }: { title: string; children: ReactNode; testId?: string; hint?: string }) {
  return (
    <div className="a-card" data-testid={testId}>
      <div className="a-card-title">{title}</div>
      <div className="a-card-val">{children}</div>
      {hint && <div className="small muted">{hint}</div>}
    </div>
  )
}

/** 简单折线图：x 为日期，y 为数值（null 断开）。 */
export function LineChart({ points, format = (v: number) => String(v), height = 120, testId }: {
  points: { label: string; y: number | null }[]; format?: (v: number) => string; height?: number; testId?: string
}) {
  const W = 420, H = height, pad = { l: 36, r: 10, t: 10, b: 22 }
  const ys = points.map(p => p.y).filter((v): v is number => v != null)
  const max = Math.max(1, ...ys)
  const x = (i: number) => pad.l + (points.length <= 1 ? (W - pad.l - pad.r) / 2 : (i * (W - pad.l - pad.r)) / (points.length - 1))
  const y = (v: number) => pad.t + (H - pad.t - pad.b) * (1 - v / max)
  const segs: string[] = []
  let cur: string[] = []
  points.forEach((p, i) => {
    if (p.y == null) { if (cur.length) segs.push(cur.join(' ')); cur = [] } else cur.push(`${x(i).toFixed(1)},${y(p.y).toFixed(1)}`)
  })
  if (cur.length) segs.push(cur.join(' '))
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="chart" role="img" data-testid={testId} aria-label="趋势折线图">
      <line x1={pad.l} y1={H - pad.b} x2={W - pad.r} y2={H - pad.b} stroke="var(--color-divider)" />
      <line x1={pad.l} y1={pad.t} x2={pad.l} y2={H - pad.b} stroke="var(--color-divider)" />
      <text x={pad.l - 6} y={pad.t + 4} textAnchor="end" fontSize="10" fill="var(--n700)">{format(max)}</text>
      <text x={pad.l - 6} y={H - pad.b} textAnchor="end" fontSize="10" fill="var(--n700)">{format(0)}</text>
      {segs.map((s, i) => <polyline key={i} points={s} fill="none" stroke="var(--color-accent)" strokeWidth="1.8" />)}
      {points.map((p, i) => p.y != null && <circle key={i} cx={x(i)} cy={y(p.y)} r="3" fill="var(--a700)"><title>{`${p.label}：${format(p.y)}`}</title></circle>)}
      {points.map((p, i) => (i === 0 || i === points.length - 1 || points.length <= 7) && (
        <text key={'t' + i} x={x(i)} y={H - 6} textAnchor="middle" fontSize="10" fill="var(--n700)">{p.label.slice(5)}</text>))}
    </svg>
  )
}

export function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  return (
    <div className="pager" data-testid="pager">
      <span className="small muted" data-testid="pager-info">第 {page} / {pages} 页，共 {total} 条</span>
      <button className="btn btn-secondary" disabled={page <= 1} onClick={() => onPage(page - 1)} data-testid="page-prev">上一页</button>
      <button className="btn btn-secondary" disabled={page >= pages} onClick={() => onPage(page + 1)} data-testid="page-next">下一页</button>
    </div>
  )
}
