// 阶段 7：我的规则的展示标签、单位换算、同对象同指标分组与更严提示、结果页变化比对。
import type { MyRule, MyRuleCatalog, MyRuleEvalResult, MyRuleObject, MyRuleOp, ResultMyRules } from './types'

export const OBJECT_LABELS: Record<MyRuleObject, string> = {
  room: '房间',
  door: '门',
  unit: '户',
  floor: '楼层',
  stair: '楼梯梯段',
}

export const OBJECT_ORDER: MyRuleObject[] = ['room', 'door', 'unit', 'floor', 'stair']

export const METRIC_LABELS: Record<string, string> = {
  area_m2: '使用面积',
  short_side_m: '短边净宽',
  width_mm: '门宽',
  unit_area_m2: '套内使用面积',
  has_category: '是否含某类房间',
  storey_height_m: '层高',
  flight_width_m: '梯段净宽',
  tread_mm: '踏步宽度',
  riser_mm: '踏步高度',
}

export const METRIC_SHORT_LABELS: Record<string, string> = {
  area_m2: '使用面积',
  short_side_m: '短边',
  width_mm: '门宽',
  unit_area_m2: '套内面积',
  has_category: '房间组成',
  storey_height_m: '层高',
  flight_width_m: '梯段净宽',
  tread_mm: '踏步宽',
  riser_mm: '踏步高',
}

export const OP_LABELS: Record<MyRuleOp, string> = {
  '≥': '不小于 (≥)',
  '≤': '不大于 (≤)',
  '>': '大于 (>)',
  '<': '小于 (<)',
  含: '含',
  不含: '不含',
}

export const NUM_OPS: MyRuleOp[] = ['≥', '≤', '>', '<']
export const CAT_OPS: MyRuleOp[] = ['含', '不含']

const UNIT_FACTOR: Record<string, { dim: 'length' | 'area' | 'count'; k: number }> = {
  mm: { dim: 'length', k: 0.001 },
  毫米: { dim: 'length', k: 0.001 },
  m: { dim: 'length', k: 1 },
  米: { dim: 'length', k: 1 },
  'm²': { dim: 'area', k: 1 },
  m2: { dim: 'area', k: 1 },
  '㎡': { dim: 'area', k: 1 },
  平方米: { dim: 'area', k: 1 },
  个: { dim: 'count', k: 1 },
}

export function unitsForMetric(canonicalUnit: string): string[] {
  const dim = UNIT_FACTOR[canonicalUnit]?.dim
  if (dim === 'length') return canonicalUnit === 'mm' ? ['mm', 'm'] : ['m', 'mm']
  if (dim === 'area') return ['m²']
  return ['个']
}

export const DEFAULT_CATALOG: MyRuleCatalog = {
  objects: {
    room: { area_m2: ['m²', 'R8'], short_side_m: ['m', 'R9'] },
    door: { width_mm: ['mm', 'R4'] },
    unit: { unit_area_m2: ['m²', 'R10'], has_category: ['个', 'R10'] },
    floor: { storey_height_m: ['m', 'R1'] },
    stair: { flight_width_m: ['m', 'R6'], tread_mm: ['mm', 'R5'], riser_mm: ['mm', 'R5'] },
  },
  categories: [
    '卧室', '起居室/客厅', '餐厅', '厨房', '卫生间', '阳台',
    '楼梯间', '电梯井', '电梯前室', '公共走道', '套内过道',
    '储物间', '衣帽间', '设备/管井', '庭院/室外', '其他',
  ],
}

export const DOOR_SIDE_OPTIONS = (cats: string[]) => [...cats, '室外', '阳台/平台']

export function formatValueUnit(r: Pick<MyRule, 'metric' | 'op' | 'value' | 'unit'>): string {
  if (r.metric === 'has_category') return `${r.op} ${r.value}`
  return `${r.op} ${r.value} ${r.unit}`
}

export function shortRequirement(r: Pick<MyRule, 'metric' | 'op' | 'value' | 'unit'>): string {
  const label = METRIC_SHORT_LABELS[r.metric] ?? r.metric
  return `${label} ${formatValueUnit(r)}`
}

export function fullRequirement(r: Pick<MyRule, 'metric' | 'op' | 'value' | 'unit'>): string {
  const label = METRIC_LABELS[r.metric] ?? r.metric
  return `${label} ${formatValueUnit(r)}`
}

export function filterSummary(r: Pick<MyRule, 'object' | 'filter' | 'when'>): string {
  const parts: string[] = []
  const f = r.filter ?? {}
  if (r.object === 'room') {
    parts.push(f.categories?.length ? f.categories.join('、') : '全部房间')
  } else if (r.object === 'door') {
    parts.push(f.sides?.length === 2 ? `${f.sides[0]} ↔ ${f.sides[1]} 的门` : '全部门')
  } else if (r.object === 'unit') {
    parts.push(f.categories?.length ? `含${f.categories.join('、')}的户` : '全部套型')
  } else if (r.object === 'floor') {
    if (f.from != null && f.to != null) parts.push(`${f.from}–${f.to} 层`)
    else if (f.from != null) parts.push(`${f.from} 层及以上`)
    else if (f.to != null) parts.push(`${f.to} 层及以下`)
    else parts.push('全部楼层')
  } else {
    parts.push('全部楼梯梯段')
  }
  const w = r.when ?? {}
  const whenParts: string[] = []
  if (w.stair_type) whenParts.push(`${w.stair_type}楼梯`)
  if (w.project) whenParts.push(w.project)
  if (w.urban === true) whenParts.push('城镇住宅')
  else if (w.urban === false) whenParts.push('非城镇住宅')
  if (w.building_height_m) {
    const { min, max } = w.building_height_m
    if (min != null && max != null) whenParts.push(`建筑高度 ${min}–${max} m`)
    else if (min != null) whenParts.push(`建筑高度 ≥ ${min} m`)
    else if (max != null) whenParts.push(`建筑高度 ≤ ${max} m`)
  }
  if (w.storeys) {
    const { min, max } = w.storeys
    if (min != null && max != null) whenParts.push(`${min}–${max} 层建筑`)
    else if (min != null) whenParts.push(`≥ ${min} 层建筑`)
    else if (max != null) whenParts.push(`≤ ${max} 层建筑`)
  }
  if (whenParts.length) parts.push(`条件：${whenParts.join(' · ')}`)
  return parts.join('；')
}

export function sourceTagLabel(r: Pick<MyRule, 'source'>): string {
  if (r.source.type === '条文') {
    return `${r.source.standard_code} 第 ${r.source.clause_id} 条`
  }
  return '自定义要求'
}

export function sourceDetailHead(r: Pick<MyRule, 'source'>): string {
  if (r.source.type === '条文') {
    const tier = r.source.tier === 'personal' ? '我的规范库' : '官方库'
    return `${r.source.standard_code} 第 ${r.source.clause_id} 条 · ${tier}`
  }
  return '自定义要求 · 未关联条文'
}

export function sourceDetailText(r: Pick<MyRule, 'source'>): string {
  if (r.source.type === '条文') return r.source.text ? `原文：${r.source.text}` : ''
  return r.source.text ? `你的原话：“${r.source.text}”` : ''
}

export function ruleHintNotes(r: MyRule, catalog: MyRuleCatalog | null): string[] {
  const notes: string[] = []
  if (r.pause_reason) notes.push(r.pause_reason)
  const officialId = (catalog ?? DEFAULT_CATALOG).objects[r.object]?.[r.metric]?.[1]
  if (officialId) {
    notes.push(`官方规则 ${officialId} 也在查这一项。两条分别给结论，不合并。`)
  }
  if (r.uncovered?.length) {
    notes.push(`有系统判断不了的条件：「${r.uncovered.join('、')}」。这条规则的结论最多为「需核对」，请自己核对。`)
  }
  return notes
}

export function trialStatCounts(res: MyRuleEvalResult) {
  const pass = res.counts['未发现问题'] ?? 0
  const fail = res.counts['问题'] ?? 0
  const suggest = res.counts['建议'] ?? 0
  const unreadable = res.items.filter(i => i.measured_value === null).length
  const check = Math.max(0, (res.counts['需核对'] ?? 0) - unreadable)
  return { pass, fail, suggest, check, unreadable }
}

/** 将一条规则的数值换算到标准单位（用于同对象同指标规则比较松紧）。 */
function normalizedValue(r: MyRule): number | null {
  if (r.metric === 'has_category' || typeof r.value !== 'number') return null
  const f = UNIT_FACTOR[r.unit]?.k
  return f == null ? null : r.value * f
}

function filterKey(r: MyRule): string {
  const f = r.filter ?? {}
  if (f.categories) return `c:${[...f.categories].sort().join(',')}`
  if (f.sides) return `s:${[...f.sides].sort().join(',')}`
  if (f.from != null || f.to != null) return `f:${f.from ?? ''}-${f.to ?? ''}`
  return ''
}

export interface ProjectRuleGroup {
  key: string
  title: string
  isDuplicate: boolean
  items: { rule: MyRule; stricter: boolean; hints: string[] }[]
}

/** 按 (object, metric) 分组，并标出同筛选同方向里更严的一条（只作提示）。 */
export function groupRulesForProject(rules: MyRule[]): ProjectRuleGroup[] {
  const map = new Map<string, MyRule[]>()
  for (const r of rules) {
    const k = `${r.object}|${r.metric}`
    const list = map.get(k)
    if (list) list.push(r)
    else map.set(k, [r])
  }
  const groups: ProjectRuleGroup[] = []
  for (const [key, list] of map) {
    const [obj, metric] = key.split('|')
    const objLabel = OBJECT_LABELS[obj as MyRuleObject] ?? obj
    const metLabel = METRIC_LABELS[metric] ?? metric
    const isDuplicate = list.length >= 2
    const title = isDuplicate
      ? `${objLabel} · ${metLabel}（同对象同指标，勾选这个项目要用的那条）`
      : `${objLabel} · ${metLabel}`

    // 同一 (filterKey, direction) 且数值可比时，标出严格最严的那条
    const stricterIds = new Set<string>()
    if (isDuplicate) {
      const buckets = new Map<string, { id: string; v: number; strict: boolean; dir: 'high' | 'low' }[]>()
      for (const r of list) {
        const v = normalizedValue(r)
        if (v === null) continue
        const dir = r.op === '≥' || r.op === '>' ? 'high' : r.op === '≤' || r.op === '<' ? 'low' : null
        if (!dir) continue
        const bk = `${filterKey(r)}|${dir}`
        const arr = buckets.get(bk) ?? []
        arr.push({ id: r.rule_id, v, strict: r.op === '>' || r.op === '<', dir })
        buckets.set(bk, arr)
      }
      for (const arr of buckets.values()) {
        if (arr.length < 2) continue
        const score = (x: typeof arr[number]) => (x.dir === 'high' ? x.v : -x.v)
        let best = arr[0]
        let tied = false
        for (let i = 1; i < arr.length; i++) {
          const a = score(arr[i]), b = score(best)
          if (Math.abs(a - b) < 1e-9) {
            if (arr[i].strict !== best.strict) {
              if (arr[i].strict) { best = arr[i]; tied = false }
            } else {
              tied = true
            }
          } else if (a > b) {
            best = arr[i]
            tied = false
          }
        }
        if (!tied) stricterIds.add(best.id)
      }
    }

    groups.push({
      key,
      title,
      isDuplicate,
      items: list.map(rule => {
        const stricter = stricterIds.has(rule.rule_id)
        const hints: string[] = []
        if (stricter) hints.push('比另一条更严')
        if (rule.uncovered?.length) hints.push('有系统判断不了的条件，结论最多「需核对」')
        if (rule.status === '已暂停') hints.push(rule.pause_reason ? `已暂停：${rule.pause_reason}` : '已暂停，恢复后才会生效')
        return { rule, stricter, hints }
      }),
    })
  }
  return groups
}

/** 比对当前生效规则列表与图纸结果里的 result.my_rules，返回变化说明（无变化时返回 null）。 */
export function detectMyRulesChange(activeRules: MyRule[], resultMyRules: ResultMyRules | undefined, dirtyAfterResult = false): string | null {
  const active = activeRules.filter(r => r.status !== '已暂停')
  const prev = resultMyRules?.rules ?? []
  if (active.length === 0 && prev.length === 0) return null
  const activeMap = new Map(active.map(r => [r.rule_id, r]))
  const prevMap = new Map(prev.map(r => [r.rule_id, r]))
  let added = 0
  let removed = 0
  let changed = 0
  for (const [id, r] of activeMap) {
    const p = prevMap.get(id)
    if (!p) added++
    else if (p.status !== r.status || p.name !== r.name || p.source_label !== sourceTagLabel(r)) changed++
  }
  for (const id of prevMap.keys()) {
    if (!activeMap.has(id)) removed++
  }
  if (added === 0 && removed === 0 && changed === 0) {
    return dirtyAfterResult ? '规则内容已更新' : null
  }
  const parts: string[] = []
  if (added) parts.push(`新增 ${added} 条`)
  if (removed) parts.push(`移除 ${removed} 条`)
  if (changed) parts.push(`更新 ${changed} 条`)
  return parts.join('、')
}

/* ---------- 同标签页内的轻量通知（编辑规则 / 修改项目勾选 / 评论收录后通知打开中的图纸页） ---------- */
let myRulesRevision = 0
const listeners = new Set<() => void>()
export function notifyMyRulesChanged() {
  myRulesRevision++
  for (const fn of listeners) fn()
}
export function getMyRulesRevision() {
  return myRulesRevision
}
export function subscribeMyRulesChanged(fn: () => void) {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}
