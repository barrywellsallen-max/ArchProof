import { useState } from 'react'
import { citeStatusLabel, clauseParagraphs, figUrl, pageLabel } from '../format'
import type { Appendix, Citation, FigureInfo } from '../types'
import { useLightbox } from './Lightbox'
import { OfficialTag, SourceDeleted, TierTags, isPersonal } from './tier'

/** 规范原文：完整显示，不截断；PDF 行末换行连成一行，条目按编号分段。 */
export function Quote({ text, muted = false, testId }: { text: string; muted?: boolean; testId?: string }) {
  const paras = clauseParagraphs(text)
  return (
    <div className={'quote' + (muted ? ' muted-q' : '')} data-testid={testId ?? 'quote'}>
      {paras.map((p, i) => {
        const m = i > 0 ? /^([0-9]{1,2})(?=[^0-9.])/.exec(p) : null
        // 条目号单独成列，只是版面处理，文字内容不变
        return m ? <p key={i} className="item"><span className="item-no">{m[1]}</span>{p.slice(m[1].length)}</p> : <p key={i}>{p}</p>
      })}
    </div>
  )
}

/** 条文附图 / 附录截图：缩略显示，点击放大。 */
export const ABOLISHED_FIG_NOTE = '该表所属条文已废止，表中数值仅供参考'

/** 已废止且无直接对应条文的原表截图：默认只显示小缩略图，旁边写"查看原表（仅供参考）"，点击后放大查看；大图上保留"仅供参考"标注。 */
export function AbolishedFigure({ url, alt, caption }: { url: string; alt: string; caption: string }) {
  const open = useLightbox()
  const show = () => open(url, caption, { badge: '仅供参考', note: ABOLISHED_FIG_NOTE })
  return (
    <div className="abo-fig" data-testid="abolished-figure">
      <button className="abo-thumb" aria-label={`查看原表（仅供参考）：${alt}`} data-testid="abolished-thumb" onClick={show}>
        <span className="plate"><img src={url} alt={alt} loading="lazy" /></span>
      </button>
      <div className="abo-side">
        <button className="btn btn-secondary" style={{ fontSize: 13 }} data-testid="view-original-table" onClick={show}>查看原表（仅供参考）</button>
        <span className="small muted">{ABOLISHED_FIG_NOTE}</span>
        <span className="small muted">{caption}</span>
      </div>
    </div>
  )
}

export function Figures({ paths, caption, testId = 'figures', info }: { paths: string[]; caption?: string; testId?: string; info?: FigureInfo[] }) {
  const open = useLightbox()
  if (!paths.length) return null
  const flagged = (p: string) => info?.find(x => x.path === p)?.abolished_no_match
  return (
    <div className="figs" data-testid={testId}>
      {paths.map((p, i) => flagged(p) ? (
        <AbolishedFigure key={p} url={figUrl(p)} alt={`${caption ?? '附图'} ${i + 1}`}
          caption={`${caption ?? '原表截图'}（${i + 1}/${paths.length}）${info?.find(x => x.path === p)?.owner_clause ? ` · 所属第 ${info.find(x => x.path === p)!.owner_clause} 条` : ''}`} />
      ) : (
        <figure key={p} style={{ margin: 0 }}>
          <div className="plate"><img src={figUrl(p)} alt={`${caption ?? '附图'} ${i + 1}`} loading="lazy"
            onClick={() => open(figUrl(p), `${caption ?? '附图'} ${i + 1} / ${paths.length}`)} /></div>
          <figcaption className="fig-cap">{caption ?? '原表截图'}（{i + 1}/{paths.length}）· 点击放大</figcaption>
        </figure>
      ))}
    </div>
  )
}

/** 条文引用了附录：显示"相关要求见附录X"，附录截图可展开。 */
export function Appendices({ items }: { items: Appendix[] }) {
  const [openIdx, setOpenIdx] = useState<number | null>(null)
  if (!items.length) return null
  return (
    <div className="figs" data-testid="appendices">
      {items.map((a, i) => (
        <div key={a.appendix} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 15 }}>{a.note}</span>
            {a.figures.length > 0 && (
              <button className="btn btn-ghost" style={{ fontSize: 13 }} aria-expanded={openIdx === i}
                onClick={() => setOpenIdx(openIdx === i ? null : i)}>
                {openIdx === i ? '收起' : '展开'}{a.appendix}截图（{a.figures.length} 张）
              </button>
            )}
          </div>
          {openIdx === i && <Figures paths={a.figures} caption={`${a.appendix}截图`} testId="appendix-figures" />}
        </div>
      ))}
    </div>
  )
}

/** 引用原文卡片（右侧面板、手机底部弹层共用）。 */
export function CitationCard({ c, usedBy, active, onSelect, mixed }: {
  c: Citation; usedBy: number[]; active?: boolean; onSelect?: () => void
  /** 本条回答同时引用了官方库与个人库：官方条目加“官方规范库”标记，便于分清两边 */
  mixed?: boolean
}) {
  const dep = c.deprecation?.deprecated
  const page = pageLabel(c.page)
  const personal = isPersonal(c)
  return (
    <div className={'cite-card' + (active ? ' active' : '') + (personal ? ' personal' : '')} data-testid={`cite-card-${c.citation_id}`} data-active={active ? '1' : '0'}
      data-tier={personal ? 'personal' : 'official'} onClick={onSelect}>
      <div className="top">
        <span className="cid">[{c.citation_id}]{usedBy.length > 0 && ` · 被要点 ${usedBy.join('、')} 引用`}</span>
        {personal ? null : (
          <span style={{ display: 'inline-flex', gap: 6 }}>
            {mixed && <OfficialTag />}
            {dep ? <span className="tag tag-outline">原强制性条文已废止</span>
              : <span className="tag tag-neutral">{citeStatusLabel(c.status) || '现行'}</span>}
          </span>
        )}
      </div>
      <div>
        <div className="name">《{c.standard_name}》</div>
        <div className="meta">{c.standard_code}　第 {c.clause_id} 条{page && `　${page}`}</div>
      </div>
      {personal && <TierTags x={c} />}
      <hr />
      {c.source_deleted ? <SourceDeleted x={c} /> : (
        <>
          {c.audit_note && <div className="audit-warn">{c.audit_note}</div>}
          {c.verification_note && <div className="small muted" data-testid="verification-note">{c.verification_note}</div>}
          <Quote text={c.quote} />
          <Figures paths={c.figures} caption="原表截图" info={c.figure_info} />
          <Appendices items={c.related_appendices} />
        </>
      )}
    </div>
  )
}

export function PendingTag({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  const detail = text.replace(/^待验证[：:]\s*/, '')
  return (
    <span className={'pending-tag' + (open ? ' open' : '')} data-testid="pending-tag">
      <button type="button" aria-label={`待验证：${detail}`} onClick={() => setOpen(o => !o)} onBlur={() => setOpen(false)}>待验证</button>
      <span className="pending-tip" role="tooltip">{detail}</span>
    </span>
  )
}
