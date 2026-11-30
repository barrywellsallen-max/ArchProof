// 图名下拉："跳到这张平面"（整套图一块画布，选中后画布缩放到该视图）。任务 ③ 的结果页在它旁边放版本按钮，样式相同。
import type { CanvasView } from '../../../types'

export function ViewSelect({ views, onJump }: { views: CanvasView[]; onJump: (viewId: string) => void }) {
  if (views.length === 0) return null
  return (
    <label className="vsel">
      <span className="sr-only">跳到这张平面</span>
      <select className="vsel-input" data-testid="view-select" aria-label="跳到这张平面" value="" onChange={e => { if (e.target.value) onJump(e.target.value) }}>
        <option value="">跳到这张平面 ▾</option>
        {views.map(v => <option key={v.view_id} value={v.view_id}>{v.title}</option>)}
      </select>
    </label>
  )
}
