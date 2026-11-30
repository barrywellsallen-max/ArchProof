import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

export interface LightboxOpts { badge?: string; note?: string }
const Ctx = createContext<(url: string, caption?: string, opts?: LightboxOpts) => void>(() => {})
export const useLightbox = () => useContext(Ctx)

/** 点击图片放大查看；再点一次切换"适应宽度 / 原始大小"，Esc 或点背景关闭。 */
export function LightboxProvider({ children }: { children: ReactNode }) {
  const [img, setImg] = useState<{ url: string; caption?: string; opts?: LightboxOpts } | null>(null)
  const [full, setFull] = useState(false)
  const open = useCallback((url: string, caption?: string, opts?: LightboxOpts) => { setFull(false); setImg({ url, caption, opts }) }, [])

  useEffect(() => {
    if (!img) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setImg(null) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [img])

  return (
    <Ctx.Provider value={open}>
      {children}
      {img && createPortal(
        <div className={'lightbox' + (full ? ' full' : '')} role="dialog" aria-label="放大查看" data-testid="lightbox"
          onClick={e => { if (e.target === e.currentTarget) setImg(null) }}>
          <span className="hint">{img.caption ? img.caption + ' · ' : ''}点击图片切换{full ? '适应宽度' : '原始大小'}</span>
          <button className="btn btn-secondary close" onClick={() => setImg(null)}>关闭</button>
          <div className="lb-frame">
            <img src={img.url} alt={img.caption ?? '放大查看'} onClick={() => setFull(f => !f)} />
            {img.opts?.badge && <span className="plate-badge lb-badge" data-testid="lightbox-badge">{img.opts.badge}</span>}
          </div>
          {img.opts?.note && <div className="lb-note" data-testid="lightbox-note">{img.opts.note}</div>}
        </div>, document.body)}
    </Ctx.Provider>
  )
}
