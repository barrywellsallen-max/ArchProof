import { useVisibleEffect } from '../Retained'
// 确认页的房间卡片、门卡片（画板 Ⓑ）：点房间 / 门打开，按住卡片空白处可拖动。
// 类别清单、识别依据、不可编辑原因、候选房间、依赖的规则都来自 /layout，这里只负责显示与收集用户的选择。
import { useRef, useState, type ComponentProps, type PointerEvent as RPointerEvent, type ReactNode } from 'react'
import { useViewer, whoText } from '../../../collab'
import type { LayoutDoor, LayoutRoom, RuleScope } from '../../../types'
import { ActionIcon } from '../annoShared'
import { RuleBox } from '../rules/RuleBox'
import type { PreviewState } from '../rules/usePreviews'
import { isGenerated, UNEDITABLE_FALLBACK, type DoorShow, type RoomShow } from './draft'

const CARD_W = 268

export function CardAction({ kind, label, tooltip = label, pressed, disabled, testId, onClick }: {
  kind: ComponentProps<typeof ActionIcon>['kind']; label: string; tooltip?: string; pressed?: boolean
  disabled?: boolean; testId?: string; onClick: () => void
}) {
  return <button type="button" className={'btn btn-ghost btn-sm' + (pressed ? ' fb-on' : '')}
    title={tooltip} aria-label={label} aria-pressed={pressed} disabled={disabled} data-testid={testId} onClick={onClick}>
    <ActionIcon kind={kind} />
  </button>
}

/** 卡片外壳：位置 = 锚点（屏幕坐标）旁边 + 用户拖动的偏移，始终夹在画布内 */
function CardShell({ title, anchor, size, flash, label, testId, onClose, children }: {
  title: string; anchor: [number, number]; size: { w: number; h: number }; flash: boolean; label: string; testId: string; onClose: () => void; children: ReactNode
}) {
  const [off, setOff] = useState({ x: 0, y: 0 })
  const el = useRef<HTMLDivElement>(null)
  const [ch, setCh] = useState(260)                       // 卡片实际高度：用来把卡片夹在画布里，不被底部工具栏盖住
  useVisibleEffect(() => {
    const node = el.current
    if (!node) return
    // 原生 details 的展开不会触发 React 渲染，需监听真实高度后重新夹在画布内。
    const observer = new ResizeObserver(() => setCh(node.offsetHeight))
    observer.observe(node)
    return () => observer.disconnect()
  }, [])
  const drag = useRef<{ mx: number; my: number; ox: number; oy: number } | null>(null)
  const width = Math.min(CARD_W, Math.max(0, size.w - 16))
  let left = anchor[0] + 14
  if (left + width > size.w - 12) left = anchor[0] - width - 14
  const clampX = (v: number) => Math.max(8, Math.min(size.w - width - 8, v))
  const clampY = (v: number) => Math.max(8, Math.min(Math.max(8, size.h - ch - 8), v))
  const x = clampX(clampX(left) + off.x)
  const y = clampY(clampY(anchor[1] - 10) + off.y)
  const down = (e: RPointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('button, select, input, option, a, label, summary')) return
    e.currentTarget.setPointerCapture(e.pointerId)
    drag.current = { mx: e.clientX, my: e.clientY, ox: off.x, oy: off.y }
  }
  const move = (e: RPointerEvent<HTMLDivElement>) => { const d = drag.current; if (d) setOff({ x: d.ox + e.clientX - d.mx, y: d.oy + e.clientY - d.my }) }
  const up = (e: RPointerEvent<HTMLDivElement>) => { drag.current = null; try { e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* 已释放 */ } }
  return (
    <div ref={el} className={'cf-card' + (flash ? ' flash' : '')} role="dialog" aria-label={label} title="按住卡片空白处可拖动" data-nopan="1" data-testid={testId}
      style={{ left: x, top: y, width, maxHeight: Math.max(120, size.h - 16), overflowY: 'auto' }} onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}>
      <div className="cf-card-head"><strong data-testid={`${testId}-title`}>{title}</strong>
        <button type="button" className="cf-x" aria-label="关闭" data-testid={`${testId}-close`} onClick={onClose}>×</button></div>
      {children}
    </div>
  )
}

const EDIT_VERB: Record<string, string> = { clipped: '扣除新增房间后', adjust: '你修改后', split: '你切分后', merge: '你合并后' }

/** 改过边界的房间：面积行改成"原识别 a → 你修改后 b m²"（数值来自接口 / 草稿，不在这里算） */
function AreaLine({ room }: { room: LayoutRoom }) {
  const be = room.boundary_edit
  if (!be || be.kind === 'add') return <div className="cf-f"><span>面积</span><span className="cf-v num" data-testid="room-card-area">{room.area_m2 == null ? '—' : room.area_m2.toFixed(2)} m² <span className="small muted">由边界算出</span></span></div>
  return (
    <div className="cf-f"><span>面积</span>
      <span className="cf-v num" data-testid="room-card-area">原识别 {be.orig_area_m2.toFixed(2)}{be.kind === 'clipped' ? ' m²' : ''} → {EDIT_VERB[be.kind]} {be.area_m2.toFixed(2)} m²
        {be.across_wall && <span className="small muted"> · 隔墙不计</span>}</span></div>
  )
}

/** 阶段 4（第 48 条 B）：房间卡片上的"记为核对口径"（默认不勾选；勾选后显示只读的同类条件、范围与预览） */
export interface GiveRuleProps { error?: string; onFix?: () => void; checked: boolean; scope: RuleScope | ''; state: PreviewState | undefined; inProject?: boolean; onToggle: (v: boolean) => void; onScope: (s: RuleScope) => void }

export function RoomCard({ room, show, categories, anchor, size, flash, onClose, onCategory, onName, onToggle, onUncarry, onRestore, give, onCancelRule, inputName, onInputName, deleted, roomActions, clipSources }: {
  deleted?: boolean; roomActions?: ReactNode; clipSources?: string
  inputName?: string; onInputName?: (name: string) => void
  room: LayoutRoom; show: RoomShow; categories: string[]; anchor: [number, number]; size: { w: number; h: number }; flash: boolean
  give?: GiveRuleProps | null
  /** 取消"按你的核对口径"（项目里已有的生效口径预填；取消后这处按原识别，提交时在 exclude_rules 里说明） */
  onCancelRule?: () => void
  onClose: () => void
  onCategory: (category: string, name: string) => void
  onName: (name: string) => void
  onToggle: (name: string) => void
  onUncarry: () => void
  /** 还原这个房间被改过的边界（调整 / 切分 / 合并） */
  onRestore?: () => void
}) {
  const [name, setName] = useState(inputName ?? show.name ?? '')
  const title = `${room.unit ? room.unit + ' · ' : ''}${show.name || '无名称房间'}`
  const area = room.area_m2 == null ? '—' : room.area_m2.toFixed(2)
  const canConfirm = !!show.category
  const viewer = useViewer()
  const why = show.confirmed ? '你已确认。判定时按高可信度，结论注明“依据你确认的功能分区”。' : show.why
  // 阶段 5：共享项目里后端给 confirmed_by（确认人用户名，自己显示"你"）；没有这个字段时不显示
  const byLine = room.confirmed_by && (show.confirmed || show.rule) ? <p className="small by-tag" data-testid="room-card-confirmed-by">{whoText(room.confirmed_by, viewer?.username)} {room.check_rule ? '给出口径' : '确认'}</p> : null
  const kind = room.boundary_edit?.kind
  const deleteHint = isGenerated(room) || kind === 'adjust'
    ? <span className="small muted cf-delete-hint">删除前请先撤销那次修改</span>
    : null
  const carriedBoundary = room.boundary_edit?.carried_from != null
  const restoreBoundary = onRestore && <CardAction kind="undo"
    label={carriedBoundary ? '取消沿用（回到原识别的边界）' : '还原边界'}
    testId={carriedBoundary ? 'room-card-edit-uncarry' : 'room-card-restore'} onClick={onRestore} />
  if (deleted) return <CardShell title={title} anchor={anchor} size={size} flash={flash} label="已删除房间" testId="room-card" onClose={onClose}><div className="cf-room-actions">{roomActions}</div></CardShell>
  if (room.boundary_edit?.kind === 'add') return (
    <CardShell title={show.name || show.category || '新增房间'} anchor={anchor} size={size} flash={flash} label="房间卡片" testId="room-card" onClose={onClose}>
      <div className="cf-f"><span>类别</span><span className="cf-v" data-testid="room-card-category">{show.category}</span></div>
      <AreaLine room={room} />
      {room.boundary_edit.no_wall && <p className="small muted">按你画的边界计算（附近没有墙线）。</p>}
      <p className="small cf-why" data-testid="room-card-why">你已确认 · 依据你新增的房间</p>
      <div className="cf-room-actions">{deleteHint}{roomActions}</div>
    </CardShell>
  )
  if (isGenerated(room)) {
    // 切分 / 合并得到的房间：类别在切分 / 合并时已选；要改先还原边界再重做
    return (
      <CardShell title={title} anchor={anchor} size={size} flash={flash} label="房间卡片" testId="room-card" onClose={onClose}>
        <div className="cf-f"><span>类别</span><span className="cf-v" data-testid="room-card-category">{show.category || '—'}</span></div>
        <AreaLine room={room} />
        <p className="small cf-why" data-testid="room-card-why" style={{ color: 'var(--c-pass)' }}>
          {room.boundary_edit?.kind === 'split' ? '由你切分得到，类别是切分时选的；' : '由你合并得到，类别是合并时选的；'}结论将注明“依据你修改的边界”。
        </p>
        {room.boundary_edit?.carried_from != null && <p className="small cf-carried" data-testid="room-card-edit-carried">沿用第 {room.boundary_edit.carried_from} 版你的修改</p>}
        <div className="cf-room-actions">{deleteHint}{restoreBoundary}</div>
      </CardShell>
    )
  }
  if (!room.editable) {
    return (
      <CardShell title={title} anchor={anchor} size={size} flash={flash} label="房间卡片" testId="room-card" onClose={onClose}>
        <div className="cf-f"><span>类别</span><span className="cf-v" data-testid="room-card-category">{show.category || '未识别'}</span></div>
        <div className="cf-f"><span>名称</span><span className="cf-v">{show.name || '—'}</span></div>
        {room.boundary_edit?.kind === 'clipped' ? <AreaLine room={room} />
          : <div className="cf-f"><span>面积</span><span className="cf-v num">{area} m² <span className="small muted">由边界算出</span></span></div>}
        {room.boundary_edit?.kind === 'clipped' && clipSources && <p className="small muted">扣除来源：{clipSources}</p>}
        {show.why && <p className="small muted cf-why" data-testid="room-card-why">{show.why}</p>}
        <p className="small cf-ro" data-testid="room-card-readonly">{room.not_editable_reason || UNEDITABLE_FALLBACK}</p>
        <div className="cf-room-actions">{deleteHint}{roomActions}</div>
      </CardShell>
    )
  }
  return (
    <CardShell title={title} anchor={anchor} size={size} flash={flash} label="房间卡片" testId="room-card" onClose={onClose}>
      <label className="cf-f">类别
        <select className="input" data-testid="room-card-category" value={show.category ?? ''} onChange={e => { if (e.target.value) onCategory(e.target.value, name) }}>
          {!show.category && <option value="">请选择类别</option>}
          {categories.map(c => <option key={c} value={c}>{c}</option>)}
        </select>
      </label>
      <label className="cf-f">名称
        <input className="input" data-testid="room-card-name" value={name} maxLength={40}
          onChange={e => { setName(e.target.value); onInputName?.(e.target.value) }} onBlur={() => { if ((show.confirmed || show.rule) && name.trim() !== (show.name ?? '')) onName(name) }}
          onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur() }} />
      </label>
      <AreaLine room={room} />
      {room.boundary_edit?.kind === 'clipped' && clipSources && <p className="small muted">扣除来源：{clipSources}</p>}
      {room.boundary_edit && room.boundary_edit.no_wall && <p className="small muted" data-testid="room-card-nowall">按你画的边界计算（附近没有墙线）。</p>}
      {why && <p className="small cf-why" data-testid="room-card-why" style={show.confirmed ? { color: 'var(--c-pass)' } : undefined}>{why}</p>}
      {byLine}
      {room.boundary_edit?.carried_from != null && <p className="small cf-carried" data-testid="room-card-edit-carried">沿用第 {room.boundary_edit.carried_from} 版你的修改</p>}
      {show.rule && <p className="small cf-rule" data-testid="room-card-rule">{show.rule.saved ? '项目里已有这条核对口径，' : ''}提交后按口径判定；你也可以直接改类别，改后按你的选择。</p>}
      {show.rule?.saved && onCancelRule && <button type="button" className="btn cf-btn" data-testid="room-card-rule-cancel" onClick={onCancelRule}>取消按口径（按原识别）</button>}
      {show.carried && room.carried_from != null && <p className="small cf-carried" data-testid="room-card-carried">沿用第 {room.carried_from} 版你的确认</p>}
      {!show.confirmed && !canConfirm && <p className="small muted" data-testid="room-card-need-category">这个房间没有识别出类别，选择类别后才能确认。</p>}
      {give && (
        <div className="rl-give cf-give" data-testid="room-card-give">
          <label className="rl-check"><input type="checkbox" data-testid="room-card-give-check" checked={give.checked} onChange={e => give.onToggle(e.target.checked)} />
            <span>记为核对口径：本项目里同类房间也按此判定</span></label>
          {give.error && <div role="alert" data-testid="card-rule-error">{give.error}<button type="button" className="btn" data-testid="card-rule-fix" onClick={give.onFix}>取消这处的核对口径</button></div>}
          {give.checked && <RuleBox state={give.state} scope={give.scope} onScope={give.onScope} inProject={give.inProject} testId="room-card-rule-box" collapsed />}
        </div>
      )}
      <div className="cf-room-actions">
        {deleteHint}
        {kind === 'adjust' && restoreBoundary}
        {show.carried
          ? <CardAction kind="undo" label="取消沿用" testId="room-card-uncarry" onClick={onUncarry} />
          : <CardAction kind="resolved" label={show.confirmed ? '已确认，再点取消' : '确认这个房间'}
              tooltip={!show.confirmed && !canConfirm ? '先选择类别才能确认' : undefined}
              pressed={show.confirmed} disabled={!show.confirmed && !canConfirm} testId="room-card-confirm" onClick={() => onToggle(name)} />}
        {roomActions}
      </div>
    </CardShell>
  )
}

export interface DoorGiveRule {
  error?: string
  onFix?: () => void
  eligible: boolean
  checked: boolean
  scope: RuleScope | ''
  state: PreviewState | undefined
  inProject?: boolean
  onToggle: (checked: boolean, sides?: [string, string], opens?: string) => void
  onScope: (s: RuleScope) => void
}

export function DoorCard({ door, show, viewTitle, labelOf, anchor, size, flash, give, onCancelRule, onClose, onCommit, onCancel, input, onInput }: {
  input?: { sides: [string, string]; open: string }; onInput?: (input: { sides: [string, string]; open: string }) => void
  door: LayoutDoor; show: DoorShow; viewTitle: string
  /** 房间 object_id（或 室外 / 柜体）→ 选项文字 */
  labelOf: (id: string | null) => string
  anchor: [number, number]; size: { w: number; h: number }; flash: boolean
  give?: DoorGiveRule | null
  onCancelRule?: () => void
  onClose: () => void
  /** 提交这扇门的两侧与开向（已确认的门改选项即重新提交） */
  onCommit: (sides: [string, string], opensTo: string | undefined) => void
  onCancel: () => void
}) {
  const [a, setA] = useState(input?.sides[0] ?? show.sides[0] ?? '')
  const [b, setB] = useState(input?.sides[1] ?? show.sides[1] ?? '')
  const [open, setOpen] = useState(input?.open ?? show.opens_to ?? '')
  const title = `${viewTitle} · 门`
  const viewer = useViewer()
  const doorBy = door.confirmed_by && (show.confirmed || show.rule) ? <p className="small by-tag" data-testid="door-card-confirmed-by">{whoText(door.confirmed_by, viewer?.username)} 确认</p> : null
  if (!door.editable) {
    return (
      <CardShell title={title} anchor={anchor} size={size} flash={flash} label="门的两侧" testId="door-card" onClose={onClose}>
        {door.depends_rules.length > 0 && <div className="cf-f"><span>依赖这一项的规则</span><span className="cf-v" data-testid="door-card-rules">{door.depends_rules.join('、')}</span></div>}
        <p className="small cf-ro" data-testid="door-card-readonly">{door.not_editable_reason || UNEDITABLE_FALLBACK}</p>
      </CardShell>
    )
  }
  const cands = [...(door.side_candidates ?? [])]
  for (const cur of [a, b]) if (cur && !cands.includes(cur)) cands.push(cur)
  const sameSide = !!a && a === b && a !== '阳台/平台'
  const ready = !!a && !!b && !sameSide
  const validOpen = (na: string, nb: string, no: string) => (no && (no === na || no === nb) ? no : undefined)
  const commitIfConfirmed = (na: string, nb: string, no: string) => {
    if ((show.confirmed || give?.checked) && na && nb && (na !== nb || na === '阳台/平台')) onCommit([na, nb], validOpen(na, nb, no))
  }
  const sideSelect = (v: string, set: (x: string) => void, which: 'a' | 'b') => (
    <select className="input" data-testid={`door-card-side-${which}`} value={v} onChange={e => {
      const nv = e.target.value
      set(nv)
      const no = open && open !== nv && open !== (which === 'a' ? b : a) ? '' : open
      if (no !== open) setOpen(no)
      onInput?.({ sides: which === 'a' ? [nv, b] : [a, nv], open: no })
      commitIfConfirmed(which === 'a' ? nv : a, which === 'b' ? nv : b, no)
    }}>
      {!v && <option value="">请选择房间</option>}
      {cands.map(c => <option key={c} value={c}>{labelOf(c)}</option>)}
    </select>
  )
  return (
    <CardShell title={title} anchor={anchor} size={size} flash={flash} label="门的两侧" testId="door-card" onClose={onClose}>
      <div className="cf-f"><span>这扇门连接</span>
        <div className="cf-pair">{sideSelect(a, setA, 'a')}<span className="muted" aria-hidden="true">↔</span>{sideSelect(b, setB, 'b')}</div>
      </div>
      {sameSide && <p className="small" style={{ color: 'var(--c-fail)' }} data-testid="door-card-same">两侧不能是同一个房间。</p>}
      {give?.eligible && (
        <div className="rl-give cf-give" data-testid="door-card-give">
          <label className="rl-check">
            <input type="checkbox" data-testid="door-card-give-check" checked={give.checked} disabled={!give.checked && !ready}
              onChange={e => give.onToggle(e.target.checked, ready ? [a, b] : undefined, validOpen(a, b, open))} />
            <span>记为核对口径：本项目里同类门也按此判定</span>
          </label>
          {give.error && <div role="alert" data-testid="card-rule-error">{give.error}<button type="button" className="btn" data-testid="card-rule-fix" onClick={give.onFix}>取消这处的核对口径</button></div>}
          {give.checked && <RuleBox state={give.state} scope={give.scope} onScope={give.onScope} inProject={give.inProject} testId="door-card-rule-box" collapsed />}
        </div>
      )}
      <label className="cf-f">开向
        <select className="input" data-testid="door-card-opens" value={open} onChange={e => { setOpen(e.target.value); onInput?.({ sides: [a, b], open: e.target.value }); commitIfConfirmed(a, b, e.target.value) }}>
          <option value="">不指定（按原识别）</option>
          {Array.from(new Set([a, b].filter(Boolean))).map(c => <option key={c} value={c}>{labelOf(c)}</option>)}
        </select>
      </label>
      {door.depends_rules.length > 0 && <div className="cf-f"><span>依赖这一项的规则</span><span className="cf-v" data-testid="door-card-rules">{door.depends_rules.join('、')}</span></div>}
      {doorBy}
      {show.rule && <p className="small cf-rule" data-testid="door-card-rule">{show.rule.saved ? '项目里已有这条核对口径，' : ''}提交后按口径判定；你也可以直接修改两侧，改后按你的选择。</p>}
      {show.rule?.saved && onCancelRule && (
        <button type="button" className="btn cf-btn" data-testid="door-card-rule-cancel" onClick={() => {
          onCancelRule()
          setA(door.recognized_sides?.[0] ?? '')
          setB(door.recognized_sides?.[1] ?? '')
          setOpen(door.recognized_opens_to ?? '')
        }}>取消按口径（按原识别）</button>
      )}
      {show.carried && door.carried_from != null && <p className="small cf-carried" data-testid="door-card-carried">沿用第 {door.carried_from} 版你的确认</p>}
      <div className="cf-room-actions">
        {show.carried
          ? <CardAction kind="undo" label="取消沿用" testId="door-card-uncarry" onClick={onCancel} />
          : <CardAction kind="resolved" label={show.confirmed ? '已确认，再点取消' : '确认门的两侧'}
              pressed={show.confirmed} disabled={!show.confirmed && !ready} testId="door-card-confirm"
              onClick={() => { if (show.confirmed) onCancel(); else if (ready) onCommit([a, b], validOpen(a, b, open)) }} />}
      </div>
    </CardShell>
  )
}
