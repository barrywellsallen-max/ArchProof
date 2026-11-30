// 结果页（阶段 3 任务 ③，画板 Ⓓ）的纯函数：批注页坐标 ↔ 整套图世界坐标、功能格局层的房间显示、类别色键。
// 只做换算与显示，不推算面积、数量或结论（功能分区的数量与面积由接口 /layout 的 zones 给出）。
import type { AnnotationMark, AnnotationMember, AnnotationPage, Box4, DrawingAnnotations, LayoutRoom } from '../../../types'
import type { CvRoom, CvState } from '../canvas/PlanCanvas'
import { whoText } from '../../../collab'

/** 有世界坐标的批注页（后端 page_payload 的 box / scale；旧后端没有时整页不能放到整套图画布上） */
export type PlacedPage = AnnotationPage & { box: Box4; scale: number }
export const isPlaced = (p: AnnotationPage): p is PlacedPage => Array.isArray(p.box) && p.box.length === 4 && typeof p.scale === 'number' && p.scale > 0
export const placedPages = (d: DrawingAnnotations | null): PlacedPage[] => (d ? d.pages.filter(isPlaced) : [])

type Pt = { x: number; y: number; cx: number; cy: number }

/** 批注框（右上角 + 中心，页面坐标）→ 世界坐标范围 [x0, y0, x1, y1]（Y 向上） */
export function markWorldBox(pg: PlacedPage, m: Pt): Box4 {
  const l = 2 * m.cx - m.x, r = m.x, t = m.y, b = 2 * m.cy - m.y
  const wx = (px: number) => pg.box[0] + px / pg.scale
  const wy = (py: number) => pg.box[3] - py / pg.scale
  return [wx(l), wy(b), wx(r), wy(t)]
}

/** 在哪一页：编号（合成批注中的某一处也算）→ 页与批注、那一处 */
export function locate(pages: PlacedPage[], code: string): { page: PlacedPage; mark: AnnotationMark; member?: AnnotationMember } | null {
  if (!code) return null
  for (const page of pages) {
    for (const mark of page.marks) {
      if (mark.code === code) return { page, mark }
      const member = mark.members?.find(x => x.code === code)
      if (member) return { page, mark, member }
    }
  }
  return null
}

/** 所有页的外包（世界坐标），没有页时 null */
export function pagesExtent(pages: PlacedPage[]): Box4 | null {
  if (!pages.length) return null
  return [Math.min(...pages.map(p => p.box[0])), Math.min(...pages.map(p => p.box[1])), Math.max(...pages.map(p => p.box[2])), Math.max(...pages.map(p => p.box[3]))]
}

/* ---------- 功能格局层 ---------- */
/** 类别 → 底色键（styles.css 的 .catc-*）；平面模型里"起居室"与"起居室/客厅"同类，前室几种叫法同色 */
const CAT_KEY: Record<string, string> = {
  卧室: 'bed', '起居室/客厅': 'liv', 起居室: 'liv', 餐厅: 'din', 厨房: 'kit', 卫生间: 'bath', 阳台: 'bal', 楼梯间: 'stair', 电梯井: 'elev',
  电梯前室: 'ante', 前室: 'ante', 合用前室: 'ante', 消防电梯前室: 'ante', 公共走道: 'corr', 套内过道: 'hall', 储物间: 'store', 衣帽间: 'cloak',
  '设备/管井': 'shaft', '庭院/室外': 'yard', 其他: 'other',
}
export const catKey = (c: string | null | undefined): string | undefined => (c ? (CAT_KEY[c] ?? 'other') : undefined)
export const sameCategory = (a: string | null | undefined, b: string | null | undefined) => !!a && !!b && (CAT_KEY[a] ?? a) === (CAT_KEY[b] ?? b)

const STATE: Record<string, CvState> = { 确定: 'sure', 推测: 'guess', 'AI 推测': 'ai', 未识别: 'unknown', 你已确认: 'confirmed' }
const TAG: Record<CvState, string> = { sure: '', guess: '（推测）', ai: '（AI 推测）', unknown: '未识别', confirmed: '' }

/** 房间 → 画布上的显示：类别着色，名称与面积取接口（"你已确认"的名称后加 ✓，推测的用虚线由状态类控制） */
/** me：当前登录人的用户名（共享项目里 confirmed_by 写的是用户名，自己显示成"你"） */
export function resultRoom(r: LayoutRoom, hi: { viewId: string; category: string } | null, me?: string | null): CvRoom {
  const st = STATE[r.state] ?? 'sure'
  const nm = r.name || (st === 'unknown' ? '' : r.category) || ''
  const inView = !!hi && hi.viewId === r.view_id
  const match = inView && sameCategory(r.category, hi!.category)
  return {
    id: r.object_id, outline: r.outline, state: st, name: (nm || '？') + (st === 'confirmed' ? (r.check_rule ? ' ✓ 按口径' : ' ✓') : ''), area: r.area_m2 == null ? '' : r.area_m2.toFixed(2),
    tag: r.confirmed_by && st === 'confirmed' ? `${whoText(r.confirmed_by, me)} ${r.check_rule ? '给出' : '确认'}` : TAG[st],
    aria: `${r.unit ? r.unit + ' ' : ''}${nm || '无名称房间'} ${r.state}${r.confirmed_by && st === 'confirmed' ? `（${whoText(r.confirmed_by, me)} ${r.check_rule ? '给出口径' : '确认'}）` : ''}`, catKey: catKey(r.category),
    hi: match, dim: inView && !match,
  }
}
