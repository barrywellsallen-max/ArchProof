import type { Appearance } from './types'

export const defaultAppearance: Appearance = { palette: 'xuanzhi', mode: 'light' }
export function normalizeAppearance(value: unknown): Appearance {
  const a = value as Appearance | undefined
  return a && ['xuanzhi', 'qingzhuan', 'tonglv', 'zitan'].includes(a.palette) && ['light', 'dark', 'system'].includes(a.mode) ? { palette: a.palette, mode: a.mode } : { ...defaultAppearance }
}
function read(): Appearance {
  try { return normalizeAppearance(JSON.parse(localStorage.getItem('jz-appearance') || 'null')) } catch { return { ...defaultAppearance } }
}
let current = read()
const media = matchMedia('(prefers-color-scheme: dark)')
function apply() {
  if (location.pathname.startsWith('/admin')) return
  const root = document.documentElement
  const dark = current.mode === 'dark' || (current.mode === 'system' && media.matches)
  if (current.palette === 'xuanzhi') root.removeAttribute('data-palette')
  else root.dataset.palette = current.palette
  if (dark) root.dataset.scheme = 'dark'
  else if (current.palette === 'xuanzhi') root.removeAttribute('data-scheme')
  else root.dataset.scheme = 'light'
}
media.addEventListener('change', apply)
export const getAppearance = () => current
export function setAppearance(value: unknown) {
  current = normalizeAppearance(value)
  try { localStorage.setItem('jz-appearance', JSON.stringify(current)) } catch { /* 缓存不可用时仍可使用 */ }
  apply()
}

// 串行提交，快速点选时最后一次选择最后入库；失败不回滚界面。
let queue: Promise<unknown> = Promise.resolve()
let accountGeneration = 0
export function cancelAppearanceSaves() { accountGeneration++ }
export function saveAppearance(value: Appearance): Promise<void> {
  const generation = accountGeneration
  const save = async () => {
    // 退出或切换账号后，不把尚未发出的选择写到下一位用户上。
    if (generation !== accountGeneration) return
    const response = await fetch('/api/me/appearance', { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) })
    if (!response.ok) throw new Error('外观没有保存成功，下次登录可能恢复原样')
  }
  queue = queue.catch(() => {}).then(save)
  return queue as Promise<void>
}
