import { keepAliveMs } from './keepAlive'
// 前端各侧面板 / 弹窗 / 二级页的内存级缓存（不落盘、切换账号 / 退出 / 401 清空）。
// 供项目记忆、核对口径、我的规则、我的规范库、项目首页与操作记录复用，采用"有缓存先即时显示 + 后台静默校验 + 内容有变化才更新"策略。
import type { MemoryScope } from './types'

const MAX_ENTRIES = 120

interface Entry {
  data: unknown
  sig: string
  updatedAt: number
}

const cache = new Map<string, Entry>()
const keyEpochs = new Map<string, number>()
const nsEpochs = new Map<string, number>()
let owner = ''
let generation = 0

function namespaceOf(key: string): string {
  const i = key.indexOf(':')
  return i >= 0 ? key.slice(0, i) : key
}

function stableSig(data: unknown): string {
  try {
    return JSON.stringify(data) ?? ''
  } catch {
    return ''
  }
}

function trim() {
  while (cache.size > MAX_ENTRIES) {
    const oldest = cache.keys().next().value
    if (oldest === undefined) break
    cache.delete(oldest)
  }
}

export function getPanelCacheGeneration(): number {
  return generation
}

/** 每次进入工作区或切换登录用户调用；账号切换时清空旧账号的面板缓存，避免串号 */
export function panelAccount(uid: string): void {
  if (owner && owner !== uid) clearPanelCache()
  owner = uid
}

/** 退出登录、401 或切换账号时清空全部面板缓存 */
export function clearPanelCache(): void {
  cache.clear()
  keyEpochs.clear()
  nsEpochs.clear()
  owner = ''
  generation += 1
}

/** 获取某个缓存键当前的代数令牌（含命名空间代数与键代数），防止在途旧 GET 覆盖更新后的状态 */
export function getPanelToken(key: string): string {
  const ns = namespaceOf(key)
  return `${generation}:${nsEpochs.get(ns) ?? 0}:${keyEpochs.get(key) ?? 0}`
}

export function getPanelCache<T>(key: string): T | undefined {
  const hit = cache.get(key)
  if (!hit) return undefined
  if (Date.now() - hit.updatedAt >= keepAliveMs()) { invalidatePanelCache(key); return undefined }
  hit.updatedAt = Date.now()
  // 命中时移到队尾，维持 LRU 顺序
  cache.delete(key)
  cache.set(key, hit)
  return hit.data as T
}

export function hasPanelCache(key: string): boolean {
  return cache.has(key)
}

/**
 * 将后台校验或首次拉取的结果写入缓存。
 * 若传入 expectedToken 且已过期（期间发生了退出、切号、写操作或强制失效），丢弃并返回 null；
 * 若内容与当前缓存完全一致，只刷新时间戳并返回 false（调用方可跳过 setState，避免无谓重渲染）；
 * 若内容有变化或首次写入，更新缓存并返回 true。
 */
export function putPanelCache<T>(key: string, data: T, expectedToken?: string): boolean | null {
  if (expectedToken !== undefined && expectedToken !== getPanelToken(key)) return null
  const sig = stableSig(data)
  const prev = cache.get(key)
  if (prev && prev.sig === sig) {
    prev.updatedAt = Date.now()
    cache.delete(key)
    cache.set(key, prev)
    return false
  }
  cache.delete(key)
  cache.set(key, { data, sig, updatedAt: Date.now() })
  trim()
  return true
}

/** 本地写操作确认成功后直接更新缓存，同时递增该键代数以拒绝更早发出的在途 GET */
export function setPanelCache<T>(key: string, data: T): void {
  keyEpochs.set(key, (keyEpochs.get(key) ?? 0) + 1)
  cache.delete(key)
  cache.set(key, { data, sig: stableSig(data), updatedAt: Date.now() })
  trim()
}

export function invalidatePanelCache(key: string): void {
  keyEpochs.set(key, (keyEpochs.get(key) ?? 0) + 1)
  cache.delete(key)
}

export function invalidatePanelPrefix(prefix: string): void {
  const ns = namespaceOf(prefix)
  nsEpochs.set(ns, (nsEpochs.get(ns) ?? 0) + 1)
  for (const k of [...cache.keys()]) {
    if (k.startsWith(prefix)) {
      keyEpochs.set(k, (keyEpochs.get(k) ?? 0) + 1)
      cache.delete(k)
    }
  }
}

export const panelKeys = {
  memories: (scope: MemoryScope) => `mem:${scope.kind}:${scope.id}`,
  project: (id: string) => `project:${id}`,
  projectCheckRules: (pid: string) => `check-rules:${pid}`,
  checkRulePlaces: (ruleId: string) => `rule-places:${ruleId}`,
  pendingProposals: (taskId: string) => `pending-proposals:${taskId}`,
  myRulesList: () => 'my-rules:list',
  myRuleCatalog: () => 'my-rules:catalog',
  myRuleDrawings: () => 'my-rules:drawings',
  myRuleDetail: (ruleId: string) => `my-rules:detail:${ruleId}`,
  projectMyRules: (pid: string) => `proj-my-rules:${pid}`,
  libDocs: () => 'lib:docs',
  libSharedDocs: () => 'lib:shared',
  libInfo: () => 'lib:info',
  members: (pid: string) => `members:${pid}`,
  events: (pid: string, uid?: string, seriesId?: string) => `events:${pid}:${uid || ''}:${seriesId || ''}`,
  drawingRules: () => 'drawing-rules:list',
  projectDrawingCounts: (pid: string) => `proj-counts:${pid}`,
}

setInterval(() => { for (const [key, hit] of cache) if (Date.now() - hit.updatedAt >= keepAliveMs()) invalidatePanelCache(key) }, 1000)
