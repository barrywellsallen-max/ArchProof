// 图纸自查：展示用的小工具。只做"状态 → 样式 / 文字标签"和数值显示，不判断、不改写任何结论。
import type { DrawingResult, DrawingStatus } from '../../types'

/** 结果页与项目首页共用。同一原因合并后的计数优先。 */
export function displayedIssueCounts(result: DrawingResult | null | undefined) {
  return result?.issue_counts_merged ?? result?.issue_counts ?? null
}

/** 轮询节奏（接口说明 4.1）：前 30 秒每 2 秒一次，之后每 5 秒一次。测试可用 window.__JZ_POLL_MS 加快。 */
export function pollDelay(elapsedMs: number): number {
  const w = window as unknown as { __JZ_POLL_MS?: number }
  if (w.__JZ_POLL_MS) return w.__JZ_POLL_MS
  return elapsedMs < 30_000 ? 2000 : 5000
}

/** 历史侧边栏里图纸记录的状态文字（接口状态 → 用户看得懂的标签） */
export function taskStatusLabel(status: DrawingStatus, expiresAt?: number | null, now = Date.now() / 1000): string {
  if (status === 'expired' || (expiresAt && now > expiresAt)) return '已过期'
  if (status === 'queued' || status === 'running') return '处理中'
  if (status === 'done') return '已完成'
  if (status === 'timeout') return '处理超时'
  return '处理失败'
}

export const isActive = (s: DrawingStatus | string) => s === 'queued' || s === 'running'

/** 档位 → 样式类（颜色之外还有文字，不靠颜色区分） */
export function verdictClass(v: string): string {
  switch (v) {
    case '问题': return 'v-fail'
    case '建议': return 'v-improve'
    case '需核对': return 'v-unknown'
    case '未发现问题': return 'v-pass'
    default: return 'v-none'          // 未纳入检查 / 不检查 / 不适用
  }
}

/** 北京时间"10/21 18:30" */
export function formatClock(ts: number | null | undefined): string {
  if (!ts) return ''
  try {
    return new Date(ts * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' })
  } catch { return '' }
}

export const urbanLabel = (u: boolean) => (u ? '是' : '否')

/** 上传页校验：扩展名与大小，不合格时不发请求。返回提示文字，合格返回空串。 */
export function checkFile(f: File, maxMb: number): string {
  if (!/\.dwg$/i.test(f.name)) return '只接受 .dwg 文件（天正 T3 导出图）'
  if (f.size > maxMb * 1024 * 1024) return `文件超过 ${maxMb} MB 上限`
  return ''
}
