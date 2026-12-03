// 会话内缓存；每份图纸连同全部判定版本一起按 LRU 淘汰，不持久化。
const drawings = new Map<string, Map<string, unknown>>()
let generation = 0
let account: string | undefined
export function clearDrawingCache(taskId?: string) {
  generation++
  if (taskId) drawings.delete(taskId)
  else drawings.clear()
}
export function drawingAccount(uid: string) {
  if (account !== uid) { clearDrawingCache(); account = uid }
}
export function cachedDrawing<T>(taskId: string, key: string): T | undefined {
  const entry = drawings.get(taskId)
  if (!entry) return undefined
  drawings.delete(taskId); drawings.set(taskId, entry)
  return entry.get(key) as T | undefined
}
export function rememberDrawing<T>(taskId: string, key: string, value: T) {
  const entry = drawings.get(taskId) ?? new Map<string, unknown>()
  entry.set(key, value)
  drawings.delete(taskId); drawings.set(taskId, entry)
  while (drawings.size > 6) drawings.delete(drawings.keys().next().value!)
}
export async function loadDrawing<T>(taskId: string, key: string, fetcher: () => Promise<T>, refresh = false): Promise<T> {
  const cached = cachedDrawing<T>(taskId, key)
  if (!refresh && cached !== undefined) return cached
  const start = generation
  const value = await fetcher()
  if (start === generation) rememberDrawing(taskId, key, value)
  return value
}
