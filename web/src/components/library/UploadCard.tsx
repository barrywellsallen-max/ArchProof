// 上传：只接受 PDF；先在前端校验扩展名、大小与本数上限（不合格直接提示、不发请求）；必须勾选接口提供的说明文字后才能上传。
// 页数上限由服务端校验（前端不解析 PDF），超限时直接显示接口的提示。
import { useRef, useState } from 'react'
import { ApiError, libUpload } from '../../api'
import { useLocalMode } from '../../localMode'
import type { LibDoc, LibInfo } from '../../types'
import { IconUpload } from '../Icons'
import { errText } from './common'

const LOCAL_AGREEMENT = '文件仅供你本人检索使用；请确认你有权使用该文件；系统自动识别，可能存在识别错误，引用前请核对原文。'
const ONLINE_AGREEMENT = '文件仅供你本人及你共享的项目成员检索使用；请确认你有权使用该文件；系统自动识别，可能存在识别错误，引用前请核对原文。'

function fmtSize(n: number) {
  return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`
}

/** 选文件时的校验：返回提示文字，合格返回空串 */
export function checkPdf(f: File, info: LibInfo): string {
  if (!/\.pdf$/i.test(f.name)) return '只接受 PDF 文件'
  if (f.size > info.max_mb * 1024 * 1024) return `文件超过 ${info.max_mb} MB 上限`
  return ''
}

export function UploadCard({ info, onUploaded, onUnauthorized }: { info: LibInfo; onUploaded: (doc: LibDoc) => void; onUnauthorized: () => void }) {
  const { local } = useLocalMode()
  const [file, setFile] = useState<File | null>(null)
  const [fileErr, setFileErr] = useState('')
  const [agree, setAgree] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [drag, setDrag] = useState(false)
  const pick = useRef<HTMLInputElement>(null)

  const full = info.used >= info.max_docs
  const fullText = `个人规范库最多 ${info.max_docs} 本，已达上限`
  const canUpload = !!file && agree && !busy && !full

  const choose = (f: File | null | undefined) => {
    if (!f) return
    setErr('')
    const bad = checkPdf(f, info)
    setFileErr(bad)
    setFile(bad ? null : f)
  }

  const upload = async () => {
    if (!canUpload || !file) return
    setBusy(true); setErr('')
    try {
      const doc = await libUpload(file, agree)
      setFile(null); setAgree(false); setFileErr('')
      onUploaded(doc)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setErr(errText(e, '网络异常，没有上传成功，请重试。'))
    } finally { setBusy(false) }
  }

  return (
    <section className="lib-upload" data-testid="lib-upload">
      <div className={'dropzone lib-drop' + (drag ? ' drag' : '') + (file ? ' has-file' : '')} data-testid="lib-dropzone"
        onDragOver={e => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)}
        onDrop={e => { e.preventDefault(); setDrag(false); choose(e.dataTransfer.files?.[0]) }}>
        <span style={{ color: 'var(--p-ink)' }}><IconUpload size={30} /></span>
        {file ? (
          <>
            <span style={{ fontSize: 16, wordBreak: 'break-all', textAlign: 'center' }} data-testid="lib-picked">{file.name}</span>
            <span className="small muted">{fmtSize(file.size)}</span>
          </>
        ) : (
          <span style={{ fontSize: 16 }}>拖入规范 PDF，或点击选择</span>
        )}
        <span className="small muted" data-testid="lib-limits">
          仅接受 PDF · 单本不超过 {info.max_mb} MB、{info.max_pages} 页 · 最多 {info.max_docs} 本（已用 <span data-testid="lib-used">{info.used}</span> 本）
        </span>
        <button className="btn btn-primary" data-testid="lib-choose" disabled={busy || full} onClick={() => pick.current?.click()}>{file ? '更换文件' : '选择文件'}</button>
        <input ref={pick} type="file" accept="application/pdf,.pdf" hidden data-testid="lib-file-input"
          onChange={e => { choose(e.target.files?.[0]); e.target.value = '' }} />
      </div>
      {fileErr && <div className="a-error" role="alert" data-testid="lib-file-error">{fileErr}</div>}
      {full && <div className="a-error" role="alert" data-testid="lib-full">{fullText}</div>}

      <label className="lib-agree">
        <input type="checkbox" checked={agree} disabled={busy || full} data-testid="lib-agree" onChange={e => setAgree(e.target.checked)} />
        <span data-testid="lib-agreement">{local ? LOCAL_AGREEMENT : ONLINE_AGREEMENT}</span>
      </label>

      {err && <div className="a-error" role="alert" data-testid="lib-upload-error">{err}</div>}
      <div>
        <button className="btn btn-primary" disabled={!canUpload} data-testid="lib-upload-btn" onClick={upload}>{busy ? '正在上传……' : '上传'}</button>
      </div>
    </section>
  )
}
