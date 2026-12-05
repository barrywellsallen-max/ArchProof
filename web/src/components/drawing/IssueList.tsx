import { ConclusionNotes } from './annoShared'
// 问题清单（前端打磨 11/08，结果页右侧边栏上半）：按档位分组（问题 / 建议 / 需核对），"本次新增"单独一组；
// 同一原因合并的多处（批注编号的 group 相同）合成一条，可展开每一处。每条带复查结论标签与逐条反馈。
// 点条目 → 图切到对应图名、定位并弹出该条浮窗；点图上编号 → 清单滚动并高亮对应条目。只按接口字段渲染。
// 前端打磨第三轮：顶部摘要卡移到标题行（不再在清单中重复）；检查对象与第一行中推测的类别按接口分段（item_parts / line1_parts）浅色显示"推测"。
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { AppliedRuleItem, ConfirmDiff, ConfirmDiffItem, DrawingAnnotations, DrawingSummary, ItemFeedback, MyRuleItem, MyRuleStatus, RecheckVerdict, RevisionRow } from '../../types'
import { IconChevron } from '../Icons'
import { ActionIcon, FeedbackBox, isRowHandled, rowLabel, type SendFeedback } from './annoShared'
import { RecheckTag } from './Recheck'
import { VerdictTag } from './Result'
import { RuleNote, ruleKey, type ExcludedInfo } from './rules/ResultRules'

const GROUPS = ['本次新增', '问题', '建议', '需核对'] as const
type GroupKey = typeof GROUPS[number]
interface Entry { group: string; rows: RevisionRow[]; label?: RecheckVerdict }

export interface MyRuleListEntry {
  code: string
  annoCode?: string
  ruleId: string
  ruleName: string
  ruleStatus: MyRuleStatus
  sourceLabel: string
  item: MyRuleItem
  row?: RevisionRow
}

export interface MyRulesListInfo {
  entries: MyRuleListEntry[]
  counts?: DrawingSummary
  changedReason: string | null
  rejudging: boolean
  rejudgeErr: string
  onRejudge?: () => void
  onPickItem: (entry: MyRuleListEntry) => void
  onOpenRule: (ruleId: string) => void
}

const isMyRuleRow = (r: RevisionRow) => r.rule_id.startsWith('my-')

/** 按档位分组（本次新增单独一组）、同一原因合并成一条：清单与右上卡片标签上的条数共用；我的规则（rule_id 以 my- 开头）单列，不计入官方组。 */
export function groupRows(rows: RevisionRow[], labels?: Record<string, RecheckVerdict>): Record<GroupKey, Entry[]> {
  const out: Record<GroupKey, Entry[]> = { 本次新增: [], 问题: [], 建议: [], 需核对: [] }
  const byGroup = new Map<string, Entry>()
  for (const r of rows) {
    if (isMyRuleRow(r)) continue
    const lab = rowLabel(labels, r)
    const key = `${lab === '本次新增' ? '新' : ''}${r.group}|${r.status}`
    let e = byGroup.get(key)
    if (!e) {
      e = { group: r.group, rows: [], label: lab }
      byGroup.set(key, e)
      const g: GroupKey = lab === '本次新增' ? '本次新增' : (r.status as GroupKey)
      ;(out[g] ?? out['需核对']).push(e)
    }
    e.rows.push(r)
  }
  return out
}
export const entryCount = (rows: RevisionRow[], labels?: Record<string, RecheckVerdict>) => { const g = groupRows(rows, labels); return GROUPS.reduce((n, k) => n + g[k].length, 0) }

/** 阶段 4（画板 Ⓕ）：按核对口径套用的位置、不符合条件未套用的原因、你排除的位置；没有口径时不传，清单与原来逐字节相同 */
export interface RuleListInfo {
  applied: AppliedRuleItem[]; notApplied: Map<string, string>; excluded: Map<string, ExcludedInfo>
  selected: string; onPick: (it: AppliedRuleItem) => void; onUnexclude?: (info: ExcludedInfo, objectId: string) => void
}

/** 按你的核对口径（阶段 4，画板 Ⓕ）：在"需核对"之后；每项写位置与"按你在「X」的核对口径"，点开浮窗 */
function RuleGroup({ info }: { info: RuleListInfo }) {
  const [open, setOpen] = useState(true)
  return (
    <section className="il-group il-rule" data-testid="list-group-rule" data-group="按你的核对口径">
      <button className="il-ghead" aria-expanded={open} data-testid="list-group-toggle-rule" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>
        <b className="il-diff-title" data-testid="rule-group-title">按你的核对口径 {info.applied.length}</b>
      </button>
      {open && (
        <ul className="il-items">
          {info.applied.map(it => (
            <li key={ruleKey(it)} className={'il-item' + (info.selected === ruleKey(it) ? ' on' : '')} data-testid="rule-item" data-rule={it.rule_id} data-object={it.room_object_id}>
              <button className="il-main" data-anno-keep onClick={() => info.onPick(it)} title="点一下在图上查看">
                <span className="il-head"><span className="il-obj" data-testid="rule-item-place">{it.place}</span></span>
                <span className="small muted il-place" data-testid="rule-item-change">原：{it.before_status} → {it.after_status}</span>
                <span className="small pop-basis-user" data-testid="rule-item-note">{it.note}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/** 因你的确认而变化（阶段 3，画板 Ⓓ）：与 version 0 逐条对比结论变化的检查项；标题的 a → b 取 summary 的"需核对" */
function DiffGroup({ diff, noteFor, onPick, selectedKey, deleted }: { diff: ConfirmDiff; deleted?: ReactNode; noteFor: (it: ConfirmDiffItem) => string; onPick: (it: ConfirmDiffItem) => void; selectedKey: string }) {
  const [open, setOpen] = useState(true)
  const sum = diff.summary['需核对']
  return (
    <section className="il-group il-diff" data-testid="list-group-diff" data-group="因你的确认而变化">
      <button className="il-ghead" aria-expanded={open} data-testid="list-group-toggle-diff" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>
        <b className="il-diff-title" data-testid="diff-title">因你的确认而变化 {diff.items.length}{sum ? `（需核对 ${sum[0]} → ${sum[1]}）` : ''}</b>
      </button>
      {open && (
        <ul className="il-items">
          {diff.items.map(it => {
            const note = noteFor(it)
            return (
              <li key={it.key} className={'il-item' + (selectedKey === it.key ? ' on' : '')} data-testid="diff-item" data-key={it.key} data-before={it.before ?? ''} data-after={it.after ?? ''}>
                <button className="il-main" data-anno-keep onClick={() => onPick(it)} title={`${it.rule}（点一下在图上查看）`}>
                  <span className="il-head"><b className="rev-code">{it.rule}</b><span className="il-obj" data-testid="diff-object">{it.object}</span></span>
                  <span className="small muted il-place" data-testid="diff-change">原：{it.before ?? '没有这一项'} → {it.after ?? '不再判定'}</span>
                  {note && <span className="small pop-basis-user" data-testid="diff-note">{note}</span>}
                </button>
              </li>
            )
          })}
        </ul>
      )}
      {open && deleted}
    </section>
  )
}

/** 位置第二行（P7）：接口 place 字段——图名未识别时不写、图框只在多图框时写、推测的房间用浅色加"推测"；旧结果没有 place 时退回原文字 */
function Place({ r }: { r: RevisionRow }) {
  const p = r.place
  if (!p) return <>{[r.view && r.view !== '其他图面' ? r.view : '', r.location && !r.view?.includes(r.location) ? r.location : ''].filter(Boolean).join(' / ') || r.object}</>
  const obj = r.item || r.object
  // 没有任何位置信息、只剩检查对象本身（如"整体"）时不重复显示（对象已在首行）
  if (!p.view && !p.sheet && !p.floors && !p.axis && p.rooms.length === 1 && !('sep' in p.rooms[0]) && p.rooms[0].text === obj) return null
  const parts: React.ReactNode[] = []
  if (p.view) parts.push(<span key="v">{p.view}</span>)
  if (p.sheet) parts.push(<span key="s">{p.sheet}</span>)
  if (p.floors) parts.push(<span key="f">{p.floors}</span>)
  if (p.rooms.length) parts.push(<span key="r">{p.rooms.map((x, i) => 'sep' in x
    ? <span key={i} className="pl-sep"> {x.sep} </span>
    : <span key={i} className={x.guess ? 'pl-guess' : undefined} data-testid={x.guess ? 'place-guess' : undefined}>{x.text}{x.guess && <small className="pl-guess-tag">推测</small>}</span>)}</span>)
  if (p.axis) parts.push(<span key="a">{p.axis}</span>)
  return <>{parts.flatMap((x, i) => (i ? [<span key={'d' + i} className="pl-dot"> · </span>, x] : [x]))}</>
}

/** 依据条文：默认收起，展开看条文原文（接口给的 clause_text，原文不改写） */
function Basis({ row }: { row: RevisionRow }) {
  const [open, setOpen] = useState(false)
  if (!row.basis) return null
  return (
    <div className="small">
      <button className="clause-btn" aria-expanded={open} data-testid="rev-basis" data-anno-keep onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={12} /></span>依据：{row.basis}
      </button>
      {open && <div className="rev-clause" data-testid="rev-clause">{row.clause_text || '条文原文暂不可用'}</div>}
    </div>
  )
}

function EntryRow({ e, selected, readOnly, onPick, onSend, open, setOpen, rules, waiveFor }: {
  e: Entry; selected: string; readOnly: boolean; onPick: (code: string) => void; onSend: SendFeedback; open: boolean; setOpen: (v: boolean) => void; rules?: RuleListInfo
  waiveFor?: (row: RevisionRow) => ReactNode
}) {
  const first = e.rows[0]
  const multi = e.rows.length > 1
  const on = e.rows.some(r => r.code === selected)
  const [membersOpen, setMembersOpen] = useState(false)
  useEffect(() => { if (on && selected !== first.code) setMembersOpen(true) }, [on, selected, first.code])
  return (
    <li className={'il-item tidy-item' + (on ? ' on' : '')} data-testid="list-item" data-group={e.group} data-code={first.code} data-status={first.status} data-rule={first.rule_id} data-object={first.object_id} data-count={e.rows.length}>
      <div className="il-row">
        <button className="il-main" title={`${first.rule_id} ${first.rule_name}`} data-anno-keep aria-expanded={open} onClick={() => { setOpen(!open); onPick(first.code) }}>
          <span className="il-head">
            <span className={'tidy-dot ' + (first.status === '问题' ? 'fail' : first.status === '建议' ? 'warn' : 'check')} />
            <b className="rev-code" data-testid="list-code">{multi ? e.group : first.code}</b>
            {e.label && <RecheckTag v={e.label} />}
            <span className={'tidy-line' + (open ? ' expanded' : '')} data-testid="list-conclusion">{first.brief || first.line2 || first.finding}</span>
            {multi && <span className="tag tag-neutral" data-testid="list-count">{e.rows.length} 处</span>}
            <IconChevron size={12} />
          </span>
        </button>
      </div>
      {open && <div className="tidy-detail" data-testid="list-detail">
        <ConclusionNotes row={first} />
        <Basis row={first} />
        {multi && <details open={membersOpen} onToggle={ev => setMembersOpen(ev.currentTarget.open)}><summary data-testid="members-toggle" aria-expanded={membersOpen}>逐处查看（{e.rows.length}）</summary><ul className="il-members" data-testid="members">{e.rows.map(r => <li key={r.key} className={'il-member' + (r.code === selected ? ' on' : '')} data-testid="member" data-code={r.code}>
          <button className="il-mbtn" data-anno-keep onClick={() => onPick(r.code)}><b>{r.code}</b><Place r={r} /></button>
          {waiveFor?.(r) ?? <FeedbackBox row={r} readOnly={readOnly} onSend={onSend} compact />}
          {!r.page_id && <span className="small muted" data-testid="no-place">无图上位置</span>}
        </li>)}</ul></details>}
        {!multi && (waiveFor?.(first) ?? <FeedbackBox row={first} readOnly={readOnly} onSend={onSend} compact />)}
        {rules && first.status === '需核对' && <RuleNote objectId={first.object_id} notApplied={rules.notApplied} excluded={rules.excluded} onUnexclude={rules.onUnexclude} readOnly={readOnly} />}
      </div>}
    </li>
  )
}

function syntheticRow(e: MyRuleListEntry): RevisionRow {
  const it = e.item
  return {
    key: `my-${e.ruleId}|${it.object_id}|1`,
    code: e.annoCode ?? e.code,
    group: e.annoCode ?? e.code,
    rule_id: `my-${e.ruleId}`,
    rule_name: `我的规则 / ${e.ruleName}`,
    object_id: it.object_id,
    nth: 1,
    status: it.status,
    view: it.location?.view ?? '',
    floors: it.location?.floors ?? [],
    location: it.location?.text ?? '',
    object: it.item,
    line1: it.anno?.line1 ?? it.finding,
    line2: it.anno?.line2 ?? it.finding,
    brief: it.brief,
    notes: it.notes,
    finding: it.finding,
    basis: '',
    clause_text: '',
    suggestion: '',
    has_suggestion: false,
    page_id: null,
  }
}

/** 阶段 7（画板 Ⓓ S8Result.dc.html）：我的规则分组，位于官方 问题 / 建议 / 需核对 之后。 */
function MyRulesGroup({ info, selected, readOnly, onSend }: {
  info: MyRulesListInfo; selected: string; readOnly: boolean; onSend: SendFeedback
}) {
  const [open, setOpen] = useState(true)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})

  useEffect(() => {
    if (!selected) return
    const hit = info.entries.find(e => e.annoCode === selected || e.code === selected)
    if (hit) {
      setOpen(true)
      setExpanded(cur => (cur[hit.code] ? cur : { ...cur, [hit.code]: true }))
    }
  }, [selected, info.entries])

  return (
    <section className="il-group il-my-rules" data-testid="list-group-my-rules" data-group="我的规则">
      <button className="il-ghead" aria-expanded={open} data-testid="list-group-toggle-my-rules" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>
        <span className="tag mr-tag-mine">我的规则</span>
        <span className="small muted" data-testid="list-group-count-my-rules">{info.entries.length} 条</span>
      </button>
      {open && (
        <ul className="il-items">
          {info.entries.map(e => {
            const it = e.item
            const isOpen = !!expanded[e.code]
            const isSel = !!selected && (e.annoCode === selected || e.code === selected)
            const dotCls = it.status === '问题' ? 'fail' : it.status === '建议' ? 'warn' : 'check'
            const fbRow = e.row ?? syntheticRow(e)
            return (
              <li
                key={e.code + '|' + it.object_id}
                className={'il-item tidy-item' + (isSel ? ' on' : '')}
                data-testid="my-rule-list-item"
                data-code={e.annoCode ?? e.code}
                data-display-code={e.code}
                data-rule-id={e.ruleId}
                data-status={it.status}
              >
                <div className="il-row">
                  <button
                    type="button"
                    className="il-main"
                    title={`我的规则 · ${e.ruleName}`}
                    data-anno-keep
                    aria-expanded={isOpen}
                    onClick={() => {
                      setExpanded(cur => ({ ...cur, [e.code]: !cur[e.code] }))
                      info.onPickItem(e)
                    }}
                  >
                    <span className="il-head">
                      <span className={'tidy-dot ' + dotCls} />
                      <b className="rev-code" data-testid="my-rule-code">{e.code}</b>
                      <span className={'tidy-line' + (isOpen ? ' expanded' : '')} data-testid="my-rule-conclusion">{it.brief || it.finding}</span>
                      <IconChevron size={12} />
                    </span>
                  </button>
                </div>
                {isOpen && (
                  <div className="tidy-detail" data-testid="my-rule-list-detail">
                    <div className="mr-result-tags" data-testid="my-rule-tags">
                      <span className="tag mr-tag-mine">我的规则</span>
                      {e.ruleStatus === '待验收' && <span className="tag mr-tag-pending-dash" data-testid="my-rule-pending-tag">待验收</span>}
                      <span className="tag mr-tag-src" data-testid="my-rule-source-tag">{e.sourceLabel}</span>
                      {(it.notes ?? []).map(n => <span className="tag mr-tag-src" key={n}>{n}</span>)}
                    </div>
                    {it.status === '需核对' && it.finding !== it.brief && (
                      <div className="small muted" data-testid="my-rule-finding">{it.finding}</div>
                    )}
                    <button
                      type="button"
                      className="btn btn-ghost small mr-result-link"
                      data-testid="my-rule-link"
                      data-anno-keep
                      onClick={() => info.onOpenRule(e.ruleId)}
                    >
                      规则：{e.ruleName}{e.ruleStatus === '待验收' ? '（去「我的规则」验收）' : ''} ›
                    </button>
                    <FeedbackBox row={fbRow} readOnly={readOnly} onSend={onSend} compact />
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

/** 已处理条目的紧凑标记：保留 √ / × / 备注标记 */
function HandledBadge({ fb }: { fb?: ItemFeedback | null }) {
  if (!fb) return null
  const v = fb.value
  return (
    <span className="handled-badges">
      {v === 'resolved' && <span className="handled-badge is-resolved" data-testid="handled-badge" data-value="resolved" title="已解决"><ActionIcon kind="resolved" /></span>}
      {v === 'disagree' && <span className="handled-badge is-disagree" data-testid="handled-badge" data-value="disagree" title="不认同"><ActionIcon kind="disagree" /></span>}
      {v === 'noted' && <span className="handled-badge is-noted" data-testid="handled-badge" data-value="noted" title={fb.note ? `备注：${fb.note}` : '已备注'}><ActionIcon kind="comment" /></span>}
      {(v === 'resolved' || v === 'disagree') && fb.note && <span className="handled-badge is-note-extra" data-testid="handled-note-badge" title={`备注：${fb.note}`}><ActionIcon kind="comment" /></span>}
    </span>
  )
}

export function IssueList({ data, labels, selected, readOnly, onPick, onSend, head, confirmDiff, diffNote, onPickDiff, diffSelected = '', deletedRooms, rules, waiveFor, myRules, revealHandledKey = 0 }: {
  data: DrawingAnnotations; labels?: Record<string, RecheckVerdict>; selected: string; readOnly: boolean
  onPick: (code: string) => void; onSend: SendFeedback; head?: React.ReactNode
  /** 阶段 3：因你的确认而变化（result.confirm_diff）、每条的注明与点条目的处理 */
  deletedRooms?: ReactNode; confirmDiff?: ConfirmDiff; diffNote?: (it: ConfirmDiffItem) => string; onPickDiff?: (it: ConfirmDiffItem) => void; diffSelected?: string
  /** 阶段 4：按核对口径套用的位置等（没有口径时不传） */
  rules?: RuleListInfo
  /** V0.10：检查项"记为口径：此类不检查"操作 */
  waiveFor?: (row: RevisionRow) => ReactNode
  /** 阶段 7：我的规则分组与变化提示（没有 result.my_rules 且无变化时不传） */
  myRules?: MyRulesListInfo
  /** 从浮窗点击"在问题清单中查看"时递增，用于展开已处理组并滚到对应条目 */
  revealHandledKey?: number
}) {
  const officialRows = useMemo(() => data.rows.filter(r => !isMyRuleRow(r)), [data.rows])
  const allGroups = useMemo(() => groupRows(officialRows, labels), [officialRows, labels])
  const unhandledOfficial = useMemo(() => officialRows.filter(r => !isRowHandled(r)), [officialRows])
  const handledOfficial = useMemo(() => officialRows.filter(isRowHandled), [officialRows])
  const groups = useMemo(() => groupRows(unhandledOfficial, labels), [unhandledOfficial, labels])
  const myEntries = myRules?.entries ?? []
  const activeMyEntries = useMemo(() => myEntries.filter(e => !isRowHandled(e.row)), [myEntries])
  const handledMyEntries = useMemo(() => myEntries.filter(e => isRowHandled(e.row)), [myEntries])
  const activeMyRules = useMemo<MyRulesListInfo | undefined>(() => (myRules ? { ...myRules, entries: activeMyEntries } : undefined), [myRules, activeMyEntries])
  const handledRowCount = handledOfficial.length + handledMyEntries.length
  const handledEntryCount = useMemo(
    () => GROUPS.reduce((n, g) => n + allGroups[g].filter(e => e.rows.every(isRowHandled)).length, 0) + handledMyEntries.length,
    [allGroups, handledMyEntries.length],
  )
  // 需核对的条目多，默认收起；问题、建议、本次新增默认展开；已处理组默认收起
  const [closed, setClosed] = useState<Record<string, boolean>>({ 需核对: true })
  const [openMembers, setOpenMembers] = useState<Record<string, boolean>>({})
  const [handledOpen, setHandledOpen] = useState(false)
  const [handledExpanded, setHandledExpanded] = useState<Record<string, boolean>>({})
  const box = useRef<HTMLDivElement>(null)

  // 图上点了编号（或别处选中）：展开所在分组与合并项，清单内滚动到该条并高亮（只滚动清单自身）
  useEffect(() => {
    if (!selected) return
    for (const g of GROUPS) {
      const e = groups[g].find(x => x.rows.some(r => r.code === selected))
      if (!e) continue
      if (closed[g]) setClosed(c => ({ ...c, [g]: false }))
      const k = `${g}|${e.group}`
      if (e.rows.length > 1 && e.rows[0].code !== selected && !openMembers[k]) setOpenMembers(o => ({ ...o, [k]: true }))
      break
    }
  }, [selected])           // eslint-disable-line react-hooks/exhaustive-deps
  // 从浮窗点"在问题清单中查看"时，若当前选中的是已处理条目，则展开"已处理"组与该条目
  useEffect(() => {
    if (!revealHandledKey || !selected) return
    const ho = handledOfficial.find(r => r.code === selected)
    if (ho) {
      setHandledOpen(true)
      setHandledExpanded(cur => ({ ...cur, [ho.key]: true }))
      return
    }
    const hm = handledMyEntries.find(e => e.annoCode === selected || e.code === selected)
    if (hm) {
      const ek = `my|${hm.code}|${hm.item.object_id}`
      setHandledOpen(true)
      setHandledExpanded(cur => ({ ...cur, [ek]: true }))
    }
  }, [revealHandledKey])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!selected || !box.current) return
    const t = setTimeout(() => {
      const root = box.current
      if (!root) return
      const el = root.querySelector<HTMLElement>(`[data-testid="member"][data-code="${CSS.escape(selected)}"]`)
        ?? root.querySelector<HTMLElement>(`[data-testid="list-item"].on`)
        ?? root.querySelector<HTMLElement>(`[data-testid="my-rule-list-item"].on`)
        ?? root.querySelector<HTMLElement>(`[data-testid="handled-item"].on`)
      if (!el) return
      // 只滚动清单所在的滚动容器（阶段 3 任务 ③：右上卡片的内容区；退回显示 / 管理后台时是清单自身），页面不跳动
      let c: HTMLElement | null = root
      while (c && !/(auto|scroll)/.test(getComputedStyle(c).overflowY)) c = c.parentElement
      if (!c) return
      const er = el.getBoundingClientRect(), cr = c.getBoundingClientRect()
      if (er.top < cr.top + 4 || er.bottom > cr.bottom - 4) c.scrollTop = c.scrollTop + er.top - cr.top - 12
    }, 30)
    return () => clearTimeout(t)
  }, [selected, closed, openMembers, handledOpen, handledExpanded])

  const totalItems = useMemo(
    () => GROUPS.reduce((n, g) => n + allGroups[g].length, 0) + myEntries.length,
    [allGroups, myEntries.length],
  )
  const unhandledCount = unhandledOfficial.length + activeMyEntries.length
  return (
    <div className="il" ref={box} data-testid="issue-list">
      {myRules?.changedReason && myRules.onRejudge && !readOnly && (
        <div className="mr-changed-bar" role="status" data-testid="my-rules-changed-banner">
          <span className="grow">我的规则有变化（{myRules.changedReason}），可按新规则重新判定</span>
          <button type="button" className="btn btn-secondary btn-sm mr-rejudge-btn" data-testid="my-rules-rejudge" disabled={myRules.rejudging} onClick={myRules.onRejudge}>
            {myRules.rejudging ? '判定中…' : '重新判定'}
          </button>
        </div>
      )}
      {myRules?.rejudgeErr && <div className="small a-error" role="alert" data-testid="my-rules-rejudge-err">{myRules.rejudgeErr}</div>}
      <div className="tidy-summary small muted">
        {head}
        <span data-testid="fb-counts">已处理 {handledEntryCount}/{totalItems}</span>
      </div>
      {myRules?.counts && (
        <div className="mr-counts-line small muted" data-testid="my-rules-counts">
          我的规则：问题 {myRules.counts.问题}{myRules.counts.建议 > 0 ? ` · 建议 ${myRules.counts.建议}` : ''} · 需核对 {myRules.counts.需核对}
        </div>
      )}
      {allGroups['问题'].length + allGroups['建议'].length + allGroups['本次新增'].length === 0 && (
        <div className="issues-empty" data-testid="issues-empty">
          <div>未发现问题或建议的项</div>
          {allGroups['需核对'].length > 0 && <div className="small muted">有需核对的项，见下方"需核对"一组。</div>}
        </div>
      )}
      {unhandledCount === 0 && handledRowCount > 0 && (
        <div className="issues-empty" data-testid="all-handled-empty">
          <div className="small muted">全部条目已处理，可在下方「已处理」中查看或撤销。</div>
        </div>
      )}
      {GROUPS.map(g => {
        const es = groups[g]
        if (!es.length) return null
        const isOpen = !closed[g]
        return (
          <section key={g} className={'il-group' + (g === '本次新增' ? ' il-new' : '')} data-testid={g === '本次新增' ? 'issues-new' : `list-group-${g}`} data-group={g}>
            <button className="il-ghead" aria-expanded={isOpen} data-testid={`list-group-toggle-${g}`} onClick={() => setClosed(c => ({ ...c, [g]: isOpen }))}>
              <span className={'chev' + (isOpen ? ' open' : '')}><IconChevron size={14} /></span>
              {g === '本次新增' ? <RecheckTag v="本次新增" testId="group-new-tag" /> : <VerdictTag v={g} />}
              <span className="small muted" data-testid={g === '本次新增' ? 'issues-new-count' : `list-group-count-${g}`}>{es.length} 条{g === '本次新增' ? ' · 上一版没有、这次出现' : ''}</span>
            </button>
            {isOpen && (
              <ul className="il-items">
                {es.map(e => {
                  const k = `${g}|${e.group}`
                  return <EntryRow key={k} e={e} selected={selected} readOnly={readOnly} onPick={onPick} onSend={onSend} rules={rules} waiveFor={waiveFor}
                    open={!!openMembers[k]} setOpen={v => setOpenMembers(o => ({ ...o, [k]: v }))} />
                })}
              </ul>
            )}
          </section>
        )
      })}
      {activeMyRules && activeMyRules.entries.length > 0 && <MyRulesGroup info={activeMyRules} selected={selected} readOnly={readOnly} onSend={onSend} />}
      {rules && rules.applied.length > 0 && <RuleGroup info={rules} />}
      {((confirmDiff?.items.length ?? 0) > 0 || deletedRooms) && <DiffGroup deleted={deletedRooms} diff={confirmDiff ?? { items: [], summary: {} }} noteFor={diffNote ?? (() => '')} onPick={onPickDiff ?? (() => undefined)} selectedKey={diffSelected} />}
      {handledRowCount > 0 && (
        <section className="il-group il-handled" data-testid="list-group-handled" data-group="已处理">
          <button className="il-ghead" aria-expanded={handledOpen} data-testid="list-group-toggle-handled" onClick={() => setHandledOpen(o => !o)}>
            <span className={'chev' + (handledOpen ? ' open' : '')}><IconChevron size={14} /></span>
            <span className="tag tag-neutral">已处理</span>
            <span className="small muted" data-testid="list-group-count-handled">{handledRowCount} 条</span>
          </button>
          {handledOpen && (
            <ul className="il-items">
              {handledOfficial.map(r => {
                const isOpen = !!handledExpanded[r.key]
                const isSel = r.code === selected
                const lab = rowLabel(labels, r)
                const dotCls = r.status === '问题' ? 'fail' : r.status === '建议' ? 'warn' : 'check'
                return (
                  <li key={r.key} className={'il-item tidy-item il-handled-item' + (isSel ? ' on' : '')} data-testid="handled-item" data-code={r.code} data-group={r.group} data-status={r.status} data-rule={r.rule_id} data-object={r.object_id}>
                    <div className="il-row">
                      <button className="il-main" title={`${r.rule_id} ${r.rule_name}`} data-anno-keep aria-expanded={isOpen} onClick={() => { setHandledExpanded(cur => ({ ...cur, [r.key]: !cur[r.key] })); onPick(r.code) }}>
                        <span className="il-head">
                          <span className={'tidy-dot ' + dotCls} data-testid="handled-dot" />
                          <b className="rev-code" data-testid="list-code">{r.code}</b>
                          {lab && <RecheckTag v={lab} />}
                          <span className={'tidy-line' + (isOpen ? ' expanded' : '')} data-testid="list-conclusion">{r.brief || r.line2 || r.finding}</span>
                          <HandledBadge fb={r.feedback} />
                          <IconChevron size={12} />
                        </span>
                      </button>
                    </div>
                    {isOpen && (
                      <div className="tidy-detail" data-testid="list-detail">
                        <ConclusionNotes row={r} />
                        <Basis row={r} />
                        {waiveFor?.(r) ?? <FeedbackBox row={r} readOnly={readOnly} onSend={onSend} compact />}
                        {!r.page_id && <span className="small muted" data-testid="no-place">无图上位置</span>}
                        {rules && r.status === '需核对' && <RuleNote objectId={r.object_id} notApplied={rules.notApplied} excluded={rules.excluded} onUnexclude={rules.onUnexclude} readOnly={readOnly} />}
                      </div>
                    )}
                  </li>
                )
              })}
              {handledMyEntries.map(e => {
                const it = e.item
                const ek = `my|${e.code}|${it.object_id}`
                const isOpen = !!handledExpanded[ek]
                const isSel = !!selected && (e.annoCode === selected || e.code === selected)
                const dotCls = it.status === '问题' ? 'fail' : it.status === '建议' ? 'warn' : 'check'
                const fbRow = e.row ?? syntheticRow(e)
                return (
                  <li key={ek} className={'il-item tidy-item il-handled-item' + (isSel ? ' on' : '')} data-testid="handled-item" data-kind="my-rule" data-code={e.annoCode ?? e.code} data-display-code={e.code} data-rule-id={e.ruleId} data-status={it.status}>
                    <div className="il-row">
                      <button type="button" className="il-main" title={`我的规则 · ${e.ruleName}`} data-anno-keep aria-expanded={isOpen} onClick={() => { setHandledExpanded(cur => ({ ...cur, [ek]: !cur[ek] })); myRules!.onPickItem(e) }}>
                        <span className="il-head">
                          <span className={'tidy-dot ' + dotCls} data-testid="handled-dot" />
                          <b className="rev-code" data-testid="my-rule-code">{e.code}</b>
                          <span className="tag mr-tag-mine">我的规则</span>
                          <span className={'tidy-line' + (isOpen ? ' expanded' : '')} data-testid="my-rule-conclusion">{it.brief || it.finding}</span>
                          <HandledBadge fb={fbRow.feedback} />
                          <IconChevron size={12} />
                        </span>
                      </button>
                    </div>
                    {isOpen && (
                      <div className="tidy-detail" data-testid="my-rule-list-detail">
                        <div className="mr-result-tags" data-testid="my-rule-tags">
                          <span className="tag mr-tag-mine">我的规则</span>
                          {e.ruleStatus === '待验收' && <span className="tag mr-tag-pending-dash" data-testid="my-rule-pending-tag">待验收</span>}
                          <span className="tag mr-tag-src" data-testid="my-rule-source-tag">{e.sourceLabel}</span>
                          {(it.notes ?? []).map(n => <span className="tag mr-tag-src" key={n}>{n}</span>)}
                        </div>
                        {it.status === '需核对' && it.finding !== it.brief && (
                          <div className="small muted" data-testid="my-rule-finding">{it.finding}</div>
                        )}
                        <button type="button" className="btn btn-ghost small mr-result-link" data-testid="my-rule-link" data-anno-keep onClick={() => myRules!.onOpenRule(e.ruleId)}>
                          规则：{e.ruleName}{e.ruleStatus === '待验收' ? '（去「我的规则」验收）' : ''} ›
                        </button>
                        <FeedbackBox row={fbRow} readOnly={readOnly} onSend={onSend} compact />
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
        </section>
      )}
    </div>
  )
}
