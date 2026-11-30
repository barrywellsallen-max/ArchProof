import { createContext, useContext } from 'react'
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
  const { health } = useLocalMode()
  const command = health?.library_build_command
  return <div className="queue-note" role="status" data-testid="library-missing-card">
    <strong>还没有规范库</strong>
    <ol><li>准备自己的规范 PDF，放入一个目录。</li>
      <li>{command ? <>在项目根目录运行命令（把 PDF 路径换成自己的目录）：<pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{command}</pre>
        <button className="btn btn-secondary" type="button" onClick={() => void navigator.clipboard.writeText(command)}>复制生成命令</button></> : <>生成方法详见 regulations/README.md。</>}</li>
      <li>生成后重新启动程序。详见 regulations/README.md。</li></ol>
    <span>图纸自查可继续使用；有可用个人文件时，可选择包含个人库的检索范围。</span>
  </div>
}
