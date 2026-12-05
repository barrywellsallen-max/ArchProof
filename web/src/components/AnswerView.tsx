// 回答渲染：一律由接口返回的结构化字段渲染（要点、引用、废止提示、折叠分组、目录等），不在前端拼写或改写任何规范结论。
// 固定的界面文字（栏目标题、按钮、状态标签）与设计稿一致。
import { useLibTexts } from '../library/context'
import { useState } from 'react'
import { citeStatusLabel, figUrl, groupOutline, outlineMessage, pageLabel, splitNumbered } from '../format'
import type { ChatResult, ClauseResult, DeprecationNotice, OutlineGroup, RegNoticeRef, SearchResult } from '../types'
import { DrawingAnswer } from './drawing/Linked'
import { IconChevron, IconWarn } from './Icons'
import { AbolishedFigure, Appendices, Figures, PendingTag, Quote } from './parts'
import { collectedPhrase } from '../standardsCount'
import { HiddenNote, OfficialTag, SourceDeleted, TierTags, isMixed, isPersonal, personalNoteText, useAdminView } from './tier'

export interface AnswerProps {
  res: ChatResult
  activeCite: string | null
  onCite: (id: string) => void
  onAsk: (text: string) => void
  onShowStandards: () => void
  /** 右侧"引用原文"面板打开时（桌面端）：规范依据只列清单，原文在面板里看，避免重复 */
  compactRefs?: boolean
  /** 关联图纸的对话：图纸回答里的"确认"快捷按钮（只在最后一条回答上可用）与结果页入口 */
  canConfirm?: boolean
  onConfirmDrawing?: () => void
  onOpenDrawing?: (taskId: string) => void
  /** 图纸助手里：不显示“查看完整结果”之类的链接 */
  hideDrawingOpen?: boolean
}

export function AnswerView(p: AnswerProps) {
  const notice = p.res.library_notice || p.res.clause?.library_notice || p.res.search?.library_notice
  return <><AnswerBody {...p} />{p.res.reg_notices && p.res.reg_notices.length > 0 && <RegNotices items={p.res.reg_notices} />}{notice && <p className="small muted" data-testid="library-notice">{notice}</p>}</>
}

/** 阶段 6（方案第 5、10 节）：引用的规范有新的官方公告时，在回答下方显示提示块。每条的文字 `text` 由后端给出（与正文末尾那句相同、去掉"公告原文"），前端原样显示并附"公告原文"链接。 */
function RegNotices({ items }: { items: RegNoticeRef[] }) {
  return (
    <div className="reg-notice" role="note" data-testid="reg-notices">
      <ul>
        {items.map(x => (
          <li key={x.code + x.source_url} data-testid="reg-notice-item">
            {/* 兜底，后端按第 10 节应给 text：没有 text 时按字段拼 */}
            {x.text ?? `《${x.name}》（${x.code}）${x.published_date}有新的官方公告（${x.change_type}）`}
            <a className="small" style={{ marginLeft: 8 }} href={x.source_url} target="_blank" rel="noopener noreferrer" data-testid="reg-notice-link">公告原文</a>
          </li>
        ))}
      </ul>
    </div>
  )
}

function AnswerBody(p: AnswerProps) {
  const { res } = p
  if (res.answer_mode === 'DRAWING') {
    return <DrawingAnswer res={res} canConfirm={!!p.canConfirm} onConfirm={() => p.onConfirmDrawing?.()} onOpen={id => p.onOpenDrawing?.(id)} hideOpen={p.hideDrawingOpen} />
  }
  if (res.clause) return <ClauseView c={res.clause} onShowStandards={p.onShowStandards} />
  if (res.search) return <SearchView s={res.search} notice={res.notice} />
  const s = res.structured
  switch (res.answer_mode) {
    case 'CHAT':
      return <div className="ask" data-testid="chat-text">{s?.text ?? res.answer}</div>
    case 'CLARIFY':
      return <ClarifyView text={res.clarification?.message || s?.plain || res.answer} />
    case 'DEPRECATED':
      return <ClarifyView text={res.clarification?.message || s?.plain || res.answer} tag="已废止" />
    case 'OUTLINE':
      return <OutlineView outline={res.outline} onAsk={p.onAsk} />
    case 'FULL':
    case 'LIMITED':
      if (s?.points?.length) return <QaView {...p} />
      return <FallbackView {...p} />
    default:
      return <FallbackView {...p} />
  }
}

/* ---------- 追问（状态 a）：接口没有返回可选项时不显示快捷回复，只在底部保留输入框 ---------- */
function ClarifyView({ text, tag }: { text: string; tag?: string }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }} data-testid="clarify">
      {tag && <div><span className="tag tag-outline">{tag}</span></div>}
      <div className="ask">{text}</div>
    </div>
  )
}

/* ---------- 目录（状态 b）：章与节可点击，点击后发送"章节号 + 标题" ---------- */
function OutlineView({ outline, onAsk }: { outline: OutlineGroup[]; onAsk: (t: string) => void }) {
  const stds = groupOutline(outline)
  const multi = stds.length > 1
  const [open, setOpen] = useState<Record<string, boolean>>({})
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }} data-testid="outline">
      <div className="ask">这个问题涉及面较广，以下是已收录规范中相关的章节：</div>
      <div className="outline">
        {stds.map(std => (
          <div key={std.code}>
            <div className="std"><span className="n">《{std.name}》</span><span className="c">{std.code}</span></div>
            {std.chapters.map(ch => {
              const [no, title] = splitNumbered(ch.chapter)
              const key = std.code + ch.chapter
              const isOpen = !!open[key]
              return (
                <div className="ch" key={key}>
                  <div className="ch-row">
                    <button className="ch-main" data-testid="outline-chapter" title="询问这一章"
                      onClick={() => onAsk(outlineMessage(ch.chapter, std, multi))}>
                      <span className="no">{no}</span><span>{title}</span>
                    </button>
                    {ch.sections.length > 0 && (
                      <button className={'ch-toggle' + (isOpen ? ' open' : '')} aria-label={isOpen ? '收起小节' : '展开小节'} aria-expanded={isOpen}
                        onClick={() => setOpen(o => ({ ...o, [key]: !o[key] }))}><IconChevron /></button>
                    )}
                  </div>
                  {isOpen && (
                    <div className="secs">
                      {ch.sections.map(sec => (
                        <button className="btn btn-secondary" key={sec} data-testid="outline-section"
                          onClick={() => onAsk(outlineMessage(sec, std, multi))}>{sec}</button>
                      ))}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        ))}
      </div>
      <div className="ask">请选择要了解的方向。</div>
    </div>
  )
}

/* ---------- 问答回答（FULL / LIMITED）：要点 + 折叠 + 尚无法确认 + 废止提示 + 规范依据 ---------- */
function QaView({ res, activeCite, onCite, onAsk, compactRefs }: AnswerProps) {
  const s = res.structured!
  const [foldOpen, setFoldOpen] = useState(false)
  const [refsOpen, setRefsOpen] = useState(false)
  const un = s.unconfirmed
  const showUnconfirmed = !!un && (un.missing.length > 0 || un.failed.length > 0 || un.limited_note || res.answer_mode === 'LIMITED')
  const foldedCount = res.folded_items?.length || s.folded_count || 0
  const multiStd = new Set(res.folded_groups.map(g => g.standard_code)).size > 1
  const cites = res.citations
  const mixed = isMixed(cites)
  const admin = useAdminView()
  const personalCite = (id: string) => cites.some(c => c.citation_id === id && isPersonal(c))

  return (
    <div className="assistant" data-testid="qa-answer">
      {s.prefix && <div className="prefix" data-testid="prefix">结合你的项目条件（{s.prefix}）检索</div>}

      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div className="section-head"><h3>简要回答</h3><span className="rule" /><span className="small muted">系统结论</span></div>
        <div className="points" data-testid="points">
          {s.points!.map(pt => (
            <FragmentRow key={pt.no} no={pt.no} personal={!!pt.personal_note || (pt.cites.length > 0 && pt.cites.every(personalCite))}>
              {pt.text}
              {pt.cites.map(id => (
                <button key={id} className={'chip' + (activeCite === id ? ' on' : '') + (personalCite(id) ? ' personal' : '')} data-testid={`chip-${id}`}
                  aria-label={`引用 ${id}`} onClick={() => onCite(id)}>{id}</button>
              ))}
              {pt.personal_note && <span className="personal-note" data-testid="personal-note">{personalNoteText(pt.personal_note, admin)}</span>}
              {pt.abolished_cites.length > 0 && (
                <span className="abolished-note">（所引 {pt.abolished_cites.join('、')} 为已废止的原强制性条文，见废止提示）</span>
              )}
              {pt.pending.map((t, i) => <PendingTag key={i} text={t} />)}
            </FragmentRow>
          ))}
        </div>
      </div>

      {foldedCount > 0 && res.folded_groups.length > 0 && (
        <div className="fold-box" data-testid="fold-box">
          <div className="head">
            <span className="grow">
              另有 <span className="num">{foldedCount}</span> 条相关规定（已折叠，可继续追问）：
              {res.folded_groups.map((g, i) => (
                <span key={g.standard_code + g.section}>{i > 0 && '、'}{multiStd && `《${g.standard_name}》`}第 {g.section} 节 {g.title}（{g.count} 条）</span>
              ))}
            </span>
            <button className="btn btn-ghost" style={{ fontSize: 13 }} aria-expanded={foldOpen} onClick={() => setFoldOpen(o => !o)}>
              {foldOpen ? '收起' : '展开'}
            </button>
          </div>
          {foldOpen && (
            <div className="list">
              {res.folded_groups.map(g => (
                <div className="row" key={g.standard_code + g.section}>
                  <span>第 {g.section} 节　{g.title} <span className="muted small">{g.count} 条</span></span>
                  <button className="btn btn-ghost" style={{ fontSize: 13 }} data-testid="fold-ask"
                    onClick={() => onAsk(`${multiStd ? `《${g.standard_name}》` : ''}第 ${g.section} 节 ${g.title}还有哪些相关规定`)}>追问这一节 →</button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {showUnconfirmed && un && (
        <div className="box" data-testid="unconfirmed">
          <div className="title-row"><h4>尚无法确认</h4><span className="tag tag-grey">信息不足</span></div>
          {un.missing.length > 0 && (
            <>
              <div style={{ fontSize: 14 }} className="muted">以下方面在已收录规范中未检索到可核对的原文：</div>
              <ul>{un.missing.map((m, i) => <li key={i}><span>{m}</span></li>)}</ul>
            </>
          )}
          {un.limited_note && <div style={{ fontSize: 14 }}>已收录规范中的证据仅支持以上部分要点，尚不足以完整回答该问题。</div>}
          {un.failed.length > 0 && (
            <details style={{ fontSize: 14 }}>
              <summary style={{ cursor: 'pointer' }}>校对说明（{un.failed.length}）</summary>
              <div style={{ marginTop: 6, lineHeight: 1.8 }} className="muted">{un.failed.map((f, i) => <div key={i}>{f}</div>)}</div>
            </details>
          )}
        </div>
      )}

      {res.deprecation_notices.length > 0 && <DeprecationView notices={res.deprecation_notices} />}

      {cites.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} data-testid="refs">
          <div className="section-head">
            <h3>规范依据</h3><span className="small muted">{cites.length} 条</span><span className="rule" />
            {!compactRefs && (
              <button className="btn btn-ghost" style={{ fontSize: 13 }} aria-expanded={refsOpen} data-testid="toggle-refs"
                onClick={() => setRefsOpen(o => !o)}>{refsOpen ? '收起原文' : '展开原文'}</button>
            )}
          </div>
          <div className="refs">
            {cites.map(c => {
              if (c.hidden) {
                return (
                  <div className="ref personal" key={c.citation_id} data-tier="personal" data-testid={`ref-${c.citation_id}`}>
                    <div className="ref-row"><span className="cid">[{c.citation_id}]</span><HiddenNote x={c} /></div>
                  </div>
                )
              }
              const page = pageLabel(c.page)
              const personal = isPersonal(c)
              return (
                <div className={'ref' + (personal ? ' personal' : '')} key={c.citation_id} data-tier={personal ? 'personal' : 'official'}>
                  <button className="ref-row" data-testid={`ref-${c.citation_id}`} onClick={() => onCite(c.citation_id)}>
                    <span className="cid">[{c.citation_id}]</span>
                    <span>《{c.standard_name}》<span style={{ marginLeft: 6 }}>{c.standard_code}</span>
                      <span className="meta">第 {c.clause_id} 条</span>
                      {c.deprecation?.deprecated && <span className="tag tag-outline" style={{ marginLeft: 10 }}>原强制性条文已废止</span>}
                      {personal ? <span style={{ marginLeft: 10 }}><TierTags x={c} /></span> : mixed && <span style={{ marginLeft: 10 }}><OfficialTag /></span>}
                      {compactRefs && c.related_appendices.length > 0 && <span className="tag tag-neutral" style={{ marginLeft: 8 }} data-testid="tag-appendix">含附录</span>}
                      {compactRefs && c.figures.length > 0 && <span className="tag tag-neutral" style={{ marginLeft: 8 }} data-testid="tag-figure">含附图</span>}</span>
                    <span className="small muted">{page}</span>
                  </button>
                  {!c.source_deleted && c.verification_note && <div className="small muted" style={{ marginLeft: 44 }} data-testid="verification-note">{c.verification_note}</div>}
                  {c.source_deleted && <div style={{ marginLeft: 44 }}><SourceDeleted x={c} /></div>}
                  {refsOpen && !compactRefs && !c.source_deleted && (
                    <>
                      {c.audit_note && <div className="audit-warn" style={{ marginLeft: 44 }}>{c.audit_note}</div>}
                      <Quote text={c.quote} />
                      <div style={{ marginLeft: 44, display: 'flex', flexDirection: 'column', gap: 10 }}>
                        <Figures paths={c.figures} caption="原表截图" info={c.figure_info} />
                        <Appendices items={c.related_appendices} />
                      </div>
                    </>
                  )}
                  {!refsOpen && !compactRefs && !c.source_deleted && (c.figures.length > 0 || c.related_appendices.length > 0) && (
                    <div className="small muted" style={{ marginLeft: 44 }}>
                      {c.figures.length > 0 && '含表格，原表截图见展开原文'}
                      {c.figures.length > 0 && c.related_appendices.length > 0 && '；'}
                      {c.related_appendices.map(a => a.note).join('；')}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

function FragmentRow({ no, children, personal }: { no: number; children: React.ReactNode; personal?: boolean }) {
  return (
    <>
      <span className="no" data-testid="point-no">{no}</span>
      <div data-testid="point" className={personal ? 'pt-personal' : undefined} data-tier={personal ? 'personal' : undefined}>{children}</div>
    </>
  )
}

function depPersonalTag(n: DeprecationNotice, texts: ReturnType<typeof useLibTexts>) {
  const first = n.tier_labels?.[0] ?? ''
  if (first && !first.startsWith('你上传的文件')) return first
  return texts?.tier_labels.personal ?? first
}

/* ---------- 废止提示（状态 d：已废止且无替代的表格条文，附原表截图，标注仅供参考） ---------- */
function DeprecationView({ notices }: { notices: DeprecationNotice[] }) {
  const texts = useLibTexts()
  const total = notices.reduce((n, x) => n + (x.clause_ids?.length ?? 0), 0)
  const allNoMatch = notices.every(n => n.no_direct_match)
  return (
    <div className="dep-box" data-testid="dep-box">
      <div className="title-row" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <h4>废止提示</h4>
        <span className="tag tag-outline">{allNoMatch ? '已废止 · 无替代' : `已废止 ${total} 条`}</span>
      </div>
      {notices.map((n, i) => n.hidden ? <HiddenNote key={i} x={n} /> : (
        <div key={i} style={{ display: 'flex', flexDirection: 'column', gap: 12 }} data-testid="dep-notice" data-tier={isPersonal(n) ? 'personal' : 'official'} data-kind={n.kind}>
          {isPersonal(n) && <div><span className="tier-tags"><span className="tier-tag main" data-testid="tier-tag">{depPersonalTag(n, texts)}</span></span></div>}
          <div className="dep-line">{n.text}</div>
          {(n.replacement_figures ?? []).map(x => (
            <div key={x.standard_code + x.clause_id} data-testid="dep-replacement-figures">
              <div className="meta-line">现行条文 {x.standard_code} 第 {x.clause_id} 条附图</div>
              <Figures paths={x.figures} caption={`${x.standard_code} 第 ${x.clause_id} 条附图`} testId="replacement-figures" />
            </div>
          ))}
          {n.no_direct_match && n.figures.length > 0 && (
            <>
              <div className="warn"><IconWarn /><span>该条强制性条文已废止，新规范中无直接对应条文；表中数值仅供参考，不作为现行要求</span></div>
              <div className="abo-list" data-testid="dep-figures">
                {n.figures.map((f, j) => (
                  <div key={f} data-testid="dep-figure">
                    <AbolishedFigure url={figUrl(f)} alt={`${n.standard_code} 原规范表格截图 ${j + 1}`}
                      caption={`${n.standard_code}　第 ${n.clause_ids.join('、')} 条原表（${j + 1}/${n.figures.length}）　已于 ${n.date} 废止`} />
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      ))}
    </div>
  )
}

/* ---------- 无法给出回答：超出收录范围（状态 h）、依据校对未通过、检索出错 ---------- */
function FallbackView({ res, onShowStandards }: AnswerProps) {
  const s = res.structured
  const un = s?.unconfirmed
  const hasReasons = !!s && (s.reasons?.length ?? 0) > 0
  const isError = !!s?.error
  const title = isError ? '这一轮没有得到结果' : hasReasons ? '暂无法给出确定性回答' : '未收录相关规范'
  const tag = isError ? '请重试' : hasReasons ? '依据不足' : '超出范围'
  return (
    <div className="box" data-testid="fallback">
      <div className="title-row"><h4>{title}</h4><span className="tag tag-grey">{tag}</span></div>
      {isError && <div style={{ fontSize: 15, lineHeight: 1.85 }}>{s?.plain || res.answer}</div>}
      {!isError && !hasReasons && (
        <div style={{ fontSize: 15, lineHeight: 1.85 }}>{collectedPhrase()}，未找到可回答此问题的条文。为避免给出无依据的结论，本次不作回答。</div>
      )}
      {hasReasons && (
        <>
          <div style={{ fontSize: 15, lineHeight: 1.85 }}>{s?.plain}</div>
          <details style={{ fontSize: 14 }}>
            <summary style={{ cursor: 'pointer' }}>校对说明（{s!.reasons!.length}）</summary>
            <div style={{ marginTop: 6, lineHeight: 1.8 }} className="muted">{s!.reasons!.map((x, i) => <div key={i}>{x}</div>)}</div>
          </details>
        </>
      )}
      {un && un.missing.length > 0 && (
        <>
          <div style={{ fontSize: 14 }} className="muted">以下方面在已收录规范中未检索到可核对的原文：</div>
          <ul>{un.missing.map((m, i) => <li key={i}><span>{m}</span></li>)}</ul>
        </>
      )}
      {!isError && <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} onClick={onShowStandards}>查看已收录规范清单</button>}
    </div>
  )
}

/* ---------- 条文直查（状态 g） ---------- */
function ClauseView({ c, onShowStandards }: { c: ClauseResult; onShowStandards: () => void }) {
  if (c.hidden) return <div className="clause-card personal" data-testid="clause-hidden" data-tier="personal"><HiddenNote x={c} /></div>
  if (c.status === '本地规范缺失') return <div className="box" data-testid="clause-missing">
    <div className="title-row"><h4>本地规范库未包含这本规范</h4></div><div>{c.message}</div>
  </div>
  if (c.status === '规范未收录') {
    return (
      <div className="box" data-testid="clause-missing">
        <div className="title-row"><h4>未收录相关规范</h4><span className="tag tag-grey">超出范围</span></div>
        <div style={{ fontSize: 15, lineHeight: 1.85 }}>{c.message}。{collectedPhrase()}。</div>
        <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} onClick={onShowStandards}>查看已收录规范清单</button>
      </div>
    )
  }
  if (c.status === '条文不存在') {
    return (
      <div className="box" data-testid="clause-missing">
        <div className="title-row"><h4>没有找到这一条</h4><span className="tag tag-grey">条文不存在</span></div>
        <div style={{ fontSize: 15, lineHeight: 1.85 }}>{c.message}。</div>
      </div>
    )
  }
  const dep = c.deprecation
  const whole = c.status === '整本规范已废止'
  const tag = whole ? '整本规范已废止' : dep.deprecated ? (dep.scope === '全条' ? '原强制性条文已废止' : `${dep.scope}原强制性条文已废止`) : ''
  const page = pageLabel(c.page)
  const personal = isPersonal(c)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }} data-testid="clause-view">
      <div className={'clause-card' + (personal ? ' personal' : '')} data-testid="clause-card" data-tier={personal ? 'personal' : 'official'}>
        <div className="head">
          <div><div className="name">《{c.standard_name}》</div><div className="code">{c.standard_code}　第 {c.clause_id} 条{page && `　${page}`}</div></div>
          {personal ? null : tag ? <span className="tag tag-outline">{tag}</span> : <span className="tag tag-neutral">{citeStatusLabel(c.standard_status) || '现行'}</span>}
        </div>
        {personal && <TierTags x={c} />}
        <hr className="hr" />
        {c.source_deleted ? <SourceDeleted x={c} /> : (
          <>
            {whole && <div className="warn"><IconWarn /><span>{c.message}</span></div>}
            {!whole && dep.deprecated && c.message && <div className="dep-line" data-testid="clause-dep-note">{c.message}</div>}
            {c.verification_warning && <div className="audit-warn" data-testid="verification-warning">{c.verification_warning}</div>}
            {c.verification_note && <div className="small muted" data-testid="verification-note">{c.verification_note}</div>}
            <Quote text={c.text} muted={dep.deprecated || whole} />
            {c.mandatory && <div className="meta-line">强制性标注：{c.mandatory}</div>}
            <Figures paths={c.figures} caption="原表截图" info={c.figure_info} />
            <Appendices items={c.related_appendices} />
          </>
        )}
      </div>
      {c.replacements.length > 0 && (
        <>
          <div className="divider-text">由下列现行条文替代</div>
          {c.replacements.map(r => (
            <div className="clause-card current" key={r.standard_code + r.clause_id} data-testid="replacement-card">
              <div className="head">
                <div><div className="kicker">现行条文</div><div className="name">《{r.standard_name}》</div><div className="code">{r.standard_code}　第 {r.clause_id} 条</div></div>
                <span className="tag tag-neutral">{r.partial ? '现行 · 部分对应' : '现行'}</span>
              </div>
              <hr className="hr" style={{ background: 'var(--a300)' }} />
              {r.verification_warning && <div className="audit-warn">{r.verification_warning}</div>}
              {r.verification_note && <div className="small muted">{r.verification_note}</div>}
              {r.unavailable_note ? <div className="small muted">{r.unavailable_note}</div> : <Quote text={r.text} />}
              <Figures paths={r.figures ?? []} caption={`第 ${r.clause_id} 条附图`} testId="replacement-figures" />
            </div>
          ))}
        </>
      )}
      {c.replacements.length === 0 && dep.deprecated && c.replacement_note && (
        <div className="warn"><IconWarn /><span>{c.replacement_note}</span></div>
      )}
      {(c.deprecation_notices?.length ?? 0) > 0 && <DeprecationView notices={c.deprecation_notices!} />}
    </div>
  )
}

/* ---------- 只要条文列表 ---------- */
function SearchView({ s, notice }: { s: SearchResult; notice?: string }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-testid="search-view">
      {notice && <div className="warn" role="status" data-testid="fallback-notice"><IconWarn /><span>{notice}</span></div>}
      <div className="section-head"><h3>相关条文</h3><span className="rule" /><span className="small muted">只列出检索到的条文原文，不作结论</span></div>
      {s.results.length === 0 && <div className="ask">没有检索到相关条文。</div>}
      <div className="search-list">
        {s.results.map((x, i) => {
          if (x.hidden) return <div className="clause-card personal" key={'h' + i} data-testid="search-item-hidden" data-tier="personal"><HiddenNote x={x} /></div>
          const page = pageLabel(x.page)
          return (
            <div className={'clause-card' + (isPersonal(x) ? ' personal' : '')} key={(x.doc_id ?? '') + x.standard_code + x.clause_id} data-testid="search-item" data-tier={isPersonal(x) ? 'personal' : 'official'}>
              <div className="head">
                <div><div className="name">{i + 1}. 《{x.standard_name}》</div><div className="code">{x.standard_code}　第 {x.clause_id} 条{page && `　${page}`}</div></div>
                {x.deprecation.deprecated && <span className="tag tag-outline">{x.deprecation.scope === '全条' ? '原强制性条文已废止' : `${x.deprecation.scope}原强制性条文已废止`}</span>}
              </div>
              {isPersonal(x) && <TierTags x={x} />}
              <hr className="hr" />
              {x.source_deleted ? <SourceDeleted x={x} /> : (
                <>
                  {x.verification_note && <div className="small muted" data-testid="verification-note">{x.verification_note}</div>}
                  <Quote text={x.text} muted={x.deprecation.deprecated} />
                  <Figures paths={x.figures} caption="原表截图" info={x.figure_info} />
                </>
              )}
            </div>
          )
        })}
      </div>
      {s.filtered.length > 0 && (
        <div className="meta-line">另有 {s.filtered.length} 条已废止的强制性条文未列出：{s.filtered.map(f => `${f.standard_code} 第 ${f.clause_id} 条`).join('、')}。</div>
      )}
    </div>
  )
}
