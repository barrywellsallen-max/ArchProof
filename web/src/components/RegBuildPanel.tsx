import { useCallback, useEffect, useRef, useState } from 'react'
import { cancelRegBuild, getHealth, getRegBuildStatus, startRegBuild, uploadRegBuildFiles } from '../api'
import { useLocalMode } from '../localMode'
import type { RegBuildStatus } from '../types'

const MAX_PDF_BYTES = 200 * 1024 * 1024
const RESTART_TIMEOUT_MS = 120_000
const POLL_MS = 1000

type FsEntry = {
  isFile: boolean
  isDirectory: boolean
  file?: (cb: (f: File) => void, err?: () => void) => void
  createReader?: () => { readEntries: (cb: (entries: FsEntry[]) => void, err?: () => void) => void }
}

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

function formatElapsed(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  const m = Math.floor(s / 60)
  const r = s % 60
  return m > 0 ? `${m} 分 ${String(r).padStart(2, '0')} 秒` : `${r} 秒`
}

async function readEntryFiles(entry: FsEntry): Promise<File[]> {
  if (entry.isFile && entry.file) {
    return new Promise(resolve => entry.file?.(f => resolve([f]), () => resolve([])))
  }
  if (entry.isDirectory && entry.createReader) {
    const reader = entry.createReader()
    const all: FsEntry[] = []
    for (;;) {
      const batch = await new Promise<FsEntry[]>(resolve => reader.readEntries(resolve, () => resolve([])))
      if (!batch.length) break
      all.push(...batch)
    }
    const nested = await Promise.all(all.map(readEntryFiles))
    return nested.flat()
  }
  return []
}

export function RegBuildPanel({
  mode,
  showCli = true,
  onActiveChange,
}: {
  mode: 'missing' | 'supplement'
  showCli?: boolean
  onActiveChange?: (active: boolean) => void
}) {
  const { health, local } = useLocalMode()
  const [selected, setSelected] = useState<File[]>([])
  const [ignoredCount, setIgnoredCount] = useState(0)
  const [dragging, setDragging] = useState(false)
  const [uploading, setUploading] = useState('')
  const [actionError, setActionError] = useState('')
  const [status, setStatus] = useState<RegBuildStatus | null>(null)
  const [restartingWait, setRestartingWait] = useState(false)
  const [restartTimedOut, setRestartTimedOut] = useState(false)
  const [pickingNew, setPickingNew] = useState(false)
  const [copied, setCopied] = useState(false)
  const [nowTick, setNowTick] = useState(() => Date.now())

  const folderRef = useRef<HTMLInputElement>(null)
  const filesRef = useRef<HTMLInputElement>(null)
  const restartRef = useRef<{ startedAt: number; wasMissing: boolean; bootId: string; sawDown: boolean } | null>(null)

  const syncStatus = useCallback(async () => {
    try {
      const data = await getRegBuildStatus()
      setStatus(data)
      if (data.status !== 'idle') onActiveChange?.(true)
      return data
    } catch {
      return null
    }
  }, [onActiveChange])

  useEffect(() => {
    if (!local) return
    void syncStatus()
  }, [local, syncStatus])

  // 运行中轮询进度与已用时间
  useEffect(() => {
    if (!local || status?.status !== 'running') return
    let alive = true
    const poll = window.setInterval(async () => {
      try {
        const next = await getRegBuildStatus()
        if (!alive) return
        setStatus(next)
      } catch {
        // 若进程刚好自动重启导致短暂断连，转入重启等待
        if (alive && status.can_auto_restart) {
          restartRef.current ??= {
            startedAt: Date.now(),
            wasMissing: health?.regulations?.source === '未生成',
            bootId: status.boot_id,
            sawDown: true,
          }
          setRestartingWait(true)
        }
      }
    }, POLL_MS)
    const tick = window.setInterval(() => setNowTick(Date.now()), 1000)
    return () => {
      alive = false
      window.clearInterval(poll)
      window.clearInterval(tick)
    }
  }, [local, status?.status, status?.can_auto_restart, status?.boot_id, health?.regulations?.source])

  // 生成完成且允许自动重启：轮询 /api/health 直到服务恢复且规范库可用，超时 2 分钟提示手动重启
  useEffect(() => {
    const needRestart = status?.status === 'done' && (status.restarting || status.can_auto_restart)
    if (!needRestart && !restartingWait) return
    if (!restartRef.current) {
      restartRef.current = {
        startedAt: Date.now(),
        wasMissing: health?.regulations?.source === '未生成',
        bootId: status?.boot_id || '',
        sawDown: false,
      }
    }
    setRestartingWait(true)
    setRestartTimedOut(false)
    let alive = true
    const timer = window.setInterval(async () => {
      const ctx = restartRef.current
      if (!alive || !ctx) return
      if (Date.now() - ctx.startedAt > RESTART_TIMEOUT_MS) {
        setRestartTimedOut(true)
        window.clearInterval(timer)
        return
      }
      try {
        const h = await getHealth()
        if (!alive) return
        const libReady = h.status === 'ok' && !!h.regulations && h.regulations.source !== '未生成'
        if (!libReady) return
        if (ctx.wasMissing || ctx.sawDown) {
          window.clearInterval(timer)
          window.location.reload()
          return
        }
        // 已有规范库补充更新时，通过 boot_id 变化确认已重启为新进程
        try {
          const s = await getRegBuildStatus()
          if (s.boot_id && ctx.bootId && s.boot_id !== ctx.bootId) {
            window.clearInterval(timer)
            window.location.reload()
          }
        } catch {
          ctx.sawDown = true
        }
      } catch {
        ctx.sawDown = true
      }
    }, POLL_MS)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [status?.status, status?.restarting, status?.can_auto_restart, status?.boot_id, restartingWait, health?.regulations?.source])

  if (!local) return null

  const glmMissing = !!health && !health.keys_ready.glm
  const command = health?.library_build_command ?? ''

  const addFiles = (incoming: File[]) => {
    setActionError('')
    setPickingNew(true)
    let ignored = 0
    const valid: File[] = []
    for (const f of incoming) {
      if (!/\.pdf$/i.test(f.name)) {
        ignored += 1
        continue
      }
      if (f.size > MAX_PDF_BYTES) {
        setActionError(`文件「${f.name}」超过单个 200 MB 上限，无法上传`)
        continue
      }
      valid.push(f)
    }
    setIgnoredCount(prev => prev + ignored)
    if (!valid.length && ignored > 0) {
      setActionError('所选文件中没有 PDF 文件（仅支持 .pdf）')
      return
    }
    setSelected(prev => {
      const seen = new Set(prev.map(x => `${x.name}::${x.size}::${x.lastModified}`))
      const next = [...prev]
      for (const f of valid) {
        const key = `${f.name}::${f.size}::${f.lastModified}`
        if (!seen.has(key)) {
          seen.add(key)
          next.push(f)
        }
      }
      return next
    })
  }

  const onDrop = async (e: React.DragEvent) => {
    e.preventDefault()
    setDragging(false)
    const items = Array.from(e.dataTransfer.items || [])
    const entries: FsEntry[] = []
    for (const item of items) {
      const entry = (item.webkitGetAsEntry?.() as unknown as FsEntry | null) ?? null
      if (entry) entries.push(entry)
    }
    if (entries.length) {
      const files = (await Promise.all(entries.map(readEntryFiles))).flat()
      addFiles(files)
    } else {
      addFiles(Array.from(e.dataTransfer.files || []))
    }
  }

  const startBuild = async () => {
    if (!selected.length || uploading || glmMissing) return
    setActionError('')
    restartRef.current = null
    setRestartingWait(false)
    setRestartTimedOut(false)
    try {
      let batchId = ''
      for (let i = 0; i < selected.length; i++) {
        const f = selected[i]
        setUploading(`正在上传第 ${i + 1} / ${selected.length} 个文件：${f.name}`)
        const resp = await uploadRegBuildFiles([f], batchId || undefined)
        batchId = resp.batch_id
      }
      setUploading('正在启动生成任务…')
      const started = await startRegBuild(batchId)
      setStatus(started)
      setPickingNew(false)
      setSelected([])
      setIgnoredCount(0)
      onActiveChange?.(true)
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '上传或启动失败，请重试')
    } finally {
      setUploading('')
    }
  }

  const retryBuild = async () => {
    if (!status?.batch_id || glmMissing) return
    setActionError('')
    restartRef.current = null
    setRestartingWait(false)
    setRestartTimedOut(false)
    try {
      const started = await startRegBuild(status.batch_id)
      setStatus(started)
      setPickingNew(false)
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '重试失败，请稍后再试')
    }
  }

  const doCancel = async () => {
    setActionError('')
    try {
      const next = await cancelRegBuild()
      setStatus(next)
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '取消失败')
    }
  }

  const copyCommand = async () => {
    if (!command) return
    try {
      await navigator.clipboard.writeText(command)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch { /* 忽略剪贴板权限限制 */ }
  }

  const totalSize = selected.reduce((sum, f) => sum + f.size, 0)
  const taskState = status?.status || 'idle'
  const showPicker = taskState === 'idle' || (pickingNew && taskState !== 'running' && !restartingWait)
  const liveElapsed = status?.status === 'running' && status.started_at
    ? Math.max(status.elapsed_s, Math.floor(nowTick / 1000 - status.started_at))
    : (status?.elapsed_s ?? 0)

  const progressText = (() => {
    if (!status || status.status !== 'running') return ''
    if (status.phase === 'identifying') return '正在按内容识别 PDF 对应的规范…'
    if (status.phase === 'indexing') return '正在建立向量检索索引…'
    if (status.current_book) {
      return `第 ${status.current} / ${status.total} 本：${status.current_book.code}《${status.current_book.name}》（${status.current_book.stage || '处理中'}）`
    }
    return status.total > 0 ? `正在处理第 ${status.current} / ${status.total} 本…` : '正在生成规范库…'
  })()

  return (
    <div className="regbuild-panel" data-testid="regbuild-panel">
      {showPicker && (
        <div
          className={`regbuild-dropzone${dragging ? ' dragging' : ''}`}
          data-testid="regbuild-dropzone"
          onDragOver={e => { e.preventDefault(); setDragging(true) }}
          onDragLeave={() => setDragging(false)}
          onDrop={e => { void onDrop(e) }}
        >
          <p className="regbuild-intro">
            {mode === 'supplement'
              ? '选择要补充或更新的规范 PDF（重跑会保留此前生成的其他规范）。文件名不限，系统会按内容自动识别。'
              : '选择装有官方规范 PDF 的文件夹，或拖入 / 多选 PDF 文件（文件名不限，系统会按内容自动识别）。'}
          </p>
          <div className="regbuild-actions">
            <button
              type="button"
              className="btn btn-primary"
              data-testid="regbuild-pick-folder"
              disabled={!!uploading}
              onClick={() => folderRef.current?.click()}
            >
              选择规范 PDF 文件夹
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="regbuild-pick-files"
              disabled={!!uploading}
              onClick={() => filesRef.current?.click()}
            >
              多选 PDF 文件
            </button>
            {selected.length > 0 && !uploading && (
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => { setSelected([]); setIgnoredCount(0); setActionError('') }}
              >
                清空已选
              </button>
            )}
          </div>
          <input
            ref={folderRef}
            type="file"
            multiple
            hidden
            data-testid="regbuild-folder-input"
            {...({ webkitdirectory: '', directory: '' } as Record<string, string>)}
            onChange={e => {
              addFiles(Array.from(e.target.files || []))
              e.target.value = ''
            }}
          />
          <input
            ref={filesRef}
            type="file"
            accept=".pdf,application/pdf"
            multiple
            hidden
            data-testid="regbuild-files-input"
            onChange={e => {
              addFiles(Array.from(e.target.files || []))
              e.target.value = ''
            }}
          />
          <p className="small muted regbuild-cost-note">
            会调用智谱接口，产生少量费用；生成可能需要较长时间，期间可以关闭页面，但不要关闭启动窗口。
          </p>

          {selected.length > 0 && (
            <div className="regbuild-selected" data-testid="regbuild-selected-list">
              <div className="regbuild-selected-head">
                <strong>已选 {selected.length} 个 PDF（总计 {formatSize(totalSize)}）</strong>
                {ignoredCount > 0 && <span className="small muted">已忽略 {ignoredCount} 个非 PDF 文件</span>}
              </div>
              <ul className="regbuild-file-list">
                {selected.map(f => (
                  <li key={`${f.name}-${f.size}-${f.lastModified}`}>
                    <span className="regbuild-fname">{f.name}</span>
                    <span className="small muted">{formatSize(f.size)}</span>
                  </li>
                ))}
              </ul>
              {glmMissing && (
                <p className="small regbuild-warn" role="alert">
                  生成规范库需要智谱 API Key，请先在<a href="#/settings">设置</a>中填写。
                </p>
              )}
              <div className="regbuild-actions">
                <button
                  type="button"
                  className="btn btn-primary"
                  data-testid="regbuild-start"
                  disabled={!!uploading || glmMissing}
                  onClick={() => { void startBuild() }}
                >
                  {uploading ? '上传中…' : '开始生成'}
                </button>
              </div>
            </div>
          )}
          {uploading && <p className="small" role="status" data-testid="regbuild-uploading">{uploading}</p>}
        </div>
      )}

      {actionError && <div className="a-error" role="alert" data-testid="regbuild-action-error">{actionError}</div>}

      {status && status.status === 'running' && (
        <div className="regbuild-status-box" data-testid="regbuild-running-box">
          <div className="regbuild-status-head">
            <strong data-testid="regbuild-progress">{progressText}</strong>
            <span className="small muted" data-testid="regbuild-elapsed">已用时间：{formatElapsed(liveElapsed)}</span>
          </div>
          <div className="regbuild-actions">
            <button type="button" className="btn btn-secondary" data-testid="regbuild-cancel" onClick={() => { void doCancel() }}>
              取消
            </button>
          </div>
        </div>
      )}

      {status && status.status === 'done' && !pickingNew && (
        <div className="regbuild-status-box regbuild-done" data-testid="regbuild-done-box">
          {restartingWait ? (
            restartTimedOut ? (
              <div role="alert" data-testid="regbuild-restart-timeout">
                <strong>服务超过 2 分钟仍未恢复，请手动重启程序后刷新页面。</strong>
                <div className="regbuild-actions" style={{ marginTop: 8 }}>
                  <button type="button" className="btn btn-secondary" onClick={() => window.location.reload()}>刷新页面</button>
                </div>
              </div>
            ) : (
              <p role="status" data-testid="regbuild-restart-banner">
                <strong>规范库已生成，正在重启服务</strong>（恢复后将自动刷新页面…）
              </p>
            )
          ) : (
            <p role="status" data-testid="regbuild-manual-restart">
              <strong>规范库已生成，请重启程序</strong>使新规范库生效。
            </p>
          )}
          {status.reports.length > 0 && (
            <p className="small muted" data-testid="regbuild-reports">生成报告：{status.reports.join('、')}</p>
          )}
          {!restartingWait && (
            <div className="regbuild-actions">
              <button type="button" className="btn btn-secondary" onClick={() => setPickingNew(true)}>
                继续补充或更新规范
              </button>
            </div>
          )}
        </div>
      )}

      {status && status.status === 'failed' && !pickingNew && (
        <div className="regbuild-status-box regbuild-failed" data-testid="regbuild-failed-box">
          <p className="regbuild-warn" role="alert" data-testid="regbuild-error">
            生成失败：{status.error || '请检查 PDF 与日志'}
          </p>
          <div className="regbuild-actions">
            {status.batch_id && (
              <button type="button" className="btn btn-primary" data-testid="regbuild-retry" disabled={glmMissing} onClick={() => { void retryBuild() }}>
                重试
              </button>
            )}
            <button type="button" className="btn btn-secondary" data-testid="regbuild-repick" onClick={() => setPickingNew(true)}>
              重新选择文件
            </button>
          </div>
        </div>
      )}

      {status && status.status === 'cancelled' && !pickingNew && (
        <div className="regbuild-status-box" data-testid="regbuild-cancelled-box">
          <p role="status" data-testid="regbuild-cancelled">已取消生成，已生成的识别缓存已保留，下次可续跑。</p>
          <div className="regbuild-actions">
            {status.batch_id && (
              <button type="button" className="btn btn-primary" data-testid="regbuild-retry" disabled={glmMissing} onClick={() => { void retryBuild() }}>
                继续生成（续跑）
              </button>
            )}
            <button type="button" className="btn btn-secondary" data-testid="regbuild-repick" onClick={() => setPickingNew(true)}>
              重新选择文件
            </button>
          </div>
        </div>
      )}

      {status && status.identified.length > 0 && (
        <div className="regbuild-section" data-testid="regbuild-identified-section">
          <p className="small"><strong>PDF 识别结果</strong></p>
          <div className="regbuild-table-wrap">
            <table className="regbuild-table" data-testid="regbuild-identified-table">
              <thead>
                <tr><th>文件名</th><th>认出的规范</th><th>说明</th></tr>
              </thead>
              <tbody>
                {status.identified.map((row, i) => (
                  <tr key={`${row.file}-${i}`}>
                    <td>{row.file}</td>
                    <td>{row.status === 'matched' ? `${row.code}《${row.name}》` : row.status === 'error' ? '识别失败' : '已跳过'}</td>
                    <td>{row.status === 'matched' ? row.how : row.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {status.missing_books.length > 0 && (
            <p className="small muted regbuild-missing" data-testid="regbuild-missing-books">
              {status.catalog_total} 本清单中还缺 {status.missing_books.length} 本（缺本不影响使用，只是那几本不能问）：
              {status.missing_books.map(b => `${b.code}《${b.name}》${b.optional ? '（已废止，可不准备）' : ''}`).join('、')}
            </p>
          )}
        </div>
      )}

      {status && status.books.length > 0 && (
        <div className="regbuild-section" data-testid="regbuild-books-section">
          <p className="small"><strong>四档校验结果</strong></p>
          <div className="regbuild-table-wrap">
            <table className="regbuild-table" data-testid="regbuild-books-table">
              <thead>
                <tr><th>规范</th><th>一致</th><th>数值一致</th><th>数值不一致</th><th>缺失</th></tr>
              </thead>
              <tbody>
                {status.books.map(b => (
                  <tr key={b.dirname}>
                    <td>{b.code}《{b.name}》</td>
                    <td>{b.grades.一致}</td>
                    <td>{b.grades.数值一致}</td>
                    <td>{b.grades.数值不一致}</td>
                    <td>{b.grades.缺失}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {status && status.logs.length > 0 && (
        <details className="regbuild-logs" data-testid="regbuild-logs">
          <summary>查看运行日志（最近 {status.logs.length} 行）</summary>
          <pre className="regbuild-log-pre">{status.logs.join('\n')}</pre>
        </details>
      )}

      {showCli && (
        <details className="regbuild-cli" data-testid="regbuild-cli">
          <summary>用命令行生成（高级）</summary>
          {command ? (
            <div className="regbuild-cli-body">
              <p className="small muted">把下面的目录换成你自己的 PDF 文件夹，在项目根目录运行，生成后重新启动程序：</p>
              <pre className="regbuild-cmd-pre">{command}</pre>
              <button type="button" className="btn btn-secondary" onClick={() => { void copyCommand() }}>
                {copied ? '已复制' : '复制生成命令'}
              </button>
            </div>
          ) : (
            <p className="small muted">生成方法详见 regulations/README.md，生成后重新启动程序。</p>
          )}
        </details>
      )}
    </div>
  )
}
