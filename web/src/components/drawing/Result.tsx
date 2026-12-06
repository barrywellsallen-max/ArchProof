import { useVisibleEffect } from './Retained'
import { WindowLoading } from '../WindowLoading'
import { selectDrawingHistory } from '../../keepAlive'
import { cachedDrawing, clearDrawingCache, loadDrawing } from './cache'
// 图纸自查结果页（阶段 3 任务 ③，画板 Ⓓ）：结果显示在整套图画布上（result/ResultCanvas.tsx，复用任务 ② 的 PlanCanvas），
// 顶栏"返回 · 文件名 · 第 N 版 · 判定版本 | 回到功能格局修改 · 下载"，工具栏"审图批注 / 功能格局 → 图名下拉 → 版本按钮 → 上传修改后的图纸 → 档位筛选与虚线建议"，
// 右上卡片"功能分区 / 问题清单 / 评论 / 查看口径"（result/ResultCard.tsx）。去掉了建筑信息卡与图纸助手对话框（方案第 1.4 节；检查条件取自项目信息）。
// 本文件保留结果页共用的小组件：检查项与合并项、按规则查看、版本按钮、修正项与复查摘要、退回显示的问题清单等。
// 只按接口字段渲染，不拼写、不改写任何结论，不自行推算结论、计数、面积。
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiError, getDrawingCanvas, getDrawingLayout, getDrawingTask, getPendingProposals, getProjectMyRules, listMyRules, recheckDrawing, rejudgeMyRules, staleOf, unexcludeCheckRule } from '../../api'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../../panelCache'
import { RefreshButton } from '../RefreshButton'
import { StaleDialog } from '../../collab'
import { StaleContext, useStale, type StaleApi } from './stale'
import type { AnnotationMember, AppliedRuleItem, ApplyProposalsResp, CanvasInfo, ConfirmDiffItem, DrawingClause, DrawingFocusTarget, DrawingItem, DrawingIssue, DrawingLayout, DrawingResult, DrawingRule, DrawingTask, InfoChange, IssueMember, Me, MyRule, PendingProposal, Quota, RecheckVerdict, RevisionRow, RuleProposal } from '../../types'
import { useLocalMode } from '../../localMode'
import { IconChevron, IconWarn } from '../Icons'
import { ObjectFigure } from './figures'
import { Quote } from '../parts'
import { displayedIssueCounts, formatClock, verdictClass } from './common'
import { FileName } from './FileName'
import { drawingHash, go, rulesHash } from '../../route'
import { detectMyRulesChange, getMyRulesRevision, subscribeMyRulesChanged } from '../../myRules'
import { FilesExpiredNote, labelOf, RecheckBox, RecheckTag, ReviseButton } from './Recheck'
import { entryCount, IssueList, type MyRuleListEntry, type MyRulesListInfo } from './IssueList'
import { PlanFactsAll } from './PlanFacts'
import { ConclusionNotes, FindingDetails, ANNO_COLOR, ANNO_STATUSES, DOWNLOADS, GuessText, isHandledValue, isRowHandled, SUGGEST_COLOR, useAnnotations, type SendFeedback } from './annoShared'
import { ViewSelect } from './canvas/ViewSelect'
import { ResultCanvas, type Layer, type ResultCanvasHandle } from './result/ResultCanvas'
import type { MyRulePopMeta } from './result/MarkLayer'
import { useComments } from './result/useComments'
import { CommentsTab } from './result/CommentsTab'
import { ResultCard, ZonesTab, type CardTab } from './result/ResultCard'
import { locate, placedPages } from './result/model'
import { EVAC_CATS } from './confirm/draft'
import { GiveRule } from './rules/GiveRule'
import { RejudgeDialog } from './rules/RejudgeDialog'
import { RuleBar, ruleKey, excludedMap, notAppliedMap, type ExcludedInfo } from './rules/ResultRules'
import { WaiveRule } from './rules/WaiveRule'

const LEVELS = ['问题', '需核对', '建议', '未发现问题'] as const
const FOLDED = ['未纳入检查', '不检查'] as const        // 不参与汇总，单独折叠显示

export function VerdictTag({ v }: { v: string }) {
  return <span className={'tag vtag ' + verdictClass(v)}>{v}</span>
}

const UserTag = () => <span className="tag tag-outline" data-testid="user-provided">依据用户提供的信息</span>
const CheckRuleTag = () => <span className="tag tag-ok" data-testid="check-rule-tag">按口径</span>

/** 依据条文：默认收起，展开看条文原文（接口给的 clause.text，原文不改写） */
function ClauseToggle({ clause }: { clause: DrawingClause | null }) {
  const [open, setOpen] = useState(false)
  if (!clause) return null
  const code = clause.standard_full_code || clause.standard_code
  return (
    <div className="clause-toggle">
      <button className="clause-btn" aria-expanded={open} data-testid="clause-toggle" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>
        依据条文：《{clause.standard_name}》{code} 第 {clause.clause_id} 条
      </button>
      {open && <Quote text={clause.text} testId="drawing-clause-text" />}
    </div>
  )
}

/** 合并项展开后的每一处：位置与发现（接口给 members[]，原样显示） */
function Members({ members }: { members: IssueMember[] }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="members">
      <button className="clause-btn" aria-expanded={open} data-testid="members-toggle" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>{open ? '收起' : '展开'}每一处（{members.length}）
      </button>
      {open && (
        <ul className="member-list" data-testid="members">
          {members.map(m => (
            <li key={m.object_id} data-testid="member" data-object={m.object_id}>
              <span className="issue-obj member-obj"><GuessText parts={m.item_parts} text={m.item} /></span>
              <span className="member-finding" data-testid="member-finding">{m.brief || m.finding}</span>
              <ConclusionNotes row={m} />
              {m.brief && <FindingDetails row={{ key: m.object_id, brief: m.brief, finding: m.finding }} />}
              <ObjectFigure figures={m.figures} error={m.figure_error} />
              {m.location?.text && <span className="member-loc" data-testid="member-loc"><span className="muted">位置</span>　{m.location.text}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function IssueRow({ it, label }: { it: DrawingIssue; label?: RecheckVerdict }) {
  const count = it.count ?? 1
  const first = count > 1 ? it.members?.[0] : undefined         // 合并项默认显示第一处的定位图，展开后每一处各自显示
  return (
    <li className="issue" data-testid="issue" data-rule={it.rule_id} data-object={it.object_id} data-status={it.status} data-count={count}>
      <div className="issue-head">
        <VerdictTag v={it.status} />
        <span className="issue-rule" data-testid="issue-rule">{it.rule_id} {it.rule_name}</span>
        <span className="issue-obj" data-testid="issue-obj"><GuessText parts={it.item_parts} text={it.item} /></span>
        {count > 1 && <span className="tag tag-neutral issue-count" data-testid="issue-count">{count} 处</span>}
        {it.user_provided && <UserTag />}
        {label && <RecheckTag v={label} />}
      </div>
      <div className="issue-finding" data-testid="issue-finding">{it.brief || it.finding}</div>
      <ConclusionNotes row={it} />
      {it.brief && <FindingDetails row={{ key: it.object_id, brief: it.brief, finding: it.finding }} />}
      {first ? (
        <>
          <ObjectFigure figures={first.figures} error={first.figure_error} />
          {first.figures && first.figures.length > 0 && <div className="fig-caption small muted" data-testid="figure-caption">第一处：<GuessText parts={first.item_parts} text={first.item} /></div>}
        </>
      ) : <ObjectFigure figures={it.figures} error={it.figure_error} />}
      {it.location?.text && <div className="issue-loc" data-testid="issue-loc"><span className="muted">位置</span>　{it.location.text}</div>}
      {it.anno && <div className="issue-explain" data-testid="issue-explain"><span className="muted">说明</span>　{it.anno.line2}</div>}
      {count > 1 && it.members && it.members.length > 0 && <Members members={it.members} />}
      <ClauseToggle clause={it.clause} />
    </li>
  )
}

function ItemRow({ it, ruleId }: { it: DrawingItem; ruleId: string }) {
  const [showFig, setShowFig] = useState(false)
  const hasFig = !!it.figures && it.figures.length > 0
  const collapsed = it.status === '需核对' && hasFig           // 需核对的项数量多：默认折叠，展开后才加载定位图
  return (
    <li className={'issue item ' + verdictClass(it.status)} data-testid="rule-item" data-rule={ruleId} data-object={it.object_id} data-status={it.status}>
      <div className="issue-head">
        <VerdictTag v={it.status} />
        <span className="issue-obj">{it.item}</span>
        {it.check_rule_id && <CheckRuleTag />}
        {it.user_provided && <UserTag />}
      </div>
      <div className="issue-finding">{it.finding}</div>
      {collapsed ? (
        <>
          <button className="clause-btn" aria-expanded={showFig} data-testid="figure-toggle" onClick={() => setShowFig(o => !o)}>
            <span className={'chev' + (showFig ? ' open' : '')}><IconChevron size={14} /></span>{showFig ? '收起定位图' : '查看定位图'}
          </button>
          {showFig && <ObjectFigure figures={it.figures} error={it.figure_error} />}
        </>
      ) : <ObjectFigure figures={it.figures} error={it.figure_error} />}
      {it.location?.text && <div className="issue-loc"><span className="muted">位置</span>　{it.location.text}</div>}
      <ClauseToggle clause={it.clause} />
    </li>
  )
}

/** 一批检查项：先显示一部分，其余"显示更多"（门宽等规则可能有几百项） */
function ItemList({ items, ruleId, testId, step = 40 }: { items: DrawingItem[]; ruleId: string; testId?: string; step?: number }) {
  const [n, setN] = useState(step)
  return (
    <>
      <ul className="issue-list" data-testid={testId}>{items.slice(0, n).map((it, i) => <ItemRow key={it.object_id + i} it={it} ruleId={ruleId} />)}</ul>
      {items.length > n && <button className="btn btn-secondary more-btn" data-testid="more-items" onClick={() => setN(x => x + step)}>显示更多（还有 {items.length - n} 项）</button>}
    </>
  )
}

function FoldedItems({ status, items, ruleId }: { status: string; items: DrawingItem[]; ruleId: string }) {
  const [open, setOpen] = useState(false)
  if (!items.length) return null
  return (
    <div className="folded" data-testid={`folded-${status}`}>
      <button className="clause-btn" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>{status}（{items.length}）· 不计入结论与汇总
      </button>
      {open && <ItemList items={items} ruleId={ruleId} step={20} />}
    </div>
  )
}

function RuleSection({ rule, widthNote }: { rule: DrawingRule; widthNote?: string }) {
  const [open, setOpen] = useState(false)
  const main = rule.items.filter(i => !(FOLDED as readonly string[]).includes(i.status))
  const folded = (s: string) => rule.items.filter(i => i.status === s)
  return (
    <section className="rule-sec" data-testid="rule-section" data-rule={rule.id} data-status={rule.status}>
      <button className="rule-head" aria-expanded={open} data-testid="rule-toggle" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={16} /></span>
        <span className="id">{rule.id}</span>
        <span className="rule-name">{rule.name}</span>
        <VerdictTag v={rule.status} />
        <span className="rule-counts" data-testid="rule-counts">
          {LEVELS.filter(l => (rule.counts?.[l] ?? 0) > 0).map(l => <span key={l} className={'cnt ' + verdictClass(l)}>{l} {rule.counts[l]}</span>)}
        </span>
      </button>
      {widthNote && <div className="rule-note" data-testid="width-note">{widthNote}</div>}
      {open && (
        <div className="rule-body" data-testid="rule-body">
          {rule.notes.length > 0 && (
            <ul className="rule-notes" data-testid="rule-notes">{rule.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
          )}
          <ItemList items={main} ruleId={rule.id} />
          {FOLDED.map(s => <FoldedItems key={s} status={s} items={folded(s)} ruleId={rule.id} />)}
        </div>
      )}
    </section>
  )
}


/** 页面最底部一行灰色小字（P5）：处理耗时、保留期与开发期提示 */
function TaskMeta({ task }: { task: DrawingTask }) {
  const { local } = useLocalMode()
  const parts: ReactNode[] = []
  if (task.seconds != null) parts.push(<span key="s" data-testid="meta-seconds">处理耗时 {task.seconds.toFixed(1)} 秒</span>)
  if (!local) {
    if (task.expires_at && !task.files_expired) parts.push(<span key="e" data-testid="expires">图纸保留至 {formatClock(task.expires_at)}</span>)
    if (task.results_expire_at) parts.push(<span key="r" data-testid="results-expire">结果保留至 {formatClock(task.results_expire_at)}</span>)
    if (task.auto_delete && !task.auto_delete.files) parts.push(<span key="n" data-testid="no-auto-delete">开发测试版本：图纸暂不自动删除</span>)
  }
  if (!parts.length) return null
  return <div className="result-meta dr-foot small muted" data-testid="result-meta">{parts}</div>
}

function WholeBox({ result }: { result: DrawingResult }) {
  const w = result.whole
  if (!w || w.status === '正常') return null
  return (
    <div className="whole-box" role="alert" data-testid="whole-issues" data-status={w.status}>
      <div className="whole-title"><IconWarn size={20} /><h3>整图问题：{w.status}</h3></div>
      {w.issues.map((i, k) => (
        <div className="whole-issue" key={k} data-testid="whole-issue">
          <div className="whole-msg" data-testid="whole-message">{i.message}</div>
          {i.reasons?.length > 0 && <ul className="whole-reasons">{i.reasons.map((r, j) => <li key={j}>{r}</li>)}</ul>}
          {i.affected_rules && i.affected_rules.length > 0 && <div className="small muted" data-testid="whole-affected">影响的规则：{i.affected_rules.join('、')}</div>}
        </div>
      ))}
    </div>
  )
}


/** 顶部问题数（按检查项计）：先看到有多少处问题；合并后条数写在旁边，问题清单按合并后显示。没有 issue_counts 时（旧结果）不显示。 */
export function IssueCountsBar({ result }: { result: DrawingResult }) {
  const displayed = displayedIssueCounts(result)
  if (!displayed) return null
  const c = result.issue_counts ?? displayed
  const m = result.issue_counts_merged
  const LV = ['问题', '建议', '需核对'] as const
  return (
    <div className="issue-counts" data-testid="issue-counts">
      <div className="ic-headline" data-testid="issue-headline">
        {LV.map(l => (
          <span key={l} className={'ic-part ' + verdictClass(l) + (c[l] > 0 ? ' nz' : '')} data-testid={`issue-count-${l}`}>
            <span title={l === '需核对' ? `按检查项计：${LV.map(k => `${c[k]} 处${k}`).join('、')}${m ? `；同一原因的合并后为 ${LV.map(k => `${m[k]} 条${k}`).join('、')}，问题清单按合并后显示` : ''}` : undefined}>{l} <b className="num">{displayed[l]}</b></span>
          </span>
        ))}
      </div>
    </div>
  )
}

export function SummaryStrip({ result }: { result: DrawingResult }) {
  return (
    <div className="summary secondary" data-testid="summary">
      <div className="summary-top">
        <span className="muted">按规则计</span>
        <span className="muted">全图最严重档</span><VerdictTag v={result.overall} />
        <span className="small muted">四档汇总按规则计，共 {result.rules.length} 条规则</span>
      </div>
      <div className="summary-cells">
        {LEVELS.map(l => (
          <div key={l} className={'summary-cell ' + verdictClass(l) + (result.summary[l] > 0 ? ' nz' : '')} data-testid={`summary-${l}`}>
            <span className="n num">{result.summary[l]}</span><span className="l">{l}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

/** 折叠区（前端打磨 11/08）：标题行显示一句摘要，默认收起。extra 是标题行右侧的按钮（不随折叠隐藏）。 */
export function Fold({ title, summary, testId, open, onToggle, extra, children }: {
  title: ReactNode; summary?: ReactNode; testId: string; open: boolean; onToggle: (open: boolean) => void; extra?: ReactNode; children: ReactNode
}) {
  return (
    <section className={'fold' + (open ? ' open' : '')} data-testid={testId}>
      <div className="fold-head">
        <button className="fold-btn" aria-expanded={open} data-testid={`${testId}-toggle`} onClick={() => onToggle(!open)}>
          <span className={'chev' + (open ? ' open' : '')}><IconChevron size={14} /></span>
          <h3>{title}</h3>
          {summary != null && summary !== '' && <span className="fold-sum small muted" data-testid={`${testId}-summary`}>{summary}</span>}
        </button>
        {extra}
      </div>
      {open && <div className="fold-body">{children}</div>}
    </section>
  )
}

function Corrections({ result }: { result: DrawingResult }) {
  const [open, setOpen] = useState(false)
  if (!result.corrections?.length) return null
  return (
    <Fold testId="corrections" title="本版本的修正项" open={open} onToggle={setOpen}
      summary={`${result.corrections.length} 项：${result.corrections[0].text}${result.corrections.length > 1 ? '……' : ''}`}>
      <div className="small muted">修正只改变用于判定的输入信息</div>
      <ul className="corr-list">
        {result.corrections.map((c, i) => (
          <li key={i} data-testid="correction">{c.text}</li>
        ))}
      </ul>
    </Fold>
  )
}

/** 复查摘要（V0.5）：有复查时默认展开 */
function RecheckFold({ task, onPick }: { task: DrawingTask; onPick?: (taskId: string) => void }) {
  const rc = task.result?.recheck
  const [open, setOpen] = useState(true)
  if (!rc) return null
  return (
    <Fold testId="recheck-fold" title="复查摘要" open={open} onToggle={setOpen}
      summary={rc.available && !rc.offset ? `与第 ${rc.prev?.revision ?? '上'} 版对比` : rc.offset ? '整体偏移' : '不能逐条对比'}>
      <RecheckBox task={task} onPick={onPick} />
    </Fold>
  )
}

/** 判定版本的标签：原始识别 / 依据你的确认（第 n 次）/ 按评论处理（第 n 次）/ 第 n 次修正 */
export function versionLabel(v: { version: number; kind: string }) {
  // 阶段 5：共享项目里后端把"依据你的确认（第 n 次）"改写成"依据 X 的确认（第 n 次）"，照后端 kind 原样显示
  return v.kind === '原始识别' || v.version === 0
    ? '原始识别'
    : v.kind.startsWith('依据') || v.kind.startsWith('核对口径') || v.kind.startsWith('按评论处理') || v.kind.startsWith('撤销按评论处理')
      ? v.kind
      : `第 ${v.version} 次修正`
}

const REV_HINT = '每一版是一次上传的图纸，新版与上一版逐条对比'
const VER_HINT = '在这一版图纸上修正识别信息后重新检查，不改变图纸'

/** 版本按钮（前端打磨第二轮 P3，原两级版本条合并为一行）："第 1 版 / 第 2 版……"= 设计师上传修改后的图纸（改后复查）；
 *  当前这一版有修正时按钮带"▾"，点开下拉列出"原始识别 / 第 1 次修正……"（在这一版图纸上修正输入信息后重新检查），没有修正时不显示下拉箭头；
 *  当前选中的修正版本只在下拉菜单中标明。说明文字改为悬停提示。只有最新一版显示"上传修改后的图纸"（与接口 409 not_latest 一致）。 */
export function VersionBar({ task, onPickRevision, onPickVersion, busy, readOnly, onUnauthorized }: {
  task: DrawingTask; onPickRevision: (taskId: string) => void; onPickVersion: (v: number) => void; busy: boolean; readOnly: boolean; onUnauthorized?: () => void
}) {
  const rev = task.revision ?? 1
  const rs = task.revisions?.length ? task.revisions : [{ task_id: task.task_id, revision: rev, status: task.status, recheck: null }]
  const vs = task.versions?.length ? task.versions : [{ version: 0, kind: '原始识别' }]
  const latest = !task.latest_revision_task_id || task.latest_revision_task_id === task.task_id
  const cur = task.version ?? 0
  const verLabel = versionLabel
  const [menu, setMenu] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  useVisibleEffect(() => {
    if (!menu) return
    const down = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setMenu(false) }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenu(false) }
    document.addEventListener('pointerdown', down)
    document.addEventListener('keydown', key)
    return () => { document.removeEventListener('pointerdown', down); document.removeEventListener('keydown', key) }
  }, [menu])
  const multi = vs.length > 1
  return (
    <div className="ver-bar" data-testid="version-bar" data-version={cur} ref={box}>
      <div className="seg-tabs" role="tablist" aria-label="图纸版本" data-testid="revision-switch">
        {rs.map(r => {
          const on = r.task_id === task.task_id
          const st = r.status
          const drop = on && multi
          const tip = [r.recheck?.summary_text, REV_HINT, drop ? `点开选择这一版上的修正（${VER_HINT}）` : ''].filter(Boolean).join('\n')
          return (
            <span className="ver-item" key={r.task_id}>
              <button className={'seg-tab' + (on ? ' on' : '')} role="tab" aria-selected={on} data-testid={`revision-${r.revision}`} title={tip}
                aria-haspopup={drop ? 'menu' : undefined} aria-expanded={drop ? menu : undefined}
                // 切回校验可能尚未返回：即使缓存里只有原始识别，也保留打开意图，避免新版到达后丢失这次点击。
                onClick={() => (on ? setMenu(m => multi ? !m : true) : onPickRevision(r.task_id))}>
                第 {r.revision} 版{st === 'queued' || st === 'running' ? '（处理中）' : st === 'expired' ? '（已过期）' : ''}
                {drop && <span className="ver-caret" aria-hidden data-testid="version-caret">▾</span>}
              </button>
              {drop && menu && (
                <div className="ver-menu" role="menu" aria-label="修正版本" data-testid="version-switch">
                  {vs.map(v => {
                    const sel = v.version === cur
                    return (
                      <button key={v.version} role="menuitemradio" aria-checked={sel} className={'ver-opt' + (sel ? ' on' : '')} disabled={busy} data-testid={`version-${v.version}`}
                        title={VER_HINT} onClick={() => { setMenu(false); if (!sel) onPickVersion(v.version) }}>{verLabel(v)}</button>
                    )
                  })}
                </div>
              )}
            </span>
          )
        })}
      </div>
      {!readOnly && task.can_revise && <ReviseButton taskId={task.task_id} onUnauthorized={onUnauthorized} premise={task.premise} reviseQuota={task.revise_quota !== false} />}
      {!readOnly && !latest && <span className="small muted" data-testid="revise-not-latest">只有最新一版可以上传修改后的图纸</span>}
    </div>
  )
}

/** 图纸文件不可用（已删除）或批注读取失败时的问题清单：按接口 issues[] 显示（与改版前的问题清单一致） */
function FallbackIssues({ r, labelFor }: { r: DrawingResult; labelFor: (it: DrawingIssue) => RecheckVerdict | undefined }) {
  const fresh = r.issues.filter(it => labelFor(it) === '本次新增')
  const rest = r.issues.filter(it => labelFor(it) !== '本次新增')
  const myItems = (r.my_rules?.rules ?? []).flatMap(mr => mr.items.filter(it => it.status !== '未发现问题').map(it => ({ mr, it })))
  return (
    <div className="il" data-testid="issue-list" data-fallback="1">
      {r.my_rules && (
        <div className="mr-counts-line small muted" data-testid="my-rules-counts">
          我的规则：问题 {r.my_rules.counts.问题}{r.my_rules.counts.建议 > 0 ? ` · 建议 ${r.my_rules.counts.建议}` : ''} · 需核对 {r.my_rules.counts.需核对}
        </div>
      )}
      {fresh.length > 0 && (
        <section className="issues" data-testid="issues-new">
          <div className="section-head"><h3>本次新增</h3><span className="small muted" data-testid="issues-new-count">{fresh.length} 条 · 上一版没有、这次出现的问题与建议</span></div>
          <ul className="issue-list">{fresh.map((it, i) => <IssueRow key={it.object_id + i} it={it} label="本次新增" />)}</ul>
        </section>
      )}
      <section className="issues" data-testid="issues">
        <div className="section-head"><h3>问题清单</h3><span className="small muted" data-testid="issues-count">{rest.length} 条 · 问题、建议，同一原因已合并</span></div>
        {r.issues.length === 0 || (rest.length === 0 && fresh.length > 0) ? (
          <div className="issues-empty" data-testid="issues-empty"><div>{fresh.length ? '除本次新增的以外，没有问题或建议的项' : '未发现问题或建议的项'}</div></div>
        ) : <ul className="issue-list">{rest.map((it, i) => <IssueRow key={it.object_id + i} it={it} label={labelFor(it)} />)}</ul>}
      </section>
      {myItems.length > 0 && (
        <section className="issues" data-testid="list-group-my-rules">
          <div className="section-head"><h3>我的规则</h3><span className="small muted">{myItems.length} 条</span></div>
          <ul className="issue-list">
            {myItems.map(({ mr, it }, idx) => (
              <li key={it.object_id + idx} className="issue" data-testid="my-rule-list-item">
                <div className="issue-head">
                  <VerdictTag v={it.status} />
                  <b className="rev-code">{it.code ?? `M-${String(idx + 1).padStart(2, '0')}`}</b>
                  <span className="tag mr-tag-mine">我的规则</span>
                  {mr.status === '待验收' && <span className="tag mr-tag-pending-dash">待验收</span>}
                  <span className="tag mr-tag-src">{mr.source_label}</span>
                </div>
                <div className="issue-finding">{it.status === '需核对' ? it.finding : it.brief || it.finding}</div>
                <button type="button" className="btn btn-ghost small mr-result-link" onClick={() => go(rulesHash(mr.rule_id))}>
                  规则：{mr.name} ›
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  )
}


/* ======================= 结果页（画板 Ⓓ） ======================= */
const NOTE_RE = /（(依据[^（）]*)）/g

/** "依据你确认的功能分区"等注明：取自这一项检查结论里的注明文字（规则代码写在 finding 末尾），不改写；已经写在第一行 / 第二行里的不重复 */
function userNote(res: DrawingResult, rule: string, objectId: string, skipIn: string[] = []): string {
  const blocks = [...res.rules, ...(res.consistency?.sections ?? [])]
  const it = blocks.find(x => x.id === rule)?.items.find(i => i.object_id === objectId)
  if (!it) return ''
  const notes = [...new Set([...it.finding.matchAll(NOTE_RE)].map(m => m[1]))]
  return notes.filter(n => !skipIn.some(t => t.includes(n))).join('；')
}

const UNIT: Record<string, string> = { building_height_m: ' m', storeys: ' 层' }
const showVal = (c: InfoChange, v: InfoChange['used']) => (v == null ? '未识别' : `${v}${UNIT[c.field] ?? ''}`)

/** 项目信息变更提示（任务 ①：task.info_changed）：一行说明与"按新信息重新检查"（重新检查的 building 修正项，不计额度） */
function InfoChangedBar({ task, onRechecked, onUnauthorized }: { task: DrawingTask; onRechecked?: (t: DrawingTask) => void; onUnauthorized?: () => void }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const stale = useStale()
  const ch = task.info_changed ?? []
  const fields = ch.filter(c => c.field === 'building_height_m' || c.field === 'storeys')
  if (!ch.length) return null
  const full = task.recheck_count >= task.recheck_limit
  const why = task.files_expired ? '图纸文件已被删除，不能重新检查' : full ? `已达到重新检查上限（${task.recheck_limit} 次）` : ''
  const run = async () => {
    setBusy(true); setErr('')
    try {
      const building: Record<string, unknown> = {}
      for (const c of fields) building[c.field] = typeof c.now === 'string' ? Number(c.now) : c.now
      onRechecked?.(await recheckDrawing(task.task_id, stale.base != null ? { building, base_version: stale.base } : { building }))
    } catch (e) {
      if (stale.report(e)) return
      if (e instanceof ApiError && e.status === 401) onUnauthorized?.()
      else setErr(e instanceof ApiError ? e.message : '网络异常，没有重新检查，请重试。')
    } finally { setBusy(false) }
  }
  return (
    <div className="rs-note rs-info-changed" role="status" data-testid="info-changed">
      <span data-testid="info-changed-text">项目信息已改为 {ch.map(c => `${c.label} ${showVal(c, c.now)}`).join('、')}（本次检查按 {ch.map(c => showVal(c, c.used)).join('、')}）</span>
      {task.info_used?.building_height_source === '项目信息' && <span className="wt-src" data-testid="info-used-src" title="本次检查用的建筑高度取自上传时的项目信息">项目信息</span>}
      {onRechecked && fields.length > 0 && <button type="button" className="btn btn-secondary rs-small-btn" data-testid="info-recheck" disabled={busy || !!why} title={why || '按新的项目信息重新判定，不改变图纸，不计入每日额度'} onClick={() => void run()}>{busy ? '重新检查中……' : '按新信息重新检查'}</button>}
      {err && <span className="small a-error" role="alert" data-testid="info-recheck-error">{err}</span>}
    </div>
  )
}

/** 下载 ▾：批注 DXF、批注 PDF、修订清单 Excel / PDF（管理后台没有下载地址时不显示） */
function DownloadMenu({ downloads }: { downloads: Record<string, string> }) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  useVisibleEffect(() => {
    if (!open) return
    const down = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('pointerdown', down)
    document.addEventListener('keydown', key)
    return () => { document.removeEventListener('pointerdown', down); document.removeEventListener('keydown', key) }
  }, [open])
  const items = DOWNLOADS.filter(([key]) => downloads[key])
  if (!items.length) return null
  return (
    <div className="rs-dl" ref={box} data-testid="anno-downloads">
      <button type="button" className="btn btn-secondary" aria-haspopup="menu" aria-expanded={open} data-testid="download-menu" onClick={() => setOpen(o => !o)}>下载 ▾</button>
      {open && (
        <div className="ver-menu rs-dl-menu" role="menu" aria-label="下载">
          {items.map(([key, t]) => <a key={key} role="menuitem" className="ver-opt" href={downloads[key]} download data-testid={`dl-${key}`}
            title={key === 'annotations.dxf' ? '批注 DXF 坐标与原图一致，以基点 0,0 插入原图即可叠加' : undefined} onClick={() => setOpen(false)}>{t}</a>)}
        </div>
      )}
    </div>
  )
}

const NO_ME: Me = { uid: '', username: null, daily_limit: null, used_today: 0, remaining: null, reset_at: null }
const noop = () => undefined
const CARD_OPEN_KEY = 'jz.drawing.card'
type Load<T> = { s: 'loading' } | { s: 'ok'; v: T } | { s: 'err'; msg: string }

export function DrawingResultView({ task, windowName, onPickVersion, switching, onRechecked, onUnauthorized, readOnly = false, onPickRevision, back, onEditLayout, comments, onRefresh, drawingProjectId, focusTarget, onClearFocus }: {
  task: DrawingTask; windowName?: string; onPickVersion: (v: number) => void; switching: boolean
  onRechecked?: (t: DrawingTask) => void; onUnauthorized?: () => void
  /** 管理后台的只读结果页：没有返回、上传、反馈按钮、"回到功能格局修改"与"按新信息重新检查"，可看整套图画布、功能格局层与功能分区 */
  readOnly?: boolean
  /** V0.5：切换图纸版本（第 N 版是另一个任务）；默认跳到该任务的结果页 */
  onPickRevision?: (taskId: string) => void
  /** 顶栏的返回：项目里的窗口"‹ 返回项目"，否则"‹ 返回首页" */
  back?: { label: string; onBack: () => void }
  /** "回到功能格局修改"：进入确认页（提交后回到结果页显示新版本） */
  onEditLayout?: () => void
  /** 阶段 3 任务 ④：图上评论标注 / 画笔标注（用户页传入；管理后台只读不传）。onRefresh：Agent 在评论里重新检查后，结果切到新版本 */
  comments?: { me: Me; sessionId?: string | null; onQuota: (q: Quota) => void; onSessionsChanged: () => void; onRefresh: () => void; shared?: boolean; projectOwner?: boolean }
  /** 阶段 4：撤销核对口径等没有返回新版本的操作之后，重读这份图纸的最新版本 */
  onRefresh?: () => void | Promise<void>
  /** 阶段 7：图纸窗口所在项目 id（用于比对项目勾选的我的规则是否变化） */
  drawingProjectId?: string | null
  /** 阶段 7：从"我的规则"试跑命中跳回图纸定位 */
  focusTarget?: DrawingFocusTarget | null
  onClearFocus?: () => void
}) {
  const r = task.result!
  const { local } = useLocalMode()
  // 阶段 5：冲突检查（重新检查、给出核对口径、只改这一处带 base_version = 页面上的 latest_version）；409 stale_version → 冲突对话框，刷新后重读最新一版
  const [stale, setStale] = useState<{ by: string; message: string } | null>(null)
  const [staleBusy, setStaleBusy] = useState(false)
  const staleApi = useMemo<StaleApi>(() => ({ base: task.latest_version, report: e => { const st = staleOf(e); if (st) setStale(st); return !!st } }), [task.latest_version])
  const refreshStale = async () => {
    setStaleBusy(true)
    try { await onRefresh?.() } finally { setStaleBusy(false); setStale(null) }
  }
  const pickRevision = onPickRevision ?? ((id: string) => { selectDrawingHistory(id, id !== task.latest_revision_task_id); go(drawingHash(id)) })
  const rc = r.recheck
  const labels = rc?.available ? rc.labels : undefined
  const labelFor = (it: DrawingIssue) => labelOf(rc, it.rule_id, [it.object_id, ...(it.members ?? []).map(m => m.object_id)])
  const expired = !!task.files_expired
  const [annoReloadKey, setAnnoReloadKey] = useState(0)
  const anno = useAnnotations({ taskId: task.task_id, version: task.version, admin: readOnly, enabled: !expired, explainStatus: r.explain?.status, context: comments?.shared, reloadKey: annoReloadKey, onUnauthorized })

  // 整套图画布与功能格局（用户页与管理后台只读共用）：画布每份图纸读一次，功能格局随判定版本重读
  const [canvasLoad, setCanvasLoad] = useState<Load<CanvasInfo>>({ s: 'loading' })
  const [layoutLoad, setLayoutLoad] = useState<Load<DrawingLayout>>({ s: 'loading' })
  const useApi = !expired
  useEffect(() => {
    if (!useApi) return
    let alive = true
    const cached = cachedDrawing<CanvasInfo>(task.task_id, `${readOnly}:canvas`)
    if (cached) setCanvasLoad(prev => (prev.s === 'ok' && prev.v === cached ? prev : { s: 'ok', v: cached }))
    // 写操作失效后重读底图时保留已挂载画布，避免关闭当前评论串或重置视口。
    loadDrawing(task.task_id, `${readOnly}:canvas`, () => getDrawingCanvas(task.task_id, readOnly)).then(v => {
      if (alive) setCanvasLoad(prev => (prev.s === 'ok' && prev.v === v ? prev : { s: 'ok', v }))
    }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setCanvasLoad({ s: 'err', msg: e instanceof ApiError ? e.message : '网络异常，没有读取到整套图画布，请重试。' })
    })
    return () => { alive = false }
  }, [useApi, task.task_id, readOnly, onUnauthorized])
  useVisibleEffect(() => {
    if (!useApi) return
    let alive = true
    const cached = cachedDrawing<DrawingLayout>(task.task_id, `${readOnly}:layout:${!!comments?.shared}:${task.version}`)
    if (cached) setLayoutLoad(prev => (prev.s === 'ok' && prev.v === cached ? prev : { s: 'ok', v: cached }))
    loadDrawing(task.task_id, `${readOnly}:layout:${!!comments?.shared}:${task.version}`, () => getDrawingLayout(task.task_id, task.version, readOnly), !!comments?.shared).then(v => {
      if (alive) setLayoutLoad(prev => (prev.s === 'ok' && prev.v === v ? prev : { s: 'ok', v }))
    }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setLayoutLoad({ s: 'err', msg: e instanceof ApiError ? e.message : '没有读取到功能格局' })
    })
    return () => { alive = false }
  }, [useApi, task.task_id, task.version, task.result?.check_rules?.applied_count, task.result?.check_rules?.excluded_count, readOnly, onUnauthorized, comments?.shared])

  const pages = useMemo(() => placedPages(anno.data), [anno.data])
  const canvas = canvasLoad.s === 'ok' ? canvasLoad.v : null
  const layout = layoutLoad.s === 'ok' ? layoutLoad.v : null
  const zones = layout?.zones ?? []
  const showZones = !expired && zones.length > 0
  const ready = expired ? true : canvasLoad.s !== 'loading' && layoutLoad.s !== 'loading'

  const [tab, setTab] = useState<CardTab>(expired ? 'issues' : 'zones')
  const [layer, setLayer] = useState<Layer>(expired ? 'anno' : 'plan')
  const [touched, setTouched] = useState(false)       // 用户自己切过标签后，不再按"有没有功能分区"自动换
  useEffect(() => {
    if (ready && !touched && !showZones && tab === 'zones') { setTab('issues'); setLayer('anno') }
  }, [ready, touched, showZones, tab])
  const [cardOpen, setCardOpenState] = useState(() => { try { return localStorage.getItem(CARD_OPEN_KEY) !== '0' } catch { return true } })
  const setCardOpen = useCallback((v: boolean) => { setCardOpenState(v); try { localStorage.setItem(CARD_OPEN_KEY, v ? '1' : '0') } catch { /* 忽略 */ } }, [])
  const [selected, setSelected] = useState('')
  const [tempLocate, setTempLocate] = useState(false)
  const [diffSel, setDiffSel] = useState('')
  const [deletedSel, setDeletedSel] = useState('')
  const [shown, setShown] = useState<Record<string, boolean>>({ 问题: true, 建议: true, 需核对: true })      // 档位筛选默认全部勾选
  const [showSuggest, setShowSuggest] = useState(true)
  const [hiCat, setHiCat] = useState<{ viewId: string; category: string } | null>(null)
  const cv = useRef<ResultCanvasHandle>(null)
  const [ruleSel, setRuleSel] = useState('')              // 阶段 4：选中的"按口径"位置（口径编号|房间编号）
  const [giveRoom, setGiveRoom] = useState<{ objectId: string; category: string } | null>(null)
  const [pendingProposals, setPendingProposals] = useState<PendingProposal[]>(() => (
    !readOnly && !expired && task.status === 'done'
      ? getPanelCache<PendingProposal[]>(panelKeys.pendingProposals(task.task_id)) ?? []
      : []
  ))
  const [rulesRefreshing, setRulesRefreshing] = useState(false)
  const [rulesRefreshErr, setRulesRefreshErr] = useState('')
  const [rejudgeOpen, setRejudgeOpen] = useState(false)
  const [rejudgeNote, setRejudgeNote] = useState('')
  const [commentReloadKey, setCommentReloadKey] = useState(0)
  const [handledToast, setHandledToast] = useState('')
  const [revealHandledKey, setRevealHandledKey] = useState(0)
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])
  const toastTimer = useRef<number | null>(null)
  const showHandledToast = useCallback((msg: string) => {
    if (toastTimer.current != null) window.clearTimeout(toastTimer.current)
    setHandledToast(msg)
    if (msg) toastTimer.current = window.setTimeout(() => { setHandledToast(''); toastTimer.current = null }, 3500)
  }, [])
  useEffect(() => () => { if (toastTimer.current != null) window.clearTimeout(toastTimer.current) }, [])
  useEffect(() => { setSelected(''); setTempLocate(false); setDiffSel(''); setDeletedSel(''); setHiCat(null); setRuleSel(''); setGiveRoom(null) }, [task.task_id, task.version])
  useEffect(() => { setRejudgeOpen(false); setRejudgeNote(''); setRulesRefreshErr(''); showHandledToast('') }, [task.task_id, showHandledToast])

  const loadPending = useCallback(async () => {
    if (readOnly || expired || task.status !== 'done') { setPendingProposals([]); return }
    const pk = panelKeys.pendingProposals(task.task_id)
    const cached = getPanelCache<PendingProposal[]>(pk)
    if (cached) setPendingProposals(prev => (JSON.stringify(prev) === JSON.stringify(cached) ? prev : cached))
    const tok = getPanelToken(pk)
    try {
      const d = await getPendingProposals(task.task_id)
      if (!aliveRef.current) return
      const ch = putPanelCache(pk, d.proposals, tok)
      if (ch === null) return
      if (ch || !cached) setPendingProposals(d.proposals)
    } catch (e) {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) onUnauthorized?.()
    }
  }, [readOnly, expired, task.task_id, task.status, onUnauthorized])

  const refreshRulesTab = useCallback(async () => {
    if (rulesRefreshing) return
    setRulesRefreshing(true); setRulesRefreshErr('')
    try {
      const pk = panelKeys.pendingProposals(task.task_id)
      const pendingPromise = !readOnly && !expired && task.status === 'done'
        ? getPendingProposals(task.task_id)
        : Promise.resolve(null)
      const taskPromise = onRechecked
        ? getDrawingTask(task.task_id)
        : Promise.resolve(onRefresh?.()).then(() => null)
      const [pResp, freshTask] = await Promise.all([pendingPromise, taskPromise])
      if (!aliveRef.current) return
      if (pResp) {
        setPanelCache(pk, pResp.proposals)
        setPendingProposals(pResp.proposals)
      }
      if (freshTask) onRechecked?.(freshTask)
    } catch (e) {
      if (!aliveRef.current) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setRulesRefreshErr(e instanceof Error ? e.message : '刷新口径失败，请重试')
    } finally {
      if (aliveRef.current) setRulesRefreshing(false)
    }
  }, [expired, onRechecked, onRefresh, onUnauthorized, readOnly, rulesRefreshing, task.status, task.task_id])

  useEffect(() => {
    void loadPending()
  }, [loadPending, task.version, task.latest_version, task.result?.check_rules?.applied_count])

  const sendFeedbackCore = useCallback(async (source: 'list' | 'canvas', row: RevisionRow, v: import('../../types').FeedbackValue, note: string) => {
    const wasHandled = isRowHandled(row)
    const got = await anno.send(row, v, note)
    if (note.trim() || row.feedback?.proposal) void loadPending()
    const nowHandled = isHandledValue(got.value)
    if (!wasHandled && nowHandled) {
      showHandledToast('已处理，图上不再圈出（可在「已处理」里撤销）')
      if (source === 'list') setSelected(cur => (cur === row.code ? '' : cur))
    } else if (wasHandled && !nowHandled) {
      showHandledToast('')
      setTempLocate(false)
    }
  }, [anno, loadPending, showHandledToast])
  const sendFeedbackList = useCallback<SendFeedback>((row, v, note) => sendFeedbackCore('list', row, v, note), [sendFeedbackCore])
  const sendFeedbackCanvas = useCallback<SendFeedback>((row, v, note) => sendFeedbackCore('canvas', row, v, note), [sendFeedbackCore])

  const commentsOn = !readOnly && !!comments && !expired && !!canvas
  const commentState = useComments({ taskId: task.task_id, sessionId: comments?.sessionId, enabled: commentsOn, me: comments?.me ?? NO_ME,
    onQuota: comments?.onQuota ?? noop, onUnauthorized: onUnauthorized ?? noop, onSessionsChanged: comments?.onSessionsChanged ?? noop,
    onRechecked: comments?.onRefresh ?? noop, shared: comments?.shared, projectOwner: comments?.projectOwner,
    reloadKey: commentReloadKey, onProposalDone: () => void loadPending(), onDeleted: () => void loadPending() })
  const [commentsHidden, setCommentsHiddenState] = useState(() => { try { return localStorage.getItem('jz-comments-hidden') === '1' } catch { return false } })
  const setCommentsHidden = useCallback((v: boolean) => { setCommentsHiddenState(v); try { localStorage.setItem('jz-comments-hidden', v ? '1' : '0') } catch { /* 本地存储不可用 */ } }, [])
  const showComments = useCallback(() => setCommentsHidden(false), [setCommentsHidden])
  const rows = anno.data?.rows
  const rowByCode = useMemo(() => new Map((rows ?? []).map(x => [x.code, x])), [rows])
  const noteOf = useCallback((row: RevisionRow | undefined) => (row ? userNote(r, row.rule_id, row.object_id, [row.line1, row.line2]) : ''), [r])
  const tierCount = (t: string) => new Set((rows ?? []).filter(x => !x.rule_id.startsWith('my-') && x.status === t && !isRowHandled(x)).map(x => x.group)).size

  const chooseTab = (t: CardTab) => { setTouched(true); setTab(t); if (t === 'zones' || t === 'issues') setLayer(t === 'zones' ? 'plan' : 'anno') }
  const chooseLayer = (l: Layer) => { setTouched(true); setLayer(l); if (l === 'anno') setHiCat(null) }
  /** 图上点批注：卡片切到问题清单（清单展开所在分组、滚动并高亮） */
  const selectFromCanvas = useCallback((code: string) => { setTempLocate(false); setSelected(code); setDiffSel(''); setDeletedSel(''); if (code) { setTab('issues'); setRuleSel(''); setGiveRoom(null) } }, [])
  /** 点清单条目：切到审图批注、显示该档位、画布移到该处并弹出浮窗 */
  const pickFromList = useCallback((code: string) => {
    setLayer('anno'); setHiCat(null); setDiffSel(''); setDeletedSel(''); setRuleSel(''); setGiveRoom(null)
    const row = rowByCode.get(code)
    if (row) setShown(s => (s[row.status] === false ? { ...s, [row.status]: true } : s))
    setTempLocate(isRowHandled(row))
    setSelected(code)
    requestAnimationFrame(() => cv.current?.focusCode(code))
  }, [rowByCode])
  const pickDiff = useCallback((it: ConfirmDiffItem) => {
    setGiveRoom(null); setDeletedSel('')
    const row = (rows ?? []).find(x => x.key === it.key)
    if (row?.page_id) { pickFromList(row.code); setDiffSel(it.key); return }
    setDiffSel(it.key)
    const oid = it.key.slice(it.rule.length + 1, it.key.lastIndexOf('|'))
    const loc = [...r.rules, ...(r.consistency?.sections ?? [])].find(x => x.id === it.rule)?.items.find(i => i.object_id === oid)?.location
    if (loc?.x != null && loc?.y != null && canvas) { setLayer('anno'); setTempLocate(false); setSelected(''); cv.current?.focusPoint(loc.x, loc.y) }
  }, [rows, r, canvas, pickFromList])
  const pickZone = (viewId: string, category: string) => {
    setTouched(true); setLayer('plan'); setTempLocate(false); setSelected(''); setDeletedSel(''); setGiveRoom(null)
    setHiCat(h => (h && h.viewId === viewId && h.category === category ? null : { viewId, category }))
    cv.current?.jumpToView(viewId)
  }
  const diffNote = useCallback((it: ConfirmDiffItem) => userNote(r, it.rule, it.key.slice(it.rule.length + 1, it.key.lastIndexOf('|'))) || (it.basis ? `依据：${it.basis}` : ''), [r])

  // 阶段 4（画板 Ⓔ Ⓕ）：核对口径。没有口径（result.check_rules 不存在）时下面全部为空，页面与原来逐字节相同
  const cr = r.check_rules
  const ruleApplied = useMemo(() => (cr?.applied_items ?? []).filter(it => !it.task_id || it.task_id === task.task_id), [cr, task.task_id])
  const excluded = useMemo(() => excludedMap(cr, task.task_id), [cr, task.task_id])
  const notApplied = useMemo(() => notAppliedMap(cr, task.task_id), [cr, task.task_id])
  const refreshAfter = useCallback((t: DrawingTask | null) => {
    setCommentReloadKey(k => k + 1)
    if (t) onRechecked?.(t)
    else onRefresh?.()
  }, [onRechecked, onRefresh])
  const handleRejudgeApplied = useCallback((res: ApplyProposalsResp) => {
    setRejudgeOpen(false)
    setCardOpen(true); setTouched(true); setTab('rules')
    setCommentReloadKey(k => k + 1)
    const names = res.rules.map(ru => ru.text).filter(Boolean).join('、')
    const skipText = res.skipped_proposals.length ? `，跳过 ${res.skipped_proposals.length} 条不能生效项` : ''
    setRejudgeNote(
      res.applied_proposals.length
        ? `已按核对口径重新检查${names ? `：${names}` : ''}（本次生效 ${res.applied_proposals.length} 条${skipText}）。`
        : `没有可生效的核对口径${skipText ? `（${skipText.slice(1)}）` : ''}。`,
    )
    onRechecked?.(res)
    void loadPending()
  }, [onRechecked, loadPending])
  const pickRule = useCallback((it: AppliedRuleItem) => {
    setLayer('anno'); setHiCat(null); setTempLocate(false); setSelected(''); setDiffSel(''); setDeletedSel(''); setGiveRoom(null)
    setRuleSel(k => (k === ruleKey(it) ? '' : ruleKey(it)))
    if (it.kind === 'door' || it.door_object_id) {
      const ld = layout?.doors.find(d => d.object_id === (it.door_object_id ?? it.room_object_id))
      if (ld) requestAnimationFrame(() => cv.current?.focusPoint(ld.x, ld.y))
    } else {
      requestAnimationFrame(() => cv.current?.focusRoom(it.target_room_object_id ?? it.room_object_id))
    }
  }, [layout])
  const openProposal = useCallback((prop: RuleProposal) => {
    if (readOnly || expired) return
    if (prop.kind === 'waive' || prop.kind === 'door' || prop.source === 'model') { setRejudgeOpen(true); return }
    if (!layout) return
    const room = layout.rooms.find(x => x.object_id === prop.object_id)
    if (!room) {
      if (prop.task_id && prop.task_id !== task.task_id) pickRevision(prop.task_id)
      return
    }
    setLayer('anno'); setHiCat(null); setTempLocate(false); setSelected(''); setDiffSel(''); setDeletedSel(''); setRuleSel('')
    setGiveRoom({ objectId: prop.object_id, category: prop.category })
    requestAnimationFrame(() => cv.current?.focusRoom(prop.object_id))
  }, [readOnly, expired, layout, task.task_id, pickRevision])
  const unexclude = useCallback(async (info: ExcludedInfo, objectId: string) => {
    try { refreshAfter((await unexcludeCheckRule(info.rule_id, { task_id: task.task_id, object_id: objectId })).task) }
    catch (e) { if (e instanceof ApiError && e.status === 401) onUnauthorized?.() }
  }, [task.task_id, onUnauthorized, refreshAfter])
  const ruleInfo = cr ? { applied: ruleApplied, notApplied, excluded, selected: ruleSel, onPick: pickRule, onUnexclude: unexclude } : undefined
  const latestShown = (task.version ?? 0) === (task.latest_version ?? task.version ?? 0)
  const taskReadyError = expired
    ? (local ? '图纸文件已不在本机，不能记为核对口径' : '图纸文件已超过保留时长被删除，不能记为核对口径')
    : !latestShown
      ? '只有最新一版可以记为核对口径'
      : r.whole?.status === '格式不支持' || r.whole?.status === '读取不全'
        ? `整图检查为“${r.whole.status}”，不能记为核对口径`
        : undefined
  const resultItemMap = useMemo(() => {
    const m = new Map<string, DrawingItem>()
    for (const rb of r.rules) {
      for (const it of rb.items) m.set(`${rb.id}|${it.object_id}`, it)
    }
    return m
  }, [r.rules])
  const waiveFor = useCallback((row: RevisionRow | undefined, compact = false) => {
    if (readOnly || !row) return null
    return (
      <WaiveRule
        key={`${row.rule_id}|${row.object_id}`}
        taskId={task.task_id}
        version={task.version}
        row={row}
        resultItem={resultItemMap.get(`${row.rule_id}|${row.object_id}`)}
        layout={layout}
        inProject={task.in_project}
        taskReadyError={taskReadyError}
        compact={compact}
        onSend={compact ? sendFeedbackCanvas : sendFeedbackList}
        onSaved={t => { setCommentReloadKey(k => k + 1); onRechecked?.(t) }}
        onUnauthorized={onUnauthorized}
      />
    )
  }, [readOnly, task.task_id, task.version, task.in_project, resultItemMap, layout, taskReadyError, onRechecked, onUnauthorized, sendFeedbackCanvas, sendFeedbackList])
  const displayAnnotations = useMemo(() => {
    const byCode = new Map([
      ...r.rules,
      ...(r.consistency?.sections ?? []),
      ...(r.my_rules?.rules ?? []),
    ].flatMap(rule => rule.items).filter(item => item.anno).map(item => [item.anno!.code, item.finding]))
    return anno.data && { ...anno.data, rows: anno.data.rows.map(row => ({ ...row, finding: byCode.get(row.code) })) }
  }, [anno.data, r.rules, r.consistency, r.my_rules])

  // 阶段 7：我的规则分组、变化检测与重新判定（没有 result.my_rules 且当前无规则变化时为 undefined，清单与改前完全一致）
  const [myRuleTick, setMyRuleTick] = useState(() => getMyRulesRevision())
  const [myRuleBaseTick, setMyRuleBaseTick] = useState(() => getMyRulesRevision())
  const [activeMyRules, setActiveMyRules] = useState<MyRule[] | null>(null)
  const [myRulesRejudging, setMyRulesRejudging] = useState(false)
  const [myRulesRejudgeErr, setMyRulesRejudgeErr] = useState('')
  useEffect(() => subscribeMyRulesChanged(() => setMyRuleTick(getMyRulesRevision())), [])
  useEffect(() => { setMyRuleBaseTick(getMyRulesRevision()); setMyRulesRejudgeErr('') }, [task.task_id, task.version])
  useEffect(() => {
    if (readOnly || expired || !latestShown) { setActiveMyRules(null); return }
    let alive = true
    const loadActive = async () => {
      try {
        if (drawingProjectId) {
          if (comments?.projectOwner === false) { if (alive) setActiveMyRules(null); return }
          const resp = await getProjectMyRules(drawingProjectId)
          if (!alive) return
          const idSet = new Set(resp.rule_ids)
          setActiveMyRules(resp.rules.filter(x => idSet.has(x.rule_id) && x.status !== '已暂停'))
        } else {
          const resp = await listMyRules()
          if (!alive) return
          setActiveMyRules(resp.rules.filter(x => x.global && x.status !== '已暂停'))
        }
      } catch (e) {
        if (!alive) return
        if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
        setActiveMyRules(null)
      }
    }
    void loadActive()
    return () => { alive = false }
  }, [readOnly, expired, latestShown, drawingProjectId, comments?.projectOwner, myRuleTick, task.task_id, task.version, onUnauthorized])

  const myRuleEntries = useMemo<MyRuleListEntry[]>(() => {
    const mr = r.my_rules
    if (!mr) return []
    const allRows = displayAnnotations?.rows ?? []
    const rowByObj = new Map(allRows.filter(x => x.rule_id.startsWith('my-')).map(x => [x.object_id, x]))
    const rowByCodeMap = new Map(allRows.filter(x => x.rule_id.startsWith('my-')).map(x => [x.code, x]))
    const entries: MyRuleListEntry[] = []
    let seq = 0
    for (const rule of mr.rules) {
      for (const item of rule.items) {
        if (item.status === '未发现问题') continue
        seq++
        const code = item.code ?? `M-${String(seq).padStart(2, '0')}`
        const matchedRow = (item.anno?.code ? rowByCodeMap.get(item.anno.code) : undefined) ?? rowByObj.get(item.object_id)
        entries.push({
          code,
          annoCode: matchedRow?.code ?? item.anno?.code,
          ruleId: rule.rule_id,
          ruleName: rule.name,
          ruleStatus: rule.status,
          sourceLabel: rule.source_label,
          item,
          row: matchedRow,
        })
      }
    }
    return entries
  }, [r.my_rules, displayAnnotations])

  const myRuleMetaByCode = useMemo(() => {
    const m = new Map<string, MyRulePopMeta>()
    for (const e of myRuleEntries) {
      const meta: MyRulePopMeta = {
        displayCode: e.code,
        ruleId: e.ruleId,
        ruleName: e.ruleName,
        ruleStatus: e.ruleStatus,
        sourceLabel: e.sourceLabel,
        finding: e.item.status === '需核对' && e.item.finding !== e.item.brief ? e.item.finding : undefined,
        onOpenRule: rid => go(rulesHash(rid)),
      }
      if (e.annoCode) m.set(e.annoCode, meta)
      m.set(e.code, meta)
    }
    return m
  }, [myRuleEntries])

  const myRulesChangedReason = useMemo(() => {
    if (readOnly || expired || !latestShown) return null
    if (r.my_rules_changed?.changed) return r.my_rules_changed.reason || '规则已更新'
    if (activeMyRules === null) return null
    return detectMyRulesChange(activeMyRules, r.my_rules, myRuleTick > myRuleBaseTick)
  }, [readOnly, expired, latestShown, r.my_rules_changed, activeMyRules, r.my_rules, myRuleTick, myRuleBaseTick])

  const handleMyRulesRejudge = useCallback(async () => {
    if (myRulesRejudging) return
    setMyRulesRejudging(true); setMyRulesRejudgeErr('')
    try {
      const nextResult = await rejudgeMyRules(task.task_id)
      clearDrawingCache(task.task_id)
      setMyRuleBaseTick(getMyRulesRevision())
      setAnnoReloadKey(k => k + 1)
      if (onRechecked) onRechecked({ ...task, result: nextResult })
      else await onRefresh?.()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized?.(); return }
      setMyRulesRejudgeErr(e instanceof Error ? e.message : '重新判定失败，请重试')
    } finally {
      setMyRulesRejudging(false)
    }
  }, [myRulesRejudging, task, onRechecked, onRefresh, onUnauthorized])

  const pickMyRuleItem = useCallback((entry: MyRuleListEntry) => {
    setLayer('anno'); setHiCat(null); setDiffSel(''); setDeletedSel(''); setRuleSel(''); setGiveRoom(null)
    if (entry.annoCode && locate(pages, entry.annoCode)) {
      pickFromList(entry.annoCode)
      return
    }
    setTempLocate(isRowHandled(entry.row))
    setSelected(entry.annoCode ?? entry.code)
    const loc = entry.item.location
    if (loc?.x != null && loc?.y != null) {
      requestAnimationFrame(() => cv.current?.focusPoint(loc.x!, loc.y!))
    } else if (loc?.view && canvas) {
      const vw = canvas.views.find(v => v.title === loc.view)
      if (vw) requestAnimationFrame(() => cv.current?.jumpToView(vw.view_id))
    }
  }, [pages, pickFromList, canvas])

  const myRulesInfo = useMemo<MyRulesListInfo | undefined>(() => {
    if (!r.my_rules && !myRulesChangedReason) return undefined
    return {
      entries: myRuleEntries,
      counts: r.my_rules?.counts,
      changedReason: myRulesChangedReason,
      rejudging: myRulesRejudging,
      rejudgeErr: myRulesRejudgeErr,
      onRejudge: myRulesChangedReason ? () => void handleMyRulesRejudge() : undefined,
      onPickItem: pickMyRuleItem,
      onOpenRule: rid => go(rulesHash(rid)),
    }
  }, [r.my_rules, myRuleEntries, myRulesChangedReason, myRulesRejudging, myRulesRejudgeErr, handleMyRulesRejudge, pickMyRuleItem])

  // 阶段 7：从"我的规则"试跑命中点"在图上看"跳过来后定位到对应位置
  useEffect(() => {
    if (!focusTarget || focusTarget.taskId !== task.task_id || !canvas) return
    setTouched(true)
    setLayer('anno')
    const hitRow = focusTarget.objectId ? (displayAnnotations?.rows ?? []).find(x => x.object_id === focusTarget.objectId) : undefined
    if (hitRow && locate(pages, hitRow.code)) {
      pickFromList(hitRow.code)
      onClearFocus?.()
      return
    }
    if (focusTarget.x != null && focusTarget.y != null) {
      requestAnimationFrame(() => cv.current?.focusPoint(focusTarget.x!, focusTarget.y!))
      onClearFocus?.()
      return
    }
    if (focusTarget.objectId && layout) {
      const m = /^my-[^-]+-(.+)$/.exec(focusTarget.objectId)
      const rawId = m ? m[1] : focusTarget.objectId
      if (layout.rooms.some(rm => rm.object_id === rawId)) {
        requestAnimationFrame(() => cv.current?.focusRoom(rawId))
        onClearFocus?.()
        return
      }
    }
    if (focusTarget.view) {
      const vw = canvas.views.find(v => v.title === focusTarget.view)
      if (vw) requestAnimationFrame(() => cv.current?.jumpToView(vw.view_id))
    }
    onClearFocus?.()
  }, [focusTarget, task.task_id, canvas, displayAnnotations, pages, layout, pickFromList, onClearFocus])
  const giveFor = useCallback((row: RevisionRow | undefined, _m?: AnnotationMember) => {
    if (readOnly || !row) return null
    const waiveNode = waiveFor(row, true)
    let roomNode: ReactNode = null
    if (!expired && layout && latestShown && row.status === '需核对') {
      const room = layout.rooms.find(x => x.object_id === row.object_id)
      if (room && !room.boundary_edit && !room.check_rule && ['推测', 'AI 推测', '未识别'].includes(String(room.state)) && !room.evacuation && !EVAC_CATS.has(room.category ?? '')) {
        roomNode = <GiveRule key={room.object_id} taskId={task.task_id} version={task.version} room={room} categories={layout.categories} inProject={task.in_project} onSaved={t => onRechecked?.(t)} onUnauthorized={onUnauthorized} />
      }
    }
    return roomNode ? <>{roomNode}{waiveNode}</> : waiveNode
  }, [readOnly, expired, layout, latestShown, task.task_id, task.version, task.in_project, onRechecked, onUnauthorized, waiveFor])

  // 右上卡片"问题清单 n"：按合并后的清单条目计；批注读不到时按 issues[]；房间/门口径套用另加；不适用口径已归入"未发现问题"，计数随清单减少
  const ruleAppliedInCount = useMemo(() => ruleApplied.filter(it => it.kind !== 'waive'), [ruleApplied])
  const issueCount = (anno.data ? entryCount(anno.data.rows, labels) : r.issues.length) + ruleAppliedInCount.length

  const issuesBody = anno.data
    ? <IssueList data={displayAnnotations!} labels={labels} selected={selected} readOnly={readOnly} onPick={pickFromList} onSend={sendFeedbackList} head={<IssueCountsBar result={r} />}
        deletedRooms={r.deleted_rooms?.length ? <section className="il-deleted" data-testid="result-deleted-rooms">
          <strong>你删除的房间</strong>
          <ul className="il-items">{r.deleted_rooms.map(room => {
            const title = layout?.views.find(v => v.view_id === room.view_id)?.title ?? canvas?.views.find(v => v.view_id === room.view_id)?.title
            const coverSources = room.by?.map(id => {
              const source = layout?.rooms.find(r => r.object_id === id)
              return source?.name || source?.category || id
            }).join('、')
            return <li key={room.object_id} className={'il-item' + (deletedSel === room.object_id ? ' on' : '')}>
              <button className="il-main" type="button" data-testid="result-deleted-room" data-anno-keep onClick={() => {
                setTempLocate(false); setSelected(''); setDiffSel(''); setRuleSel(''); setGiveRoom(null); setDeletedSel(room.object_id)
                const origin = layout?.origin_rooms?.find(x => x.object_id === room.object_id)
                if (origin?.outline.length) cv.current?.focusDeletedRoom(origin.outline)
                else cv.current?.jumpToView(room.view_id)
              }}>
                <span className="il-head"><b>{room.label || '无名称房间'}</b></span>
                <span className="small muted">{[title, room.category, room.area_m2 == null ? null : `${room.area_m2.toFixed(2)} m²`].filter(Boolean).join(' · ')}</span>
                <span className="small">{room.reason === 'covered' ? `被你新增的房间覆盖${coverSources ? `（${coverSources}）` : ''}` : '你删除的'}</span>
              </button>
            </li>
          })}</ul>
        </section> : undefined}
        confirmDiff={r.confirm_diff} diffNote={diffNote} onPickDiff={pickDiff} diffSelected={diffSel} rules={ruleInfo} waiveFor={readOnly ? undefined : r => waiveFor(r, false)} myRules={myRulesInfo} revealHandledKey={revealHandledKey} />
    : (expired || anno.err)
      ? <><IssueCountsBar result={r} /><FallbackIssues r={r} labelFor={labelFor} /></>
      : <div className="il" data-testid="list-loading"><div className="small muted" role="status">正在读取问题清单……</div></div>

  const editWhy = task.files_expired ? (local ? '图纸文件已不在本机，不能再回到功能格局修改' : '图纸文件已超过保留时长被删除，不能再回到功能格局修改')
    : task.recheck_count >= task.recheck_limit ? `已达到重新检查上限（${task.recheck_limit} 次），不能再修改` : ''

  const showRules = !!cr?.applied_count || (!readOnly && pendingProposals.length > 0)
  useEffect(() => { if (tab === 'rules' && !showRules && !rejudgeNote) setTab('issues'); if (tab === 'comments' && !commentsOn) setTab('issues') }, [tab, showRules, rejudgeNote, commentsOn])
  const openRules = () => { setCardOpen(true); setTouched(true); setTab('rules') }
  const rulesBody = <div className="rs-rules-panel" data-testid="rules-panel">
    <div className="rs-rules-head">
      <span className="small muted">核对口径</span>
      <RefreshButton testId="rules-tab-refresh" spinning={rulesRefreshing} onClick={() => void refreshRulesTab()} />
    </div>
    {rulesRefreshErr && <div className="pd-err" role="alert" data-testid="rules-tab-error">{rulesRefreshErr}</div>}
    {rejudgeNote && <div role="status" data-testid="rejudge-result"><span data-testid="rejudge-done-text">{rejudgeNote}</span><button type="button" className="btn btn-ghost btn-sm" onClick={() => setRejudgeNote('')}>关闭</button></div>}
    {!readOnly && pendingProposals.length > 0 && <div className="rs-comments-head"><span>待生效的口径建议 {pendingProposals.length} 条</span><button type="button" className="btn btn-primary" data-testid="apply-proposals" onClick={() => setRejudgeOpen(true)}>生效</button></div>}
    {cr && cr.applied_count > 0 && <RuleBar check={cr} readOnly={readOnly} onRefresh={() => onRefresh?.()} onUnauthorized={onUnauthorized} />}
  </div>
  const card = (
    <ResultCard open={cardOpen} onOpen={t => { setCardOpen(true); chooseTab(t) }} onClose={() => setCardOpen(false)} tab={tab} onTab={chooseTab} issueCount={issueCount} showZones={showZones} commentCount={commentsOn ? commentState.threads.length : undefined} ruleCount={showRules ? cr?.rules.length ?? 0 : undefined}>
      {tab === 'rules' ? rulesBody : tab === 'comments' && commentsOn ? <CommentsTab threads={commentState.threads} shared={commentState.shared} me={comments!.me} hidden={commentsHidden} onHidden={setCommentsHidden} loading={commentState.loading} error={commentState.loadErr}
        onPick={t => { setCommentsHidden(false); cv.current?.openComment(t) }} /> : tab === 'zones' && showZones
        ? <ZonesTab zones={zones} hiCat={hiCat} onPick={pickZone} overview={r.overview} />
        : (
          <>
            {(r.corrections?.length || r.recheck) ? <div className="dr-folds rs-folds"><Corrections result={r} /><RecheckFold task={task} onPick={pickRevision} /></div> : null}
            {issuesBody}
            {readOnly && <RulesByRule r={r} />}
          </>
        )}
      <TaskMeta task={task} />
    </ResultCard>
  )

  const header = (jump: (viewId: string) => void) => (
    <>
      {layout && showZones && (
        <div className="seg rs-seg" role="group" aria-label="图层" data-testid="map-mode">
          <button type="button" className={layer === 'anno' ? 'on' : ''} aria-pressed={layer === 'anno'} data-testid="map-mode-anno" onClick={() => chooseLayer('anno')}>审图批注</button>
          <button type="button" className={layer === 'plan' ? 'on' : ''} aria-pressed={layer === 'plan'} data-testid="map-mode-plan"
            title="每个房间按类别着色、标房间名与面积；只汇总识别结果，不作判定" onClick={() => chooseLayer('plan')}>功能格局</button>
        </div>
      )}
      {canvas && <ViewSelect views={canvas.views} onJump={jump} />}
      <div className="rs-ver"><VersionBar task={task} onPickRevision={pickRevision} onPickVersion={onPickVersion} busy={switching} readOnly={readOnly} onUnauthorized={onUnauthorized} /></div>
      {layer === 'anno' && anno.data && (
        <span className="rs-chips" role="group" aria-label="档位筛选" data-testid="tier-filter">
          {ANNO_STATUSES.map(s => {
            const on = shown[s]
            return (
              <button key={s} type="button" className={'rs-chip' + (on ? ' on' : '')} aria-pressed={on} data-testid={`anno-show-${s}`} data-status={s}
                style={{ color: on ? ANNO_COLOR[s] : undefined, borderColor: on ? ANNO_COLOR[s] : undefined }} onClick={() => setShown(v => ({ ...v, [s]: !v[s] }))}>
                <span className="rs-dot" aria-hidden="true" style={{ background: on ? ANNO_COLOR[s] : undefined }} />{s} <span className="num">{tierCount(s)}</span>
              </button>
            )
          })}
          <button type="button" className={'rs-chip' + (showSuggest ? ' on' : '')} aria-pressed={showSuggest} data-testid="anno-show-suggest" title="图上用虚线画出修改建议"
            style={{ color: showSuggest ? SUGGEST_COLOR : undefined, borderColor: showSuggest ? SUGGEST_COLOR : undefined }} onClick={() => setShowSuggest(v => !v)}>
            <span className="rs-dash" aria-hidden="true" style={{ borderColor: showSuggest ? SUGGEST_COLOR : undefined }} />虚线修改建议
          </button>
        </span>
      )}
    </>
  )

  // 没有画布（图纸文件已删除、读不到整套图）时，工具栏那一行（版本按钮、上传修改后的图纸）单独放在主区域上方，版本切换与上传仍可用
  const plainOff = expired ? (local ? '图纸文件已不在本机，不能再在图上评论' : '图纸文件已超过保留时长被删除，不能再在图上评论') : '没有读取到整套图画布，不能在图上评论'
  const plainBar = (
    <div className="pc-bar rs-plainbar" data-testid="rs-plainbar">
      {header(() => undefined)}
      {!readOnly && comments && (
        <span className="rs-plain-tools" data-testid="plain-tools">
          {([['comment', '评论标注'], ['pen', '画笔标注']] as const).map(([k, l]) => <button key={k} type="button" className="btn btn-secondary btn-sm" disabled title={plainOff} data-testid={`plain-tool-${k}`}>{l}</button>)}
          <span className="small muted" data-testid="plain-tools-why">{plainOff}</span>
        </span>
      )}
    </div>
  )
  let main: ReactNode
  if (expired) {
    main = (
      <div className="rs-expired" data-testid="rs-expired">
        {plainBar}
        <div className="anno-empty small muted" data-testid="revision-expired">图纸文件已删除，审图批注图与功能格局图不可用；问题清单与检查结果仍可查看。</div>
        <PlanFactsAll ov={r.overview} />
        {card}
      </div>
    )
  } else if (!ready || (readOnly && anno.data === null && !anno.err)) {
    main = <div className="small muted anno-empty" role="status" data-testid="anno-loading">正在读取审图批注与整套图……</div>
  } else if (!canvas) {
    main = (
      <div className="rs-expired" data-testid="rs-nocanvas">
        {plainBar}
        <div className="a-error" role="alert" data-testid="anno-error">{anno.err || (canvasLoad.s === 'err' ? canvasLoad.msg : anno.data === null ? '正在读取审图批注……' : '这份结果没有可在图上显示的整套图。')}</div>
        {card}
      </div>
    )
  } else {
    main = (
      <ResultCanvas deletedRoomId={deletedSel} ref={cv} taskId={task.task_id} canvas={canvas} anno={displayAnnotations} layout={layout} layer={layer}
        shown={shown} showSuggest={showSuggest} selected={selected} tempLocate={tempLocate} onSelect={selectFromCanvas} hiCat={hiCat} labels={labels} readOnly={readOnly}
        noteOf={noteOf} onSend={sendFeedbackCanvas} onShowInList={code => { setCardOpen(true); setTab('issues'); setSelected(code); setDiffSel(''); setDeletedSel(''); setRevealHandledKey(k => k + 1) }}
        header={header} floating={card}
        comments={!readOnly && comments ? { me: comments.me, onQuota: comments.onQuota, onUnauthorized: onUnauthorized ?? (() => undefined), onSessionsChanged: comments.onSessionsChanged, onRechecked: comments.onRefresh, onOpenProposal: openProposal, shared: comments.shared, projectOwner: comments.projectOwner, reloadKey: commentReloadKey, onProposalDone: () => void loadPending(), onDeleted: () => void loadPending() } : undefined}
        commentState={commentState} commentsHidden={commentsHidden} onShowComments={showComments}
        commentsOff={readOnly ? '管理后台只读查看，不显示评论' : undefined}
        giveFor={giveFor}
        giveRoom={giveRoom ? { objectId: giveRoom.objectId, category: giveRoom.category, version: task.version, inProject: task.in_project, onSaved: t => { setGiveRoom(null); setCommentReloadKey(k => k + 1); onRechecked?.(t) }, onClose: () => setGiveRoom(null), onUnauthorized } : undefined}
        rules={cr && ruleApplied.length ? { applied: ruleApplied, selected: ruleSel, onSelect: setRuleSel, readOnly, taskId: task.task_id, onViewRules: openRules, onChanged: refreshAfter, onUnauthorized } : undefined}
        myRuleMetaFor={myRuleMetaByCode.size ? code => myRuleMetaByCode.get(code) : undefined} />
    )
  }
  const noBox = !!anno.data && pages.length === 0 && anno.data.pages.length > 0
  const annoLoading = !expired && !anno.err && anno.data === null && ready

  return (
    <StaleContext.Provider value={staleApi}>
    <div className={'dr-page rs-result' + (readOnly ? ' dr-embedded' : '')} data-testid="drawing-result" data-readonly={readOnly ? '1' : undefined} data-layer={layer}>
      <div className="dr-top-line rs-disc">
        <div className="dr-disclaimer" role="note" data-testid="disclaimer">{r.disclaimer}</div>
      </div>
      <header className="rs-top" data-testid="result-top">
        {!readOnly && back && <button type="button" className="btn btn-secondary rs-back" data-testid="result-back" onClick={back.onBack}>{back.label}</button>}
        <span className="rs-title">
          <h1 data-testid="result-file" title={windowName ? `原文件：${task.file_name}` : task.file_name}>
            {windowName ? windowName : <FileName name={task.file_name} />}
          </h1>
        </span>
        <span className="grow" />
        {!readOnly && onEditLayout && (
          <button type="button" className="btn btn-secondary" data-testid="edit-layout" disabled={!!editWhy} title={editWhy || '回到功能格局，修改房间类别、门的两侧后重新审查'} onClick={onEditLayout}>回到功能格局修改</button>
        )}
        {anno.data && <DownloadMenu downloads={anno.data.downloads} />}
      </header>
      <div className="rs-notes">
        <InfoChangedBar task={task} onRechecked={readOnly ? undefined : onRechecked} onUnauthorized={onUnauthorized} />
        {r.explain?.status === '生成中' && <div className="small muted" role="status" data-testid="explain-pending">通俗说明生成中：每条的第二行先显示代码模板，生成后自动更新；现在下载的文件会注明"部分说明为模板文字"。</div>}
        {!r.supported && r.message && <div className="warn" role="alert" data-testid="unsupported"><IconWarn /><span>{r.message}</span></div>}
        {task.revise_note && <div className="warn" role="status" data-testid="revise-note"><IconWarn /><span>{task.revise_note}</span></div>}
        <FilesExpiredNote task={task} />
        <WholeBox result={r} />
        {noBox && <div className="small muted" role="status" data-testid="no-world-box">这份结果的批注没有整套图坐标（旧版本数据），图上不显示批注框；问题清单照常可用。</div>}
      </div>
      <div className={'rs-main' + (switching || annoLoading ? ' switching' : '')} aria-busy={switching || annoLoading} data-testid="rs-main">{main}<WindowLoading loading={!ready} /></div>
      {rejudgeOpen && (
        <RejudgeDialog
          taskId={task.task_id}
          proposals={pendingProposals}
          onApplied={handleRejudgeApplied}
          onDismissed={id => setPendingProposals(prev => {
            const next = prev.filter(p => p.id !== id)
            setPanelCache(panelKeys.pendingProposals(task.task_id), next)
            return next
          })}
          onClose={() => setRejudgeOpen(false)}
          onUnauthorized={onUnauthorized}
        />
      )}
      {stale && <StaleDialog kind="drawing" by={stale.by} message={stale.message} busy={staleBusy} onCancel={() => setStale(null)} onRefresh={() => void refreshStale()} />}
      {handledToast && <div className="toast toast-info" role="status" data-testid="handled-toast">{handledToast}</div>}
    </div>
    </StaleContext.Provider>
  )
}

/** 按规则查看（N 条规则）：问题清单标签最底部一行，默认收起；展开是各规则与图纸一致性 */
function RulesByRule({ r }: { r: DrawingResult }) {
  const [open, setOpen] = useState(false)
  return (
    <section className={'by-rule-wrap rs-rules' + (open ? ' open' : '')} data-testid="by-rule-wrap">
      <button className="by-rule-head" aria-expanded={open} data-testid="by-rule-toggle" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={16} /></span>
        <h2 className="sec-title">按规则查看（{r.rules.length} 条规则）</h2>
      </button>
      {open && (
        <>
          <section className="by-rule" data-testid="by-rule">
            {r.rules.map(rule => <RuleSection key={rule.id} rule={rule} widthNote={rule.id === 'R4' ? r.width_note : undefined} />)}
          </section>
          {r.consistency && r.consistency.sections.length > 0 && (
            <section className="by-rule" data-testid="consistency">
              <div className="section-head"><h2 className="sec-title">图纸一致性</h2><span className="small muted" data-testid="consistency-note">{r.consistency.note}</span><span className="rule" /></div>
              {r.consistency.sections.map(rule => <RuleSection key={rule.id} rule={rule} />)}
            </section>
          )}
        </>
      )}
    </section>
  )
}
