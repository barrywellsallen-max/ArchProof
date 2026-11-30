// 评论标注与画笔标注（阶段 3 任务 ④）的纯函数：画笔抽稀、坐标落在哪个视图、图钉位置与避让、画笔线条的平滑路径。
// 只做几何换算；评论位置对应的检查对象由后端按世界坐标找（drawing_tools.locate），前端不判断。
import type { Box4, CommentAnchor } from '../../../types'

export const MAX_STROKE_POINTS = 500
export const PIN_R = 11                      // 图钉半径（屏幕像素，不随缩放变化）

/** 点数超过上限时均匀抽稀（保留首尾），否则原样返回 */
export function thin(pts: [number, number][], max = MAX_STROKE_POINTS): [number, number][] {
  if (pts.length <= max) return pts
  const out: [number, number][] = []
  for (let i = 0; i < max; i++) out.push(pts[Math.round((i * (pts.length - 1)) / (max - 1))])
  return out
}

/** 世界坐标点落在哪个视图的范围里（都不在返回 null = 画在空白处） */
export function viewIdAt(views: { view_id: string; box: Box4 }[], x: number, y: number): string | null {
  const v = views.find(w => x >= w.box[0] && x <= w.box[2] && y >= w.box[1] && y <= w.box[3])
  return v ? v.view_id : null
}

/** 图钉放的位置：点评论就是那个点；画笔评论放在线的末端 */
export const pinPoint = (a: CommentAnchor): [number, number] => (a.kind === 'stroke' && a.stroke && a.stroke.length ? a.stroke[a.stroke.length - 1] : [a.x, a.y])

/** 屏幕点列 → 平滑路径（相邻点中点之间用二次曲线，屏幕上不显折角） */
export function smoothPath(pts: [number, number][]): string {
  if (pts.length === 0) return ''
  if (pts.length === 1) return `M${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`
  let d = `M${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`
  for (let i = 1; i < pts.length - 1; i++) {
    const mx = (pts[i][0] + pts[i + 1][0]) / 2, my = (pts[i][1] + pts[i + 1][1]) / 2
    d += `Q${pts[i][0].toFixed(1)} ${pts[i][1].toFixed(1)} ${mx.toFixed(1)} ${my.toFixed(1)}`
  }
  const last = pts[pts.length - 1]
  return d + `L${last[0].toFixed(1)} ${last[1].toFixed(1)}`
}

export interface Rect { x: number; y: number; w: number; h: number }
const hit = (a: Rect, b: Rect) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y
const STEP = PIN_R * 2 + 4
const OFFSETS: [number, number][] = [[0, 0], [0, -STEP], [STEP, 0], [-STEP, 0], [0, STEP], [STEP, -STEP], [-STEP, -STEP], [STEP, STEP], [-STEP, STEP], [0, -2 * STEP], [2 * STEP, 0], [-2 * STEP, 0]]

/** 图钉避让（图钉优先让开批注编号，其次让开已摆好的图钉）：按顺序给每个图钉从原位起找第一个不压住批注编号标签的位置，都不行回到原位。
 *  avoid 是批注编号标签的屏幕矩形（由 MarkLayer 的 layoutLabels 结果换算）。 */
export function nudgePins(pins: { id: string; x: number; y: number }[], avoid: Rect[]): Map<string, [number, number]> {
  const placed: Rect[] = []
  const out = new Map<string, [number, number]>()
  for (const p of pins) {
    let chosen: [number, number] = [p.x, p.y]
    for (const [dx, dy] of OFFSETS) {
      const r: Rect = { x: p.x + dx - PIN_R - 2, y: p.y + dy - PIN_R - 2, w: 2 * PIN_R + 4, h: 2 * PIN_R + 4 }
      if (!avoid.some(a => hit(a, r)) && !placed.some(a => hit(a, r))) { chosen = [p.x + dx, p.y + dy]; break }
    }
    placed.push({ x: chosen[0] - PIN_R, y: chosen[1] - PIN_R, w: 2 * PIN_R, h: 2 * PIN_R })
    out.set(p.id, chosen)
  }
  return out
}
