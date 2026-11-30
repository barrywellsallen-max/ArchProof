// 功能格局图的配套信息（前端打磨第二轮 P5，原"图纸概况"折叠区拆出）：
// 图上方一行疏散概况摘要（单元、户数、楼梯、安全出口、最远户门），点开看明细表；图下方一个可折叠的户型小表（户编号、户型、套内面积）。
// 只按接口字段（result.overview）显示，不作判定、不推算。
import { useState } from 'react'
import type { DrawingOverview, EgressOverview, EgressOverviewUnit, OverviewView } from '../../types'
import { IconChevron } from '../Icons'

export function ConfTag({ c }: { c: string }) {
  return <span className={'conf conf-' + (c === '高' ? 'hi' : c === '中' ? 'mid' : 'lo')} data-testid="conf" title="可信度：高 = 图上直接得出，中 = 推测，低 = 不确定">可信度{c}</span>
}

const m2 = (v: number | null | undefined) => (v == null ? '读不出' : `${v.toFixed(2)} m²`)

function unitLine(u: EgressOverviewUnit) {
  return `${u.unit}：${u.households} 户 · 楼梯 ${u.stairs} 部${u.forms.length ? `（${u.forms.join('、')}）` : ''} · 安全出口 ${u.exits} 个 · 最远户门 ${u.farthest_m != null ? `${u.farthest_m.toFixed(2)} m` : '未求出'}`
}

/** 疏散概况：一行小字摘要（该平面的各单元），点开看明细表。title 为空时显示全部平面。 */
export function EgressLine({ eg, title }: { eg?: EgressOverview; title?: string }) {
  const [open, setOpen] = useState(false)
  if (!eg) return null
  if (!eg.available || eg.not_applicable) return <div className="pf-egress small muted" data-testid="overview-egress-reason">疏散概况：{eg.reason}</div>
  const units = title == null ? eg.units : eg.units.filter(u => u.view === title)
  if (!units.length) return null
  const h = eg.height
  return (
    <div className="pf-egress" data-testid="overview-egress">
      <button className="pf-line small" aria-expanded={open} data-testid="egress-toggle" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={12} /></span>
        <span className="muted">疏散概况</span>
        <span className="pf-sum" data-testid="egress-summary">{units.map(unitLine).join('；')}</span>
      </button>
      {open && (
        <div className="pf-detail" data-testid="egress-detail">
          <div className="small muted num" data-testid="overview-egress-height">{h.value_m != null ? `建筑高度 ${h.value_m} m（${h.source}）` : '建筑高度读不到，请补充建筑高度'}　{eg.note}</div>
          <div style={{ overflowX: 'auto' }}>
            <table className="ov-rooms">
              <thead><tr>{title == null && <th>平面</th>}<th>单元</th><th>户数</th><th>楼梯</th><th>安全出口</th><th>该层面积</th><th>最远户门</th><th>须设 2 个出口</th></tr></thead>
              <tbody>{units.map(u => (
                <tr key={u.view + u.unit} data-testid="overview-egress-unit">
                  {title == null && <td>{u.view}</td>}<td>{u.unit}</td><td className="num">{u.households}</td>
                  <td>{u.stairs} 部{u.forms.length > 0 ? `（${u.forms.join('、')}）` : ''}</td><td className="num">{u.exits}</td>
                  <td className="num" title={u.area_basis}>{m2(u.floor_area_m2)}</td>
                  <td className="num">{u.farthest_m != null ? `${u.farthest_m.toFixed(2)} m` : '未求出'}</td><td>{u.must_two}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

/** 户型小表（可折叠，默认收起）：户编号、户型、套内面积（面积表数值、可信度）；点一户展开房间与面积。 */
export function UnitsFold({ view }: { view?: OverviewView }) {
  const [open, setOpen] = useState(false)
  const [rooms, setRooms] = useState<Record<string, boolean>>({})
  if (!view || view.status !== '可处理') return null
  return (
    <div className="pf-units" data-testid="overview-view" data-title={view.title}>
      <button className="pf-line small" aria-expanded={open} data-testid="units-toggle" onClick={() => setOpen(o => !o)}>
        <span className={'chev' + (open ? ' open' : '')}><IconChevron size={12} /></span>
        <span className="muted">户型</span>
        <span className="pf-sum num" data-testid="overview-counts">{view.unit_count} 户 · 门 {view.doors} 樘 · 窗 {view.windows} 樘{view.uncertain_rooms > 0 ? ` · ${view.uncertain_rooms} 间房间类别不确定` : ''}</span>
      </button>
      {open && (
        view.units.length === 0 ? <div className="small muted">没有识别出户</div> : (
          <table className="ov-rooms pf-table" data-testid="units-table">
            <thead><tr><th>户编号</th><th>户型</th><th>套内面积</th><th>面积表</th><th>可信度</th></tr></thead>
            <tbody>{view.units.flatMap(u => {
              const k = u.id
              const row = (
                <tr key={k} data-testid="overview-unit" className="pf-unit" onClick={() => setRooms(o => ({ ...o, [k]: !o[k] }))} aria-expanded={!!rooms[k]}>
                  <td>{u.id}</td><td>{u.type}</td>
                  <td className="num" title="套内使用面积：不含阳台、管井、飘窗">{u.area_m2.toFixed(2)} m²</td>
                  <td className="num" title="图上面积表中的数值，计算口径可能不同，仅供对照" data-testid={u.table_area_m2 != null ? 'ov-table-area' : undefined}>{u.table_area_m2 != null ? `${u.table_area_m2.toFixed(2)} m²` : '—'}</td>
                  <td><ConfTag c={u.confidence} /></td>
                </tr>
              )
              if (!rooms[k]) return [row]
              return [row, (
                <tr key={k + '-r'} className="pf-rooms"><td colSpan={5}>
                  {u.confidence === '低' && <div className="small muted">{u.basis}</div>}
                  <span data-testid="overview-rooms" className="pf-room-list">{u.rooms.map(r => <span key={r.id} className="bi-chip">{r.name} <span className="num">{r.area_m2.toFixed(2)} m²</span> <ConfTag c={r.confidence} /></span>)}</span>
                </td></tr>
              )]
            })}</tbody>
          </table>
        )
      )}
    </div>
  )
}

/** 图纸文件已删除（功能格局图不可用）或平面模型不可用时：按平面列出疏散摘要与户型小表 */
export function PlanFactsAll({ ov }: { ov?: DrawingOverview }) {
  if (!ov) return null
  if (!ov.available) return <div className="small muted" data-testid="overview-unavailable">功能格局：{ov.reason || '平面模型不可用'}</div>
  return (
    <section className="pf-all" data-testid="plan-facts">
      {ov.views.filter(v => v.status === '可处理').map(v => (
        <div key={v.title} className="pf-view">
          <h3 className="small">{v.title}</h3>
          <EgressLine eg={ov.egress} title={v.title} />
          <UnitsFold view={v} />
        </div>
      ))}
    </section>
  )
}
