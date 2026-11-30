// 阶段 5 冲突检查（画板 S5Drawing Ⓒ）：结果页上"提交类"动作（重新检查、给出核对口径、只改这一处）带页面上这份图纸的 latest_version（base_version）；
// 后端发现已被别人改过 → 409 stale_version → 弹冲突对话框，"刷新查看对方的修改"重新读最新一版。
// 用上下文把 base 与"报告冲突"递给各处，避免一层层传参；没有提供者（管理后台只读页等）时 base 为空、report 恒为 false，请求与阶段 5 之前逐字节相同。
import { createContext, useContext } from 'react'

export interface StaleApi {
  /** 页面上这份图纸的 latest_version；没有时不带 base_version */
  base?: number
  /** 是 409 stale_version 就弹冲突对话框并返回 true（调用方不再显示别的错误） */
  report: (e: unknown) => boolean
}
export const StaleContext = createContext<StaleApi>({ report: () => false })
export const useStale = () => useContext(StaleContext)
