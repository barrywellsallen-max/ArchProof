// 批注编号标签的避让（前端打磨第二轮 P6）：在页面坐标中为每个批注放置编号标签，标签之间不重叠。
// 标签字号按屏幕像素固定（随缩放换算到页面坐标），所以放大后标签之间的空隙变大，能放下的完整编号更多。
// 做法（贪心，按档位优先：问题 → 建议 → 需核对，再按从上到下）：
//   1. 位置几乎相同的批注（如同一张层高表上的多条层高）合成一组，只放一个标签"首条编号 等 N 处"，悬停显示全部编号；
//   2. 依次尝试批注框四角外侧；都被占用时沿上、下、左右逐级外移并画引出线；
//   3. 仍放不下时只显示编号的末段（去掉规则号，如 R4-02-1 → 02-1）；再放不下改为小圆点，悬停显示完整编号、点击弹出浮窗。
// 被选中的批注总是显示完整编号（画在最上层），浮窗不受影响。
// 前端打磨第三轮 Q4：后端已把同一编号组中相距很近的多处合成一个批注（label = "R1-01 共 29 处"），标签文字取 label；
// 末段写法为"01·29处"。

export interface LabelMark { code: string; status: string; x: number; y: number; cx: number; cy: number; label?: string; count?: number }
export interface PlacedLabel {
  code: string
  /** 同组（位置几乎相同）的全部编号，第一个是标签代表 */
  codes: string[]
  mode: 'full' | 'short' | 'dot'
  text: string
  /** 标签矩形（页面坐标）：左上角与宽高；文字基线 = y + h * 0.82 */
  x: number; y: number; w: number; h: number
  /** 引出线：从标签到批注框右上角 */
  lead?: [number, number, number, number]
}

const ORDER: Record<string, number> = { 问题: 0, 建议: 1, 需核对: 2 }

/** 估算文字宽度（页面坐标）：中文按 1 个字号、其他按 0.62 个字号 */
export function textWidth(s: string, fs: number) {
  let w = 0
  for (const ch of s) w += /[　-鿿＀-￯]/.test(ch) ? fs : fs * 0.62
  return w + fs * 0.3
}

export function shortCode(code: string) {
  const i = code.indexOf('-')
  return i > 0 ? code.slice(i + 1) : code
}

/** 批注框范围：接口给右上角 (x, y) 与中心 (cx, cy) */
export function boxOf(m: { x: number; y: number; cx: number; cy: number }) {
  return { l: 2 * m.cx - m.x, r: m.x, t: m.y, b: 2 * m.cy - m.y }
}

type Rect = { x: number; y: number; w: number; h: number }
const hit = (a: Rect, b: Rect, pad: number) => a.x < b.x + b.w + pad && b.x < a.x + a.w + pad && a.y < b.y + b.h + pad && b.y < a.y + a.h + pad

/**
 * marks：当前显示的批注；fs：标签字号（页面坐标）；W、H：页面尺寸；suffix：编号后附加的文字（如"新增"）。
 * 返回每个批注编号 → 标签（同组成员都指向同一个标签对象）。
 */
export function layoutLabels(marks: LabelMark[], fs: number, W: number, H: number, suffix: (code: string) => string = () => ''): Map<string, PlacedLabel> {
  const out = new Map<string, PlacedLabel>()
  // 1. 位置几乎相同的批注合成一组
  const near = fs * 0.8
  const sorted = [...marks].sort((a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9) || a.y - b.y || a.x - b.x || a.code.localeCompare(b.code, 'zh-CN', { numeric: true }))
  const groups: LabelMark[][] = []
  for (const m of sorted) {
    const g = groups.find(gr => Math.abs(gr[0].x - m.x) < near && Math.abs(gr[0].y - m.y) < near && Math.abs(gr[0].cx - m.cx) < near && Math.abs(gr[0].cy - m.cy) < near)
    if (g) g.push(m)
    else groups.push([m])
  }
  const h = fs * 1.15
  const placed: Rect[] = []
  const inPage = (r: Rect) => r.x >= 0 && r.y >= 0 && r.x + r.w <= W && r.y + r.h <= H
  const free = (r: Rect) => inPage(r) && !placed.some(p => hit(p, r, fs * 0.08))
  for (const g of groups) {
    const lead = g[0]
    const b = boxOf(lead)
    const codes = g.map(m => m.code)
    const full = (lead.label || lead.code) + suffix(lead.code) + (g.length > 1 ? ` 等${g.length}处` : '')
    const short = shortCode(lead.code) + (lead.count ? `·${lead.count}处` : '') + (g.length > 1 ? `+${g.length - 1}` : '')
    const tryText = (text: string, withLead: boolean): PlacedLabel | null => {
      const w = textWidth(text, fs)
      const corners: Rect[] = [
        { x: b.r + 2, y: b.t - h, w, h },           // 右上（原默认位置）
        { x: b.l - 2 - w, y: b.t - h, w, h },       // 左上
        { x: b.r + 2, y: b.b, w, h },               // 右下
        { x: b.l - 2 - w, y: b.b, w, h },           // 左下
        { x: b.r + 2, y: b.t, w, h },               // 右侧贴上沿
      ]
      for (const r of corners) if (free(r)) return { code: lead.code, codes, mode: 'full', text, ...r }
      if (!withLead) return null
      for (let k = 1; k <= 6; k++) {
        const sy = k * (h + fs * 0.25), sx = k * fs * 1.6
        const ring: Rect[] = [
          { x: b.r + 2, y: b.t - h - sy, w, h }, { x: b.r + 2 + sx, y: b.t - h, w, h }, { x: b.l - 2 - w, y: b.t - h - sy, w, h },
          { x: b.r + 2, y: b.b + sy, w, h }, { x: b.l - 2 - w - sx, y: b.t - h, w, h }, { x: b.r + 2 + sx, y: b.t - h - sy, w, h },
          { x: b.l - 2 - w, y: b.b + sy, w, h }, { x: b.r + 2 + sx, y: b.b + sy, w, h },
        ]
        for (const r of ring) {
          if (!free(r)) continue
          const ax = r.x + r.w < b.r ? r.x + r.w : r.x > b.r ? r.x : b.r
          const ay = r.y + r.h < b.t ? r.y + r.h : r.y > b.t ? r.y : r.y + r.h / 2
          return { code: lead.code, codes, mode: 'full', text, ...r, lead: [ax, ay, b.r, b.t] }
        }
      }
      return null
    }
    let lab = tryText(full, true)
    if (!lab) { lab = tryText(short, false); if (lab) lab.mode = 'short' }
    if (!lab) lab = { code: lead.code, codes, mode: 'dot', text: '', x: b.r - fs * 0.35, y: b.t - fs * 0.35, w: fs * 0.7, h: fs * 0.7 }
    else placed.push(lab)
    for (const c of codes) out.set(c, lab)
  }
  return out
}
