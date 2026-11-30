// 整套图画布的视口数学（纯函数，无 React）。世界坐标 mm、Y 向上；画布范围左上角 = (box[0], box[3])。
// 世界坐标 → 屏幕：sx = ox + (x - box[0]) * k，sy = oy + (box[3] - y) * k（k 为每毫米的屏幕像素数）。
// 分块与 docs/图纸自查接口说明.md 第 12.2 节一致：第 z 级每块是边长 S / 2^z 的正方形（S = 画布长边），x 自左向右、y 自上向下计数。
import type { Box4 } from '../../../types'

export interface Viewport { k: number; ox: number; oy: number }

export const MIN_PAD = 24

export function toScreen(vp: Viewport, box: Box4, x: number, y: number): [number, number] {
  return [vp.ox + (x - box[0]) * vp.k, vp.oy + (box[3] - y) * vp.k]
}

export function toWorld(vp: Viewport, box: Box4, sx: number, sy: number): [number, number] {
  return [box[0] + (sx - vp.ox) / vp.k, box[3] - (sy - vp.oy) / vp.k]
}

/** 把 target（世界坐标范围）放进 w × h 的视口并居中 */
export function fitBox(box: Box4, target: Box4, w: number, h: number, pad = MIN_PAD): Viewport {
  const tw = Math.max(target[2] - target[0], 1)
  const th = Math.max(target[3] - target[1], 1)
  const k = Math.max(1e-6, Math.min((w - 2 * pad) / tw, (h - 2 * pad) / th))
  const cx = (target[0] + target[2]) / 2
  const cy = (target[1] + target[3]) / 2
  return { k, ox: w / 2 - (cx - box[0]) * k, oy: h / 2 - (box[3] - cy) * k }
}

/** 以屏幕点 (px, py) 为中心缩放 factor 倍，比例限制在 [kMin, kMax] */
export function zoomAt(vp: Viewport, factor: number, px: number, py: number, kMin: number, kMax: number): Viewport {
  const k = Math.min(kMax, Math.max(kMin, vp.k * factor))
  const f = k / vp.k
  return { k, ox: px - (px - vp.ox) * f, oy: py - (py - vp.oy) * f }
}

export const longSide = (box: Box4) => Math.max(box[2] - box[0], box[3] - box[1], 1)

/** 比例范围：下限为"适合窗口"的一半，上限为最高一级的块放大到 4 倍显示（矢量，放大不糊） */
export function scaleRange(box: Box4, w: number, h: number, maxZoom: number, tilePx: number): { kFit: number; kMin: number; kMax: number } {
  const kFit = fitBox(box, box, w, h).k
  const tileWorldMax = longSide(box) / (1 << maxZoom)
  return { kFit, kMin: kFit * 0.5, kMax: Math.max(kFit * 2, (4 * tilePx) / tileWorldMax) }
}

/** 当前比例用哪一级的块：块在屏幕上不超过原始像素（含设备像素比），在两级之间时取较高一级再缩放显示 */
export function tileLevel(box: Box4, k: number, maxZoom: number, tilePx: number, dpr = 1): number {
  const z = Math.ceil(Math.log2((longSide(box) * k * dpr) / tilePx - 1e-9))
  return Math.max(0, Math.min(maxZoom, z))
}

export interface TileRef { z: number; x: number; y: number; left: number; top: number; size: number }

/** 第 z 级中与视口相交的块及其屏幕矩形 */
export function visibleTiles(box: Box4, vp: Viewport, z: number, w: number, h: number): TileRef[] {
  const tw = longSide(box) / (1 << z)
  const nx = Math.max(1, Math.ceil((box[2] - box[0]) / tw - 1e-9))
  const ny = Math.max(1, Math.ceil((box[3] - box[1]) / tw - 1e-9))
  const size = tw * vp.k
  const x0 = Math.max(0, Math.floor(-vp.ox / size))
  const y0 = Math.max(0, Math.floor(-vp.oy / size))
  const x1 = Math.min(nx - 1, Math.floor((w - vp.ox) / size))
  const y1 = Math.min(ny - 1, Math.floor((h - vp.oy) / size))
  const out: TileRef[] = []
  for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) out.push({ z, x, y, left: vp.ox + x * size, top: vp.oy + y * size, size })
  return out
}

/** 滑条（对数）：0–100 ↔ [kMin, kMax] */
export const kToSlider = (k: number, kMin: number, kMax: number) => (100 * Math.log(k / kMin)) / Math.log(kMax / kMin)
export const sliderToK = (v: number, kMin: number, kMax: number) => kMin * Math.pow(kMax / kMin, v / 100)

export const bboxOf = (pts: [number, number][]): Box4 => {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  for (const [x, y] of pts) { if (x < x0) x0 = x; if (y < y0) y0 = y; if (x > x1) x1 = x; if (y > y1) y1 = y }
  return [x0, y0, x1, y1]
}
