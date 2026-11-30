// 问题清单（前端打磨 11/08，结果页右侧边栏上半）：按档位分组（问题 / 建议 / 需核对），"本次新增"单独一组；
// 同一原因合并的多处（批注编号的 group 相同）合成一条，可展开每一处。每条带复查结论标签与逐条反馈。
// 点条目 → 图切到对应图名、定位并弹出该条浮窗；点图上编号 → 清单滚动并高亮对应条目。只按接口字段渲染。
// 前端打磨第三轮：顶部摘要卡移到标题行（不再在清单中重复）；检查对象与第一行中推测的类别按接口分段（item_parts / line1_parts）浅色显示"推测"。
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { AppliedRuleItem, ConfirmDiff, ConfirmDiffItem, DrawingAnnotations, FeedbackValue, RecheckVerdict, RevisionRow } from '../../types'
import { IconChevron } from '../Icons'
import { FB_SHORT, FeedbackBox, GuessText, rowLabel, type SendFeedback } from './annoShared'
import { RecheckTag } from './Recheck'
import { VerdictTag } from './Result'
import { RuleNote, ruleKey, type ExcludedInfo } from './rules/ResultRules'

const GROUPS = ['本次新增', '问题', '建议', '需核对'] as const
type GroupKey = typeof GROUPS[number]
interface Entry { group: string; rows: RevisionRow[]; label?: RecheckVerdict }

/** 按档位分组（本次新增单独一组）、同一原因合并成一条：清单与右上卡片标签上的条数共用 */
export function groupRows(rows: RevisionRow[], labels?: Record<string, RecheckVerdict>): Record<GroupKey, Entry[]> {
  const out: Record<GroupKey, Entry[]> = { 本次新增: [], 问题: [], 建议: [], 需核对: [] }
  const byGroup = new Map<string, Entry>()
  for (const r of rows) {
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
function DiffGroup({ diff, noteFor, onPick, selectedKey }: { diff: ConfirmDiff; noteFor: (it: ConfirmDiffItem) => string; onPick: (it: ConfirmDiffItem) => void; selectedKey: string }) {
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

/** 逐条反馈（P8）：条目右侧一个小按钮，点开再选；已经反馈过的条目只显示结果标签（点标签可修改）。只读时只显示结果。 */
function FbButton({ row, readOnly, onSend }: { row: RevisionRow; readOnly: boolean; onSend: SendFeedback }) {
  const [open, setOpen] = useState(false)
  const cur = row.feedback?.value as FeedbackValue | undefined
  if (readOnly) return cur ? <span className={'tag il-fb-tag fb-' + cur} data-testid="fb-readonly" title={row.feedback?.note || undefined}>{FB_SHORT[cur]}{row.feedback?.source === 'recheck' ? '（复查确认）' : ''}</span> : null
  return (
    <span className="il-fb-wrap" data-anno-keep>
      <button className={cur ? 'tag il-fb-tag fb-' + cur : 'btn btn-ghost btn-sm il-fb-icon'} aria-expanded={open} data-testid={cur ? 'fb-result' : 'fb-open'}
        title={cur ? `处理结果：${FB_SHORT[cur]}（点击修改）` : '标记处理结果：已解决 / 未解决 / 不认同'} aria-label={cur ? `处理结果：${FB_SHORT[cur]}` : '标记处理结果'}
        onClick={e => { e.stopPropagation(); setOpen(o => !o) }}>
        {cur ? FB_SHORT[cur] : <IconCheckCircle />}
      </button>
      {open && <div className="il-fb-pop" data-testid="fb-pop"><FeedbackBox row={row} readOnly={false} onSend={async (r, v, n) => { await onSend(r, v, n); setOpen(false) }} compact /></div>}
    </span>
  )
}

function IconCheckCircle() {
  return <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden><circle cx="8" cy="8" r="6.5" fill="none" stroke="currentColor" strokeWidth="1.3" /><path d="M5 8.2l2 2 4-4.2" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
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
  const noPlace = !first.page_id
  return (
    <li className={'il-item' + (on ? ' on' : '')} data-testid="list-item" data-group={e.group} data-code={first.code} data-status={first.status}
      data-rule={first.rule_id} data-object={first.object_id} data-count={e.rows.length}>
      <div className="il-row">
        <button className="il-main" data-anno-keep onClick={() => onPick(first.code)} title={`${first.rule_id} ${first.rule_name}` + (noPlace ? '（没有可在图上标出的位置）' : '（在图上查看）')}>
          <span className="il-head">
            <b className="rev-code" data-testid="list-code">{multi ? e.group : first.code}</b>
            <VerdictTag v={first.status} />
            <span className="il-obj" data-testid="list-obj"><GuessText parts={first.item ? first.item_parts : undefined} text={first.item || first.object} /></span>
            {multi && <span className="tag tag-neutral issue-count" data-testid="list-count">{e.rows.length} 处</span>}
            {e.label && <RecheckTag v={e.label} />}
            {noPlace && !multi && <span className="tag tag-outline il-noplace" data-testid="no-place">无图上位置</span>}
          </span>
          <span className="small muted il-place" data-testid="list-place">{multi && '第一处：'}<Place r={first} /></span>
          <span className="rev-line1 il-line1" data-testid="list-line1"><GuessText parts={first.line1_parts} text={first.line1} /></span>
        </button>
        {!multi && <FbButton row={first} readOnly={readOnly} onSend={onSend} />}
      </div>
      {!multi && rules && first.status === '需核对' && <RuleNote objectId={first.object_id} notApplied={rules.notApplied} excluded={rules.excluded} onUnexclude={rules.onUnexclude} readOnly={readOnly} />}
      {multi && (
        <>
          <button className="clause-btn" aria-expanded={open} data-testid="members-toggle" data-anno-keep onClick={() => setOpen(!open)}>
            <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>{open ? '收起' : '展开'}每一处（{e.rows.length}）
          </button>
          {open && (
            <ul className="il-members" data-testid="members">
              {e.rows.map(r => (
                <li key={r.key} className={'il-member' + (r.code === selected ? ' on' : '')} data-testid="member" data-code={r.code}>
                  <div className="il-row">
                    <button className="il-mbtn" data-anno-keep onClick={() => onPick(r.code)}>
                      <b className="rev-code">{r.code}</b><span className="small"><Place r={r} /></span>
                      {!r.page_id && <span className="tag tag-outline il-noplace" data-testid="no-place">无图上位置</span>}
                    </button>
                    <FbButton row={r} readOnly={readOnly} onSend={onSend} />
                  </div>
                  {rules && r.status === '需核对' && <RuleNote objectId={r.object_id} notApplied={rules.notApplied} excluded={rules.excluded} onUnexclude={rules.onUnexclude} readOnly={readOnly} />}
                  {!readOnly && waiveFor?.(r)}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      <Basis row={first} />
      {!multi && !readOnly && waiveFor?.(first)}
    </li>
  )
}

export function IssueList({ data, labels, selected, readOnly, onPick, onSend, head, confirmDiff, diffNote, onPickDiff, diffSelected = '', rules, waiveFor }: {
  data: DrawingAnnotations; labels?: Record<string, RecheckVerdict>; selected: string; readOnly: boolean
  onPick: (code: string) => void; onSend: SendFeedback; head?: React.ReactNode
  /** 阶段 3：因你的确认而变化（result.confirm_diff）、每条的注明与点条目的处理 */
  confirmDiff?: ConfirmDiff; diffNote?: (it: ConfirmDiffItem) => string; onPickDiff?: (it: ConfirmDiffItem) => void; diffSelected?: string
  /** 阶段 4：按核对口径套用的位置等（没有口径时不传） */
  rules?: RuleListInfo
  /** V0.10：检查项"记为口径：此类不检查"操作 */
  waiveFor?: (row: RevisionRow) => ReactNode
}) {
  const groups = useMemo(() => groupRows(data.rows, labels), [data.rows, labels])
  // 需核对的条目多，默认收起；问题、建议、本次新增默认展开
  const [closed, setClosed] = useState<Record<string, boolean>>({ 需核对: true })
  const [openMembers, setOpenMembers] = useState<Record<string, boolean>>({})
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
  useEffect(() => {
    if (!selected || !box.current) return
    const t = setTimeout(() => {
      const root = box.current
      if (!root) return
      const el = root.querySelector<HTMLElement>(`[data-testid="member"][data-code="${CSS.escape(selected)}"]`) ?? root.querySelector<HTMLElement>(`[data-testid="list-item"].on`)
      if (!el) return
      // 只滚动清单所在的滚动容器（阶段 3 任务 ③：右上卡片的内容区；退回显示 / 管理后台时是清单自身），页面不跳动
      let c: HTMLElement | null = root
      while (c && !/(auto|scroll)/.test(getComputedStyle(c).overflowY)) c = c.parentElement
      if (!c) return
      const er = el.getBoundingClientRect(), cr = c.getBoundingClientRect()
      if (er.top < cr.top + 4 || er.bottom > cr.bottom - 4) c.scrollTop = c.scrollTop + er.top - cr.top - 12
    }, 30)
    return () => clearTimeout(t)
  }, [selected, closed, openMembers])

  const total = GROUPS.reduce((n, g) => n + groups[g].length, 0)
  return (
    <div className="il" ref={box} data-testid="issue-list">
      {head}
      <div className="il-summary small muted">
        <span data-testid="issues-count">{total} 条（同一原因已合并）</span>
        <span data-testid="fb-counts">已解决 {data.feedback_counts.resolved} · 未解决 {data.feedback_counts.unresolved} · {FB_SHORT.disagree} {data.feedback_counts.disagree}</span>
      </div>
      {groups['问题'].length + groups['建议'].length + groups['本次新增'].length === 0 && (
        <div className="issues-empty" data-testid="issues-empty">
          <div>未发现问题或建议的项</div>
          {groups['需核对'].length > 0 && <div className="small muted">有需核对的项，见下方"需核对"一组。</div>}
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
      {rules && rules.applied.length > 0 && <RuleGroup info={rules} />}
      {confirmDiff && confirmDiff.items.length > 0 && <DiffGroup diff={confirmDiff} noteFor={diffNote ?? (() => '')} onPick={onPickDiff ?? (() => undefined)} selectedKey={diffSelected} />}
    </div>
  )
}
