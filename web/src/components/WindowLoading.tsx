import { useEffect, useState } from 'react'
export function WindowLoading({ loading = true, delay = 300 }: { loading?: boolean; delay?: number }) {
  const [shown, setShown] = useState(false)
  useEffect(() => {
    setShown(false)
    if (!loading) return
    const timer = setTimeout(() => setShown(true), delay)
    return () => clearTimeout(timer)
  }, [loading, delay])
  return shown ? <div role="status" data-testid="window-loading" style={{ position: 'absolute', inset: 0, display: 'grid', placeItems: 'center', pointerEvents: 'none', zIndex: 20 }}>
    <div className="box" style={{ padding: '12px 18px', flexDirection: 'row', alignItems: 'center', gap: 10, boxShadow: '0 4px 20px #0002' }}><span className="cm-spinner" aria-hidden="true" />窗口加载中</div>
  </div> : null
}
