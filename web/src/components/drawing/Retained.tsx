// Activity 隐藏时清理整棵树的副作用（轮询、键盘监听、ResizeObserver），保留状态。
// 隐藏实例的 portal 容器离开 document，避免 testid / 读屏匹配到多份结果。
import { Activity, useLayoutEffect, useState, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'

export function RetainedDrawing({ active, host, children }: { active: boolean; host: RefObject<HTMLDivElement | null>; children: ReactNode }) {
  const [container] = useState(() => document.createElement('div'))
  useLayoutEffect(() => {
    container.style.display = 'contents'
    container.inert = !active
    container.setAttribute('aria-hidden', String(!active))
    if (active) host.current?.appendChild(container)
    else container.remove()
    return () => container.remove()
  }, [active, container, host])
  return createPortal(<Activity mode={active ? 'visible' : 'hidden'}>{children}</Activity>, container)
}
