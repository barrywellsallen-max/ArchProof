import { useVisibleEffect } from './Retained'
// 定位图：检查项的局部图缩略图（滚动到可见才加载）+ 点击打开的大图（缩放、平移、局部 / 全图定位切换）。
// 图片是后端按需生成的 SVG（需登录）：用 fetch 取回后以 blob 交给 <img> 显示，不把 SVG 内容插入页面 DOM；
// 同一张图只请求一次（按地址缓存，失败也缓存，可点"重试"重新请求）。缩放与平移自己实现，不引入第三方库。
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import type { DrawingFigure } from '../../types'


type Loaded = { src: string } | { error: string }
const cache = new Map<string, Promise<Loaded>>()

function loadFigure(url: string): Promise<Loaded> {
  let p = cache.get(url)
  if (!p) {
    p = fetch(url, { credentials: 'same-origin' }).then(async (r): Promise<Loaded> => {
      if (!r.ok) {
        let detail = ''
        try { detail = String((await r.json()).detail ?? '') } catch { /* 非 JSON */ }
        return { error: detail }
      }
      return { src: URL.createObjectURL(new Blob([await r.blob()], { type: 'image/svg+xml' })) }
    }).catch((): Loaded => ({ error: '' }))
    cache.set(url, p)
  }
  return p
}

type FigState = { status: 'idle' | 'loading' | 'ok' | 'error'; src?: string; detail?: string }

/** enabled 为 true 时才请求；同一个地址全页面只请求一次 */
function useFigure(url: string, enabled: boolean): [FigState, () => void] {
  const [st, setSt] = useState<FigState>({ status: 'idle' })
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!enabled) return
    let alive = true
    setSt({ status: 'loading' })
    loadFigure(url).then(r => {
      if (!alive) return
      setSt('src' in r ? { status: 'ok', src: r.src } : { status: 'error', detail: r.error })
    })
    return () => { alive = false }
  }, [url, enabled, tick])
  const retry = useCallback(() => { cache.delete(url); setTick(t => t + 1) }, [url])
  return [st, retry]
}

function useInView<T extends Element>(): [React.RefObject<T | null>, boolean] {
  const ref = useRef<T | null>(null)
  const [seen, setSeen] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el || seen) return
    if (typeof IntersectionObserver === 'undefined') { setSeen(true); return }
    const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { setSeen(true); io.disconnect() } }, { rootMargin: '200px' })
    io.observe(el)
    return () => io.disconnect()
  }, [seen])
  return [ref, seen]
}

/* ---------- 大图查看器 ---------- */
type Open = (figs: DrawingFigure[], kind?: DrawingFigure['kind']) => void
const ViewerCtx = createContext<Open>(() => {})

export function FigureViewerProvider({ children }: { children: ReactNode }) {
  const [v, setV] = useState<{ figs: DrawingFigure[]; kind: DrawingFigure['kind'] } | null>(null)
  const open = useCallback<Open>((figs, kind = 'detail') => setV({ figs, kind }), [])
  return (
    <ViewerCtx.Provider value={open}>
      {children}
      {v && createPortal(<Viewer figs={v.figs} start={v.kind} onClose={() => setV(null)} />, document.body)}
    </ViewerCtx.Provider>
  )
}

const MAX_SCALE = 16
const clamp = (n: number, a: number, b: number) => Math.max(a, Math.min(b, n))
interface View { s: number; x: number; y: number }

function Viewer({ figs, start, onClose }: { figs: DrawingFigure[]; start: DrawingFigure['kind']; onClose: () => void }) {
  const [kind, setKind] = useState(start)
  const fig = figs.find(f => f.kind === kind) ?? figs[0]
  const [st, retry] = useFigure(fig.url, true)
  const [view, setView] = useState<View>({ s: 1, x: 0, y: 0 })
  const stage = useRef<HTMLDivElement>(null)
  const pts = useRef(new Map<number, { x: number; y: number }>())
  const prev = useRef<{ dist: number; mx: number; my: number } | null>(null)
  const [dragging, setDragging] = useState(false)

  useEffect(() => { setView({ s: 1, x: 0, y: 0 }) }, [kind])

  /** 以舞台中心为原点的坐标 (px, py) 为不动点缩放；平移限制在图片边缘不离开舞台 */
  const zoomAt = useCallback((factor: number, px: number, py: number, dx = 0, dy = 0) => {
    setView(v => {
      const r = stage.current?.getBoundingClientRect()
      const s2 = clamp(v.s * factor, 1, MAX_SCALE)
      const k = s2 / v.s
      const limX = ((r?.width ?? 0) * (s2 - 1)) / 2
      const limY = ((r?.height ?? 0) * (s2 - 1)) / 2
      return { s: s2, x: clamp(px - (px - v.x) * k + dx, -limX, limX), y: clamp(py - (py - v.y) * k + dy, -limY, limY) }
    })
  }, [])
  const rel = (cx: number, cy: number) => {
    const r = stage.current!.getBoundingClientRect()
    return { x: cx - r.left - r.width / 2, y: cy - r.top - r.height / 2 }
  }

  useVisibleEffect(() => {
    const el = stage.current
    if (!el) return
    const wheel = (e: WheelEvent) => {
      e.preventDefault()
      const p = rel(e.clientX, e.clientY)
      zoomAt(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), p.x, p.y)
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [zoomAt])

  useVisibleEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
      else if (e.key === '+' || e.key === '=') zoomAt(1.5, 0, 0)
      else if (e.key === '-') zoomAt(1 / 1.5, 0, 0)
      else if (e.key === '0') setView({ s: 1, x: 0, y: 0 })
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [onClose, zoomAt])

  const snapshot = () => {
    const a = [...pts.current.values()]
    if (a.length < 2) return null
    return { dist: Math.hypot(a[0].x - a[1].x, a[0].y - a[1].y) || 1, mx: (a[0].x + a[1].x) / 2, my: (a[0].y + a[1].y) / 2 }
  }
  const down = (e: React.PointerEvent) => {
    pts.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    try { stage.current?.setPointerCapture(e.pointerId) } catch { /* 合成事件没有可捕获的指针 */ }
    prev.current = snapshot()
    setDragging(true)
  }
  const move = (e: React.PointerEvent) => {
    const p = pts.current.get(e.pointerId)
    if (!p) return
    const nx = e.clientX, ny = e.clientY
    if (pts.current.size >= 2) {       // 双指：缩放（以两指中点为不动点）并随中点平移
      pts.current.set(e.pointerId, { x: nx, y: ny })
      const cur = snapshot()!
      const before = prev.current ?? cur
      const c = rel(cur.mx, cur.my)
      zoomAt(cur.dist / before.dist, c.x, c.y, cur.mx - before.mx, cur.my - before.my)
      prev.current = cur
    } else {                           // 单指 / 鼠标：平移
      const dx = nx - p.x, dy = ny - p.y
      pts.current.set(e.pointerId, { x: nx, y: ny })
      setView(v => {
        const r = stage.current?.getBoundingClientRect()
        const limX = ((r?.width ?? 0) * (v.s - 1)) / 2, limY = ((r?.height ?? 0) * (v.s - 1)) / 2
        return { ...v, x: clamp(v.x + dx, -limX, limX), y: clamp(v.y + dy, -limY, limY) }
      })
    }
  }
  const up = (e: React.PointerEvent) => {
    pts.current.delete(e.pointerId)
    prev.current = snapshot()
    if (pts.current.size === 0) setDragging(false)
  }
  const dbl = (e: React.MouseEvent) => {
    if (view.s > 1) { setView({ s: 1, x: 0, y: 0 }); return }
    const p = rel(e.clientX, e.clientY)
    zoomAt(3, p.x, p.y)
  }

  const kinds = (['detail', 'table', 'sheet'] as const).filter(k => figs.some(f => f.kind === k))
  return (
    <div className="fig-viewer" role="dialog" aria-label="定位图" data-testid="fig-viewer" data-kind={fig.kind}>
      <div className="fv-bar">
        <span className="fv-title" data-testid="fig-viewer-title" title={fig.title}>{fig.title}</span>
        {kinds.length > 1 && (
          <div className="seg-tabs fv-kinds" role="tablist" aria-label="定位图类型">
            {kinds.map(k => (
              <button key={k} className={'seg-tab' + (k === kind ? ' on' : '')} role="tab" aria-selected={k === kind} data-testid={`fig-kind-${k}`}
                onClick={() => setKind(k)}>{k === 'detail' ? '局部' : k === 'table' ? '门窗表' : '全图定位'}</button>
            ))}
          </div>
        )}
        <div className="fv-zoom">
          <button className="btn btn-secondary btn-icon" aria-label="缩小" data-testid="fig-zoom-out" onClick={() => zoomAt(1 / 1.5, 0, 0)}>−</button>
          <button className="btn btn-secondary fv-reset" aria-label="还原" data-testid="fig-zoom-reset" onClick={() => setView({ s: 1, x: 0, y: 0 })}>
            <span data-testid="fig-scale">{Math.round(view.s * 100)}%</span>
          </button>
          <button className="btn btn-secondary btn-icon" aria-label="放大" data-testid="fig-zoom-in" onClick={() => zoomAt(1.5, 0, 0)}>+</button>
        </div>
        <button className="btn btn-secondary" data-testid="fig-viewer-close" onClick={onClose}>关闭</button>
      </div>
      <div className={'fv-stage' + (dragging ? ' dragging' : '')} ref={stage} data-testid="fig-stage"
        onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onDoubleClick={dbl}>
        {st.status === 'ok' && (
          <div className="fv-pan" data-testid="fig-pan" data-scale={view.s.toFixed(3)} data-x={view.x.toFixed(1)} data-y={view.y.toFixed(1)}
            style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})` }}>
            <img src={st.src} alt={fig.title} draggable={false} data-testid="fig-viewer-img" />
          </div>
        )}
        {(st.status === 'loading' || st.status === 'idle') && <div className="fv-msg" role="status">定位图加载中……</div>}
        {st.status === 'error' && (
          <div className="fv-msg" role="status" data-testid="fig-viewer-failed">定位图暂不可用<button className="btn btn-secondary" onClick={retry}>重试</button></div>
        )}
      </div>
      <div className="fv-hint">滚轮或双指缩放 · 拖动平移 · 双击放大 / 还原 · Esc 关闭</div>
    </div>
  )
}

/* ---------- 缩略图 ---------- */
function Thumb({ figure, all }: { figure: DrawingFigure; all: DrawingFigure[] }) {
  const open = useContext(ViewerCtx)
  const [ref, seen] = useInView<HTMLDivElement>()
  const [st, retry] = useFigure(figure.url, seen)     // 滚动到可见才请求
  return (
    <div className={'fig-thumb ' + st.status} ref={ref} data-testid="figure-thumb" data-figure={figure.figure_id} data-state={st.status}>
      {st.status === 'ok' && (
        <button className="fig-thumb-btn" aria-label={`放大查看：${figure.title}`} title="点击放大" onClick={() => open(all, figure.kind)}>
          <img src={st.src} alt={figure.title} draggable={false} />
          <span className="fig-zoom-hint">点击放大</span>
        </button>
      )}
      {st.status === 'error' && (
        <div className="fig-failed" role="status" data-testid="figure-failed" title={st.detail || undefined}>
          定位图暂不可用<button className="btn btn-ghost" onClick={retry}>重试</button>
        </div>
      )}
      {(st.status === 'idle' || st.status === 'loading') && <span className="fig-loading">{st.status === 'loading' ? '定位图加载中……' : ''}</span>}
    </div>
  )
}

/** 一个检查项的定位图：有图显示局部图缩略图（文字位置保留在图下方，由调用处给出）；没有图时只显示接口给的原因文字，不留空白图框。 */
export function ObjectFigure({ figures, error }: { figures?: DrawingFigure[]; error?: string }) {
  if (!figures) return null
  if (figures.length === 0) return error ? <div className="figure-none" data-testid="figure-none">{error}</div> : null
  const detail = figures.find(f => f.kind === 'detail') ?? figures[0]
  return <Thumb figure={detail} all={figures} />
}
