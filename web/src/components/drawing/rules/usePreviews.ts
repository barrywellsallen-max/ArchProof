// 核对口径预览（阶段 4，POST .../check-rules/preview）：类别或范围变化时防抖重算，不写库。
// 结果页的浮窗（一个）与确认页的房间卡片（每个勾选了"记为核对口径"的房间一个）共用；预览放在使用方的状态里，卡片关掉后画布上的预填标记还在。
import { useEffect, useRef, useState } from 'react'
import { ApiError, previewCheckRule } from '../../../api'
import type { RulePreview, RuleScope } from '../../../types'

export interface PreviewSpec {
  /** 使用方自己的键（结果页用房间编号，确认页用房间或门编号） */
  id: string
  kind?: 'room' | 'door'
  /** 源房间或源门 object_id */
  objectId: string
  category: string
  sides?: [string, string]
  rooms?: { object_id: string; category: string }[]
  /** 空 = 让后端按默认范围（项目内 project、独立窗口 series） */
  scope?: RuleScope | ''
  enabled: boolean
  version?: number
}
export interface PreviewState { key: string; preview: RulePreview | null; loading: boolean; error: string }

const DEBOUNCE_MS = 200
const keyOf = (s: PreviewSpec) => (s.kind === 'door'
  ? `door|${s.objectId}|${(s.sides ?? []).join(',')}|${JSON.stringify(s.rooms ?? [])}|${s.scope ?? ''}|${s.version ?? ''}`
  : `${s.objectId}|${s.category}|${s.scope ?? ''}|${s.version ?? ''}`)

export function usePreviews(taskId: string, specs: PreviewSpec[], onUnauthorized?: () => void): Record<string, PreviewState> {
  const [states, setStates] = useState<Record<string, PreviewState>>({})
  const ref = useRef(states)
  ref.current = states
  const sig = JSON.stringify(specs.map(s => [s.id, keyOf(s), s.enabled]))
  useEffect(() => {
    let alive = true
    const timers: ReturnType<typeof setTimeout>[] = []
    const live = new Set(specs.filter(s => s.enabled).map(s => s.id))
    setStates(m => {
      const stale = Object.keys(m).filter(id => !live.has(id))
      if (!stale.length) return m
      const n = { ...m }
      for (const id of stale) delete n[id]
      return n
    })
    for (const s of specs) {
      if (!s.enabled || !s.category) continue
      const key = keyOf(s)
      const cur = ref.current[s.id]
      if (cur && cur.key === key && !cur.loading) continue       // 这一组条件已经算过；还在算的（被别的变化打断了）重新请求
      setStates(m => ({ ...m, [s.id]: { key, preview: m[s.id]?.preview ?? null, loading: true, error: '' } }))
      timers.push(setTimeout(async () => {
        try {
          const body = s.kind === 'door'
            ? {
                object_id: s.objectId,
                kind: 'door' as const,
                sides: s.sides,
                ...(s.rooms?.length ? { rooms: s.rooms } : {}),
                ...(s.scope ? { scope: s.scope } : {}),
                ...(s.version != null ? { version: s.version } : {}),
              }
            : {
                object_id: s.objectId,
                category: s.category,
                ...(s.scope ? { scope: s.scope } : {}),
                ...(s.version != null ? { version: s.version } : {}),
              }
          const preview = await previewCheckRule(taskId, body)
          if (alive) setStates(m => ({ ...m, [s.id]: { key, preview, loading: false, error: '' } }))
        } catch (e) {
          if (!alive) return
          if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
          setStates(m => ({ ...m, [s.id]: { key, preview: null, loading: false, error: e instanceof ApiError ? e.message : '网络异常，没有算出预览，请重试。' } }))
        }
      }, DEBOUNCE_MS))
    }
    return () => { alive = false; timers.forEach(clearTimeout) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId, sig])
  return states
}
