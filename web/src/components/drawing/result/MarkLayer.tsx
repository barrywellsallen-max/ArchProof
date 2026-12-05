import { ConclusionNotes } from '../annoShared'
// 审图批注层与批注浮窗内容（前端打磨 11/08 的 AnnoMap 搬到整套图画布上；阶段 3 任务 ③，画板 Ⓓ）。
// 批注框、编号标签与合成批注按"每页一层"画：一层 = 一个 SVG，viewBox 是页面坐标，放在这一页世界坐标范围对应的屏幕矩形上，
// 所以批注框是直线矩形（问题红 / 建议橙 / 需核对蓝）、标签字号按屏幕像素固定、避让与合成逐处细框都沿用原来的做法（labelLayout.ts）。
// 只按接口字段渲染，不拼写、不改写结论。
import { useDeferredValue, useEffect, useMemo, type ReactNode } from 'react'
import type { AnnotationMark, AnnotationMember, MyRuleStatus, RecheckVerdict, RevisionRow } from '../../../types'
import { IconX } from '../../Icons'
import { ActionIcon, ANNO_COLOR, FeedbackBox, FindingDetails, SUGGEST_COLOR, type SendFeedback } from '../annoShared'
import { boxOf, layoutLabels, type PlacedLabel } from '../labelLayout'
import { RecheckTag } from '../Recheck'
import type { PlacedPage } from './model'

export const LABEL_PX = 11            // 编号标签的屏幕字号（像素），不随缩放变化

/** 选中的编号 → 图上的批注（合成的批注按其中每一处的编号也能找到）与其中的那一处 */
export function findMark(marks: AnnotationMark[], code: string): { mark?: AnnotationMark; member?: AnnotationMember } {
  if (!code) return {}
  for (const m of marks) {
    if (m.code === code) return { mark: m }
    const x = m.members?.find(y => y.code === code)
    if (x) return { mark: m, member: x }
  }
  return {}
}

export function MarkLayer({ page, marks, selected, onPick, showSuggest, fresh, k, onLabelRects, displayCodeOf, tempMark }: {
  page: PlacedPage; marks: AnnotationMark[]; selected: string; onPick: (c: string) => void; showSuggest: boolean; fresh: Set<string>
  /** 屏幕像素 / 页面坐标 */
  k: number
  /** 编号标签避让之后每个标签占的矩形（页面坐标）：评论图钉据此让开批注编号（阶段 3 任务 ④）；卸载时传空 */
  onLabelRects?: (pageId: string, rects: { x: number; y: number; w: number; h: number }[]) => void
  /** 阶段 7：我的规则批注在画布上显示短编号（M-01 等） */
  displayCodeOf?: (code: string) => string | undefined
  /** 已处理条目点击定位时的临时灰色虚线框（离开后消失） */
  tempMark?: AnnotationMark | null
}) {
  const kd = useDeferredValue(k)               // 缩放过程中标签避让按稍旧的比例重排，缩放本身（SVG 的 viewBox）不受影响
  const fs = LABEL_PX / Math.max(kd, 0.0005)
  const displayMarks = useMemo(() => (displayCodeOf
    ? marks.map(m => { const d = displayCodeOf(m.code); return d ? { ...m, label: d } : m })
    : marks), [marks, displayCodeOf])
  const labels = useMemo(() => layoutLabels(displayMarks, fs, page.width, page.height, c => (fresh.has(c) ? ' 新增' : '')), [displayMarks, fs, page.width, page.height, fresh])
  const drawn = new Set<PlacedLabel>()
  const uniq: PlacedLabel[] = []
  for (const m of marks) { const l = labels.get(m.code); if (l && !drawn.has(l)) { drawn.add(l); uniq.push(l) } }
  useEffect(() => {
    if (!onLabelRects) return
    onLabelRects(page.page_id, uniq.map(l => ({ x: l.x, y: l.y, w: l.w, h: l.h })))
    return () => onLabelRects(page.page_id, [])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [labels, page.page_id, onLabelRects])
  const { mark: sel, member: selMember } = findMark(marks, selected)
  const statusOf = (c: string) => marks.find(m => m.code === c)?.status ?? '需核对'
  return (
    <svg className="anno-layer rs-anno" viewBox={`0 0 ${page.width} ${page.height}`} preserveAspectRatio="none" data-testid="anno-layer" data-page={page.page_id} aria-label="批注">
      {showSuggest && (
        <g className="anno-suggests" pointerEvents="none">
          {marks.flatMap((m, mi) => m.entities.map((e, i) => (
            <g key={`${m.code}|${mi}|${i}`}>
              <path d={e.d} fill="none" stroke={SUGGEST_COLOR} strokeWidth={1.4} strokeDasharray="5 3" vectorEffect="non-scaling-stroke" data-testid="anno-suggest" />
              {e.text && <text x={e.x} y={e.y} fontSize={fs * 0.9} fill={SUGGEST_COLOR}>{e.text}</text>}
            </g>
          )))}
        </g>
      )}
      {/* 点击区域（透明，垫在下层）：批注框外扩一点，编号小也好点 */}
      <g className="anno-hits">
        {marks.map((m, mi) => {
          const b = boxOf(m)
          return <rect key={`${m.code}|${mi}`} data-shape="mark" data-hit={m.code} x={b.l - fs * 0.4} y={b.t - fs * 0.4} width={b.r - b.l + fs * 0.8} height={b.b - b.t + fs * 0.8} fill="transparent"
            onClick={e => { e.stopPropagation(); onPick(m.code) }} />
        })}
      </g>
      {marks.map((m, mi) => {
        const on = sel === m
        return (
          <g key={`${m.code}|${mi}`} data-shape="mark" data-testid="anno-mark" data-code={m.code} data-status={m.status} data-count={m.count ?? undefined} className={'anno-mark' + (on ? ' on' : '')}
            role="button" aria-label={`批注 ${m.label ?? m.code}`} aria-pressed={on} onClick={e => { e.stopPropagation(); onPick(m.code) }}>
            <path d={m.d} fill="transparent" stroke={ANNO_COLOR[m.status]} strokeWidth={on ? 3 : 1.6} vectorEffect="non-scaling-stroke" data-testid="anno-frame" />
          </g>
        )
      })}
      {sel?.members && (        // 合成的批注被选中：画出每一处（细线），选中的那一处加粗并淡色填充
        <g className="anno-members" pointerEvents="none" data-testid="anno-members">
          {sel.members.map(x => (
            <path key={x.code} d={x.d} fill={x === selMember ? ANNO_COLOR[sel.status] : 'none'} fillOpacity={0.18} stroke={ANNO_COLOR[sel.status]}
              strokeWidth={x === selMember ? 2.6 : 0.8} vectorEffect="non-scaling-stroke" data-testid="anno-member-frame" data-code={x.code} data-on={x === selMember ? '1' : undefined} />
          ))}
        </g>
      )}
      {tempMark && (() => {
        const b = boxOf(tempMark)
        const f = fs * 1.15
        const disp = displayCodeOf?.(tempMark.code) ?? tempMark.label ?? tempMark.code
        return (
          <g data-shape="mark" data-testid="anno-temp-mark" data-code={tempMark.code} data-status={tempMark.status} className="anno-temp-mark" pointerEvents="none">
            <path d={tempMark.d} fill="rgba(128, 128, 128, 0.08)" stroke="#888888" strokeWidth={2} strokeDasharray="6 4" vectorEffect="non-scaling-stroke" data-testid="anno-temp-frame" />
            <text x={b.r + 2} y={b.t - f * 0.25} fontSize={f} fontWeight="bold" fill="#666666" paintOrder="stroke" stroke="#fff" strokeWidth={f / 4} data-testid="anno-temp-label">
              {disp}（已处理）
            </text>
          </g>
        )
      })()}
      <g className="anno-labels">
        {uniq.map((l, li) => {
          const col = ANNO_COLOR[statusOf(l.code)]
          const hidden = sel && l.codes.includes(sel.code)
          return (
            <g key={`${l.code}|${li}`} data-shape="mark" data-testid="anno-label" data-code={l.code} data-mode={l.mode} data-count={l.codes.length} className="anno-label" role="button"
              aria-label={`批注 ${l.codes.map(c => c.startsWith('M-') ? marks.find(m => m.code === c)?.label ?? c : c).join('、')}`} style={hidden ? { visibility: 'hidden' } : undefined} onClick={e => { e.stopPropagation(); onPick(l.code) }}>
              <title>{l.codes.map(c => marks.find(m => m.code === c)?.label ?? c).join('、')}</title>
              {l.lead && <line x1={l.lead[0]} y1={l.lead[1]} x2={l.lead[2]} y2={l.lead[3]} stroke={col} strokeWidth={0.8} vectorEffect="non-scaling-stroke" />}
              {l.mode === 'dot'
                ? <circle cx={l.x + l.w / 2} cy={l.y + l.h / 2} r={l.w / 2} fill={col} stroke="#fff" strokeWidth={l.w / 6} />
                : <text x={l.x + fs * 0.12} y={l.y + l.h * 0.82} fontSize={fs} fontWeight="bold" fill={col} paintOrder="stroke" stroke="#fff" strokeWidth={fs / 4.5}
                  data-testid="anno-label-text">{l.text}</text>}
            </g>
          )
        })}
        {sel && (() => {        // 选中的批注：完整编号（合成的批注写"编号 共 N 处"），画在最上层
          const l = labels.get(sel.code)
          const b = boxOf(sel)
          const f = fs * 1.2
          const x = l && l.mode === 'full' && l.code === sel.code ? l.x : b.r + 2
          const y = l && l.mode === 'full' && l.code === sel.code ? l.y + l.h * 0.82 : b.t - f * 0.25
          return (
            <text x={x} y={y} fontSize={f} fontWeight="bold" fill={ANNO_COLOR[sel.status]} paintOrder="stroke" stroke="#fff" strokeWidth={f / 4} data-testid="anno-label-selected" pointerEvents="none">
              {displayCodeOf?.(sel.code) ?? sel.label ?? sel.code}{fresh.has(sel.code) ? ' 新增' : ''}
            </text>
          )
        })()}
      </g>
    </svg>
  )
}

/** 多处的位置只组合既有对象、两侧与轴线字段，不从结论句子解析信息。 */
function MemberPlace({ row, fallback }: { row?: RevisionRow; fallback: string }) {
  if (!row) return <span>{fallback}</span>
  const object = row.item || row.object
  const rooms = row.place?.rooms ?? []
  const showRooms = rooms.length > 0 && !(rooms.length === 1 && !('sep' in rooms[0]) && rooms[0].text === object)
  const axis = row.place?.axis || (!row.place ? row.location : '')
  return <span>{object}{showRooms && <> · {rooms.map((room, i) => 'sep' in room ? <span key={i}>{room.sep}</span> : <span key={i} className={room.guess ? 'pl-guess' : undefined}>{room.text}{room.guess && <small className="pl-guess-tag">推测</small>}</span>)}</>}{axis && <> · {axis}</>}</span>
}

export interface MyRulePopMeta {
  displayCode: string
  ruleId: string
  ruleName: string
  ruleStatus: MyRuleStatus
  sourceLabel: string
  finding?: string
  onOpenRule: (ruleId: string) => void
}

/** 浮窗内容：通俗说明、原判定说明、依据、逐处位置及共用反馈入口。
 *  合成的批注（Q4）：标题为编号与"共 N 处"，列出每一处（编号 + 第一行），点一处高亮并定位，该处的反馈在列表下方。 */
export function PopBody({ row, rows, mark, member, label, note, readOnly, onSend, onClose, onPickMember, onShowInList, give, myRuleMeta }: {
  rows?: Map<string, RevisionRow>
  row?: RevisionRow; mark: AnnotationMark; member?: AnnotationMember; label?: RecheckVerdict
  /** "依据你确认的功能分区"等注明（取自这一项检查结论里的注明文字，不改写） */
  note?: string
  readOnly: boolean; onSend: SendFeedback; onClose: () => void
  onPickMember: (code: string) => void; onShowInList?: () => void
  /** 阶段 4（画板 Ⓔ）：给出核对口径的表单（房间类别拿不准的需核对才有；其余浮窗与原来逐字节相同） */
  give?: ReactNode
  /** 阶段 7：我的规则批注的元信息（官方批注不传，渲染与改前完全一致） */
  myRuleMeta?: MyRulePopMeta
}) {
  const merged = !!mark.members?.length
  return (
    <>
      <div className="pop-head">
        <span className={'tidy-dot ' + (mark.status === '问题' ? 'fail' : mark.status === '建议' ? 'warn' : 'check')} aria-label={mark.status} />
        <b className="rev-code" style={{ color: ANNO_COLOR[mark.status] }} data-testid="pop-code">{myRuleMeta?.displayCode ?? mark.code}</b>
        {merged && <span className="tag tag-neutral" data-testid="pop-count">共 {mark.count ?? mark.members!.length} 处</span>}
        {onShowInList && <button className="btn btn-ghost btn-sm pop-list" aria-label="在问题清单中查看" title="在问题清单中查看" data-testid="pop-show-in-list" onClick={onShowInList}><ActionIcon kind="list" /></button>}
        {label && <RecheckTag v={label} testId="pop-recheck" />}
        <button className="btn btn-ghost btn-sm pop-close" aria-label="关闭" data-testid="pop-close" onClick={onClose}><IconX size={14} /></button>
      </div>
      {myRuleMeta && (
        <div className="mr-result-tags" data-testid="pop-my-rule-tags">
          <span className="tag mr-tag-mine">我的规则</span>
          {myRuleMeta.ruleStatus === '待验收' && <span className="tag mr-tag-pending-dash">待验收</span>}
          <span className="tag mr-tag-src">{myRuleMeta.sourceLabel}</span>
        </div>
      )}
      <div className="rev-line2" data-testid="pop-line2">{myRuleMeta?.finding || row?.brief || member?.brief || mark.brief || row?.line2 || row?.finding || mark.line2}{!row?.brief && row?.line2_source === 'AI' && <span className="tag tag-outline rev-src" data-testid="pop-ai" title="由 AI 生成，经代码校对数字与条文号">AI 说明</span>}</div>
      <ConclusionNotes row={row || mark} />
      {myRuleMeta && (
        <button type="button" className="btn btn-ghost small mr-result-link" data-testid="pop-my-rule-link" onClick={() => myRuleMeta.onOpenRule(myRuleMeta.ruleId)}>
          规则：{myRuleMeta.ruleName} ›
        </button>
      )}
      {note && <div className="small pop-basis-user" data-testid="pop-basis-user">{note}</div>}
      {row?.basis && <details className="small muted" data-testid="pop-basis"><summary>依据：{row.basis}</summary><div className="rev-clause">{row.clause_text || '条文原文暂不可用'}</div></details>}
      {merged && (
        <ul className="pop-members" data-testid="pop-members">
          {mark.members!.map(x => (
            <li key={x.code}>
              <button className={'pop-member' + (x === member ? ' on' : '')} data-testid="pop-member" data-code={x.code} aria-pressed={x === member} onClick={() => onPickMember(x.code)}>
                <b className="rev-code">{x.code}</b><MemberPlace row={rows?.get(x.code)} fallback={x.line1} />
              </button>
            </li>
          ))}
        </ul>
      )}
      {row?.has_suggestion && (!merged || member) && <div className="small pop-suggest" data-testid="pop-suggestion"><span style={{ color: SUGGEST_COLOR }}>- - 虚线建议</span>　{row.suggestion}</div>}
      {give}
      {row && merged && !member && <FindingDetails row={row} compact />}
      {row && !give && (!merged || member) && <FeedbackBox row={row} readOnly={readOnly} onSend={onSend} compact />}
    </>
  )
}
