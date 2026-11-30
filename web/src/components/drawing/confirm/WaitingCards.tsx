// 等待页（画板 Ⓐ）的两张卡片："检查条件"与识别完成后的"请先确认功能格局"。数字与文字都取自接口（premise、info_used、confirm），前端不推算。
import type { DrawingConfirm, DrawingTask } from '../../../types'

/** 检查条件：上传前提 + 建筑高度（带来源小标签；来源文字原样取自 info_used 的 *_source） */
export function ConditionCard({ task }: { task: DrawingTask }) {
  const p = task.premise
  const u = task.info_used
  const h = u?.building_height_m ?? p.building_height_m ?? null
  const src = u?.building_height_source || (p.building_height_m != null ? '用户提供' : '')
  return (
    <div className="wt-card" data-testid="check-conditions">
      <strong className="wt-h">检查条件</strong>
      <div className="wt-cond">
        {h != null && <span data-testid="cond-height">建筑高度 {h} m{src && <span className="wt-src" data-testid="cond-height-src">{src}</span>}</span>}
        <span data-testid="cond-building">{p.building_type || '住宅'} · {p.project} · {p.urban ? '城镇住宅' : '非城镇住宅'}</span>
        <span data-testid="cond-stair">楼梯类型：{p.stair_type === '套内' || p.stair_type === '公共' ? `${p.stair_type}楼梯` : '不确定'}</span>
        <span data-testid="cond-ai">AI 辅助识别：{task.plan_ai ? '开启' : '关闭'}</span>
      </div>
    </div>
  )
}

const TAGS: { k: 'rooms_guess' | 'rooms_ai' | 'rooms_unknown'; label: string; cls: string }[] = [
  { k: 'rooms_guess', label: '推测', cls: 'guess' }, { k: 'rooms_ai', label: 'AI 推测', cls: 'ai' }, { k: 'rooms_unknown', label: '未识别', cls: 'unknown' },
]

/** 识别完成，请先确认功能格局：识别出的平面（图名）、各平面房间数与推测 / AI 推测 / 未识别 / 门的两侧不确定数量 */
export function ReadyCard({ confirm, busy, error, onConfirm, onSkip }: {
  confirm: DrawingConfirm; busy: boolean; error: string; onConfirm: () => void; onSkip: () => void
}) {
  const views = confirm.by_view
  return (
    <div className="wt-card wt-ready" data-testid="confirm-ready">
      <strong className="wt-ready-h">识别完成，请先确认功能格局</strong>
      <ul className="wt-list">
        <li data-testid="ready-views">识别出 {views.length} 张平面：{views.map(v => v.title).join('、')}</li>
        {views.map(v => (
          <li key={v.view_id} data-testid="ready-view" data-view={v.view_id}>
            {v.title}：房间 {v.rooms_total} 个
            {TAGS.map(t => v[t.k] > 0 && <span key={t.k} className={`wt-tag ${t.cls}`} data-testid={`ready-${t.k}`}>{t.label} {v[t.k]}</span>)}
            {v.doors_uncertain > 0 && <span data-testid="ready-doors">；门的两侧不确定 {v.doors_uncertain} 处</span>}
          </li>
        ))}
        {confirm.carried && (confirm.carried.rooms > 0 || confirm.carried.doors > 0 || !!confirm.carried.polygons) && (
          <li data-testid="ready-carried">已沿用第 {confirm.carried.from_revision} 版你的确认：房间 {confirm.carried.rooms} 个、门 {confirm.carried.doors} 扇{!!confirm.carried.polygons && `；你的边界修改 ${confirm.carried.polygons} 处`}</li>
        )}
        {!!confirm.carried?.polygons_dropped && (
          <li data-testid="ready-carried-dropped">第 {confirm.carried.from_revision} 版有 {confirm.carried.polygons_dropped} 处边界修改在这一版对不上，没有沿用（进入确认页可看原因）</li>
        )}
      </ul>
      {error && <div className="a-error" role="alert" data-testid="ready-error">{error}</div>}
      <div className="wt-btns">
        <button type="button" className="btn pri wt-b" data-testid="ready-confirm" disabled={busy} onClick={onConfirm}>确认功能格局</button>
        <button type="button" className="btn btn-secondary wt-b" data-testid="ready-skip" disabled={busy} onClick={onSkip}>跳过确认，直接检查</button>
      </div>
    </div>
  )
}
