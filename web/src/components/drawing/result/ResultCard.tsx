// 结果页右上悬浮卡片（阶段 3 任务 ③，画板 Ⓓ）：两个标签"功能分区 / 问题清单 n"，可收起成小药丸。
// 功能分区：整套图按视图分组，组头"视图图名 · N 户 · M 个房间"，下面一张表（类别 / 数量 / 面积合计 / 来源）——数量、面积、来源都取 /layout 的 zones，前端不推算；
// 点一行：切到功能格局层、高亮这一类、画布跳到该视图。问题清单的内容由使用方传入（沿用原来的 IssueList 等）。
import type { ReactNode } from 'react'
import type { DrawingOverview, LayoutZone, LayoutZoneRow, ZoneSourceKey } from '../../../types'
import { IconCollapse, IconExpand } from '../../Icons'
import { EgressLine, UnitsFold } from '../PlanFacts'
import { catKey, sameCategory } from './model'

export type CardTab = 'zones' | 'issues' | 'comments' | 'rules'

const SRC_ORDER: [ZoneSourceKey, string][] = [['识别', '识别'], ['你确认', '你确认'], ['推测', '推测'], ['AI推测', 'AI 推测'], ['未识别', '未识别']]

/** 来源文字：全是"识别"时只写"识别"，否则列出各来源的数量（识别 2 · 你确认 1 · 推测 1） */
function sourceText(row: LayoutZoneRow): { text: string; tone: 'plain' | 'user' | 'guess' } {
  const nz = SRC_ORDER.filter(([k]) => row.source[k] > 0)
  const guess = row.source['推测'] + row.source['AI推测'] + row.source['未识别'] > 0
  const user = row.source['你确认'] > 0
  const text = nz.length === 1 && nz[0][0] === '识别' ? '识别' : nz.map(([k, label]) => `${label} ${row.source[k]}`).join(' · ')
  return { text, tone: guess ? 'guess' : user ? 'user' : 'plain' }
}

export function ZonesTab({ zones, hiCat, onPick, overview }: {
  zones: LayoutZone[]; hiCat: { viewId: string; category: string } | null; onPick: (viewId: string, category: string) => void; overview?: DrawingOverview
}) {
  if (!zones.length) return <div className="rs-empty small muted" data-testid="zones-empty">这份图纸没有建出平面模型，没有功能分区。</div>
  return (
    <div className="rs-zones" data-testid="zones">
      {zones.map(z => (
        <section key={z.view_id} className="rs-zone" data-testid="zone-group" data-view={z.view_id}>
          <div className="rs-zone-head" data-testid="zone-head">{z.title} · {z.units} 户 · {z.rooms} 个房间</div>
          <div className="crow rs-zhead small muted" aria-hidden="true"><span>类别</span><span>数量</span><span>面积合计</span><span>来源</span></div>
          {z.rows.map(row => {
            const src = sourceText(row)
            const on = !!hiCat && hiCat.viewId === z.view_id && sameCategory(hiCat.category, row.category)
            const ck = catKey(row.category)
            return (
              <button key={row.category} type="button" className={'crow rs-zrow' + (on ? ' on' : '')} aria-pressed={on} data-testid="zone-row" data-category={row.category} data-count={row.count}
                onClick={() => onPick(z.view_id, row.category)}>
                <span className="rs-zcat"><span className={'cat-sw' + (ck ? ` catc-${ck}` : ' catc-none')} aria-hidden="true" />{row.category}</span>
                <span className="num" data-testid="zone-count">{row.count}</span>
                <span className="num" data-testid="zone-area">{row.area_m2.toFixed(2)} m²</span>
                <span className={'small rs-zsrc ' + src.tone} data-testid="zone-source">{src.text}</span>
              </button>
            )
          })}
          {overview?.egress && <EgressLine eg={overview.egress} title={z.title} />}
          <UnitsFold view={overview?.views.find(v => v.title === z.title)} />
        </section>
      ))}
    </div>
  )
}

export function ResultCard({ open, onOpen, onClose, tab, onTab, issueCount, showZones, commentCount, ruleCount, children }: {
  open: boolean; onOpen: (tab: CardTab) => void; onClose: () => void
  tab: CardTab; onTab: (t: CardTab) => void
  /** "问题清单 n"的 n（合并后的条数） */
  issueCount: number
  /** 没有功能分区标签（图纸文件已删、没有建出平面模型） */
  showZones: boolean
  commentCount?: number
  ruleCount?: number
  children: ReactNode
}) {
  if (!open) {
    return (
      <div className="fpill rs-pill" data-nopan="1" data-testid="result-card-pill">
        {showZones && <button type="button" aria-label="展开功能分区" title="展开" data-testid="pill-zones" onClick={() => onOpen('zones')}><IconExpand size={18} />功能分区</button>}
        <button type="button" aria-label="展开问题清单" title="展开" data-testid="pill-issues" onClick={() => onOpen('issues')}>问题清单 <span className="num rs-pill-n">{issueCount}</span></button>
        {commentCount !== undefined && <button type="button" data-testid="pill-comments" onClick={() => onOpen('comments')}>评论 <span className="num rs-pill-n">{commentCount}</span></button>}
        {ruleCount !== undefined && <button type="button" data-testid="pill-rules" onClick={() => onOpen('rules')}>查看口径 <span className="num rs-pill-n">{ruleCount}</span></button>}
      </div>
    )
  }
  return (
    <aside className="rs-card" aria-label="图纸结果" data-nopan="1" data-testid="result-card" data-tab={tab}>
      <div className="rs-card-head">
        <div className="rs-tabs" role="tablist">
          {showZones && <button type="button" className={'rs-tab' + (tab === 'zones' ? ' on' : '')} role="tab" aria-selected={tab === 'zones'} data-testid="tab-zones" onClick={() => onTab('zones')}>功能分区</button>}
          <button type="button" className={'rs-tab' + (tab === 'issues' ? ' on' : '')} role="tab" aria-selected={tab === 'issues'} data-testid="tab-issues" onClick={() => onTab('issues')}>问题清单 <span className="num" data-testid="issues-n">{issueCount}</span></button>
          {commentCount !== undefined && <button type="button" className={'rs-tab' + (tab === 'comments' ? ' on' : '')} role="tab" aria-selected={tab === 'comments'} data-testid="tab-comments" onClick={() => onTab('comments')}>评论 <span className="num">{commentCount}</span></button>}
          {ruleCount !== undefined && <button type="button" className={'rs-tab' + (tab === 'rules' ? ' on' : '')} role="tab" aria-selected={tab === 'rules'} data-testid="tab-rules" onClick={() => onTab('rules')}>查看口径 <span className="num">{ruleCount}</span></button>}
        </div>
        <button type="button" className="float-x" aria-label="收起" title="收起" data-testid="card-collapse" onClick={onClose}><IconCollapse size={18} /></button>
      </div>
      <div className="rs-card-body" data-testid="result-card-body">{children}</div>
    </aside>
  )
}
