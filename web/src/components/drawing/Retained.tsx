// 保留 DOM 与后台工作；仅暂停明确依赖可见性的交互副作用。
import { createContext, useContext, useEffect, useLayoutEffect, useState, type DependencyList, type EffectCallback, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'

export const RetainedActive = createContext(true)
export function useVisibleEffect(effect: EffectCallback, deps?: DependencyList) {
  const active = useContext(RetainedActive)
  useEffect(() => { if (active) return effect() }, deps ? [active, ...deps] : undefined)
}

export function RetainedDrawing({ active, host, children }: { active: boolean; host: RefObject<HTMLDivElement | null>; children: ReactNode }) {
  const [container] = useState(() => document.createElement('div'))
  useLayoutEffect(() => {
    const target = host.current ?? document.body
    if (container.parentNode !== target) target.appendChild(container)
  })
  useLayoutEffect(() => () => container.remove(), [container])
  useLayoutEffect(() => {
    container.inert = !active
    container.setAttribute('aria-hidden', String(!active))
    container.style.cssText = active ? 'display:contents' : 'position:absolute;inset:0;content-visibility:hidden;visibility:hidden;pointer-events:none;contain:strict'
    const mark = () => {
      container.querySelectorAll<HTMLElement>(active ? '[data-retained-testid]' : '[data-testid]').forEach(el => {
        const from = active ? 'data-retained-testid' : 'data-testid'
        const to = active ? 'data-testid' : 'data-retained-testid'
        el.setAttribute(to, el.getAttribute(from)!); el.removeAttribute(from)
      })
    }
    mark()
    if (active) return
    const observer = new MutationObserver(mark)
    observer.observe(container, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-testid'] })
    return () => observer.disconnect()
  }, [active, container])
  return createPortal(<RetainedActive.Provider value={active}>{children}</RetainedActive.Provider>, container)
}
