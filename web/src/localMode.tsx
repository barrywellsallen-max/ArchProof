import { createContext, useContext } from 'react'
import { RegBuildPanel } from './components/RegBuildPanel'
import type { Health } from './types'

export const LocalModeContext = createContext<{ health: Health | null; refresh: () => Promise<void> }>({ health: null, refresh: async () => {} })

export function useLocalMode() {
  const context = useContext(LocalModeContext)
  const local = context.health?.mode === 'local'
  const keysMissing = !!(local && context.health?.keys_required.some(name => !context.health?.keys_ready[name]))
  return { ...context, local, keysMissing }
}

export function KeyNotice({ drawing = false }: { drawing?: boolean }) {
  const { keysMissing: allMissing, health } = useLocalMode()
  const keysMissing = drawing ? health?.drawing_keys_missing ?? allMissing : allMissing
  return keysMissing ? <div className="queue-note" role="status">请先在<a href="#/settings">设置</a>中填写 API Key</div> : null
}

export function LibraryNotice() {
  return <div className="queue-note regbuild-notice" role="status" data-testid="library-missing-card">
    <strong>还没有规范库</strong>
    <RegBuildPanel mode="missing" />
    <span className="small muted">图纸自查可继续使用；有可用个人文件时，可选择包含个人库的检索范围。</span>
  </div>
}
