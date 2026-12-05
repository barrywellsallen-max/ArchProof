// 我的规范库：#/library 是上传与文件列表，#/library/{doc_id} 是某个文件的详情。外框（表头 + 历史对话）由 Workspace 提供。
import { useEffect, useState } from 'react'
import { DocDetail } from '../components/library/DocDetail'
import { DocList } from '../components/library/DocList'
import { SharedDocList } from '../components/library/SharedDocList'
import { UploadCard } from '../components/library/UploadCard'
import { useLocalMode } from '../localMode'
import type { LibInfo } from '../types'

export function LibraryPane({ docId, info, refreshInfo, onOpenDoc, onBackToList, onUnauthorized }: {
  docId: string | null
  info: LibInfo | null
  /** 重新读取 /api/library/info（已用本数、是否有可用文件）；失败时 resolve(null) */
  refreshInfo: () => Promise<LibInfo | null>
  onOpenDoc: (id: string) => void
  onBackToList: () => void
  onUnauthorized: () => void
}) {
  const { local } = useLocalMode()
  const [bump, setBump] = useState(0)
  const [failed, setFailed] = useState(false)
  useEffect(() => { void refreshInfo().then(r => setFailed(!r)) }, [refreshInfo])

  if (!info) {
    return (
      <div className="page-body" data-testid="library-page">
        <div className="page-inner">
          {failed
            ? <div className="box" role="alert" data-testid="lib-load-error"><div style={{ lineHeight: 1.85 }}>网络异常，没有读取到我的规范库，请重试。</div>
                <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} onClick={() => { setFailed(false); void refreshInfo().then(r => setFailed(!r)) }}>重试</button></div>
            : <div className="muted small" role="status">正在读取……</div>}
        </div>
      </div>
    )
  }

  if (docId) {
    return (
      <div className="page-body" data-testid="library-page">
        <div className="page-inner lib-inner">
          <DocDetail docId={docId} info={info} onBack={onBackToList} onChanged={() => { void refreshInfo() }} onUnauthorized={onUnauthorized} />
        </div>
      </div>
    )
  }

  return (
    <div className="page-body" data-testid="library-page">
      <div className="page-inner lib-inner">
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <h1 className="page-title">我的规范库</h1>
          <div className="muted" style={{ fontSize: 16 }} data-testid="lib-subtitle">
            {local ? '上传规范 PDF，确认后与官方规范库一起检索。文件只有你本人可见。' : '上传规范 PDF，确认后与官方规范库一起检索；可共享给你所在项目的成员使用。'}
          </div>
        </div>
        <UploadCard info={info} onUnauthorized={onUnauthorized}
          onUploaded={() => { setBump(b => b + 1); void refreshInfo() }} />
        <DocList info={info} refreshKey={bump} onOpen={onOpenDoc} onChanged={() => { void refreshInfo() }} onUnauthorized={onUnauthorized} />
        {!local && <SharedDocList refreshKey={bump} onOpen={onOpenDoc} onUnauthorized={onUnauthorized} />}
      </div>
    </div>
  )
}
