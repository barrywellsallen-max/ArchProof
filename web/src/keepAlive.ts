import { useEffect } from 'react'
export const KEEP_ALIVE_MS = 10 * 60_000
export const keepAliveMs = () => (window as unknown as { __JZ_KEEP_ALIVE_MS?: number }).__JZ_KEEP_ALIVE_MS ?? KEEP_ALIVE_MS
const entries = new Map<string, { active: boolean; busy: number; used: number; history?: boolean }>()
const entry = (key: string) => {
  let e = entries.get(key)
  if (!e) { e = { active: false, busy: 0, used: Date.now() }; entries.set(key, e) }
  return e
}
export function touchWindow(key: string) { entry(key).used = Date.now() }
export function activateWindow(key: string, active: boolean) {
  const e = entry(key)
  if (e.active !== active) { e.active = active; e.used = Date.now() }
}
export function holdWindow(key: string) {
  entry(key).busy++
  let released = false
  return () => { if (!released) { released = true; const e = entry(key); e.busy = Math.max(0, e.busy - 1); e.used = Date.now() } }
}
export function windowBusy(key: string) { return (entries.get(key)?.busy ?? 0) > 0 }
export function selectDrawingHistory(taskId: string, history: boolean) { entry('drawing:' + taskId).history = history }
export function drawingHistory(taskId: string) { return entries.get('drawing:' + taskId)?.history ?? false }
export function windowExpired(key: string) {
  const e = entries.get(key)
  return !!e && !e.active && !e.busy && Date.now() - e.used >= keepAliveMs()
}
export function useWindowWork(key: string, busy: boolean) {
  useEffect(() => { if (busy) return holdWindow(key) }, [key, busy])
}
