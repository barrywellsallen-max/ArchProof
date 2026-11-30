// 个人规范库的界面文字（GET /api/library/info 的 texts）：在 Workspace 取得后通过 context 提供给回答组件，
// 引用卡片、规范依据、条文直查等不必层层传参。没有提供时（如管理后台的详情页）组件只显示接口随条目给出的标签。
import { createContext, useContext } from 'react'
import type { LibTexts } from '../types'

export const LibTextsContext = createContext<LibTexts | null>(null)
export const useLibTexts = () => useContext(LibTextsContext)

/** 北京时间"10/28 19:31"（文件上传时间） */
export function formatClock(ts: number | null | undefined): string {
  if (!ts) return ''
  try {
    return new Date(ts * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' })
  } catch { return '' }
}

/** 轮询间隔：取接口给的 poll_interval_s；测试可用 window.__JZ_POLL_MS 加快 */
export function pollMs(intervalS: number | undefined): number {
  const w = window as unknown as { __JZ_POLL_MS?: number }
  if (w.__JZ_POLL_MS) return w.__JZ_POLL_MS
  return Math.max(1, intervalS ?? 3) * 1000
}

export const isActiveStatus = (s: string) => s === 'queued' || s === 'processing'
