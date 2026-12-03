import { useCallback, useEffect, useRef, useState } from 'react'
import { cancelAppUpdate, checkAppUpdate, getHealth, getUpdateStatus, startAppUpdate } from '../api'
import { useLocalMode } from '../localMode'
import type { UpdateCheckResult, UpdateStatus } from '../types'

const POLL_MS = 800
const RESTART_POLL_MS = 1000
const RESTART_TIMEOUT_MS = 180_000
const RELEASES_URL = 'https://github.com/barrywellsallen-max/ArchProof/releases'

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

function formatDate(raw?: string): string {
  if (!raw) return ''
  try {
    const d = new Date(raw)
    if (Number.isNaN(d.getTime())) return raw
    return d.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', timeZone: 'Asia/Shanghai' })
  } catch {
    return raw
  }
}

const RUNTIME_LABELS: Record<string, string> = {
  release: 'Windows 发布包',
  docker: 'Docker 容器',
  source: '源码运行',
}

const PHASE_LABELS: Record<string, string> = {
  downloading: '正在下载更新包…',
  verifying: '正在校验 SHA-256…',
  preparing: '正在解压并准备更新…',
  restarting: '更新已就绪，程序正在重启…',
}

export function UpdatePanel({
  variant,
  checkFn,
  versionFn,
  onUnauthorized,
}: {
  variant: 'local' | 'panel'
  checkFn?: () => Promise<UpdateCheckResult>
  versionFn?: () => Promise<string>
  onUnauthorized?: () => void
}) {
  const { health } = useLocalMode()
  const [currentVersion, setCurrentVersion] = useState<string>(health?.version || '')
  const [checking, setChecking] = useState(false)
  const [checkResult, setCheckResult] = useState<UpdateCheckResult | null>(null)
  const [checkErr, setCheckErr] = useState('')
  const [updateStatus, setUpdateStatus] = useState<UpdateStatus | null>(null)
  const [actionErr, setActionErr] = useState('')
  const [restartingWait, setRestartingWait] = useState(false)
  const [restartTimedOut, setRestartTimedOut] = useState(false)
  const [copied, setCopied] = useState(false)
  const restartRef = useRef<{ startedAt: number; oldVersion: string; targetVersion: string; bootId: string; sawDown: boolean } | null>(null)

  useEffect(() => {
    if (health?.version) setCurrentVersion(health.version)
  }, [health?.version])

  // 仅读取本地状态 / 当前版本，启动或打开页面绝不发起外部检查更新请求。
  const loadLocalStatus = useCallback(async () => {
    if (variant !== 'local') return
    try {
      const s = await getUpdateStatus()
      setUpdateStatus(s)
      if (s.current_version) setCurrentVersion(s.current_version)
    } catch {
      /* 忽略 */
    }
  }, [variant])

  useEffect(() => {
    if (variant === 'local') {
      void loadLocalStatus()
    } else if (versionFn) {
      versionFn().then(v => { if (v) setCurrentVersion(v) }).catch(() => {})
    }
  }, [variant, loadLocalStatus, versionFn])

  const activeJob = variant === 'local' && !!updateStatus && ['downloading', 'verifying', 'preparing'].includes(updateStatus.status)

  // 下载 / 校验 / 准备阶段轮询本地更新进度
  useEffect(() => {
    if (!activeJob) return
    let alive = true
    const timer = window.setInterval(async () => {
      try {
        const next = await getUpdateStatus()
        if (!alive) return
        setUpdateStatus(next)
      } catch {
        // 服务进入重启导致连接中断
        if (alive && updateStatus) {
          restartRef.current ??= {
            startedAt: Date.now(),
            oldVersion: updateStatus.current_version || currentVersion,
            targetVersion: updateStatus.target_version || checkResult?.latest_version || '',
            bootId: updateStatus.boot_id,
            sawDown: true,
          }
          setRestartingWait(true)
        }
      }
    }, POLL_MS)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [activeJob, updateStatus, currentVersion, checkResult?.latest_version])

  // 重启阶段：轮询 /api/health 直到 version 变为新版本后刷新，超过 3 分钟提示手动重启；若回退为旧版则提示失败信息。
  useEffect(() => {
    if (variant !== 'local') return
    const needRestart = updateStatus?.status === 'restarting' || restartingWait
    if (!needRestart) return
    if (!restartRef.current) {
      restartRef.current = {
        startedAt: Date.now(),
        oldVersion: updateStatus?.current_version || currentVersion,
        targetVersion: updateStatus?.target_version || checkResult?.latest_version || '',
        bootId: updateStatus?.boot_id || '',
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
        if (h.status === 'ok' && h.version) {
          if (ctx.targetVersion && h.version === ctx.targetVersion && h.version !== ctx.oldVersion) {
            window.clearInterval(timer)
            window.location.reload()
            return
          }
          if (!ctx.targetVersion && ctx.sawDown && h.version !== ctx.oldVersion) {
            window.clearInterval(timer)
            window.location.reload()
            return
          }
          // 若服务已重启但仍是旧版，检查是否已自动回退
          try {
            const s = await getUpdateStatus()
            if (!alive) return
            if ((s.boot_id && ctx.bootId && s.boot_id !== ctx.bootId) || s.last_result?.ok === false) {
              if (s.last_result && s.last_result.ok === false) {
                window.clearInterval(timer)
                setUpdateStatus(s)
                setRestartingWait(false)
                restartRef.current = null
              } else if (s.current_version && s.current_version !== ctx.oldVersion) {
                window.clearInterval(timer)
                window.location.reload()
              }
            }
          } catch {
            ctx.sawDown = true
          }
        }
      } catch {
        ctx.sawDown = true
      }
    }, RESTART_POLL_MS)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [variant, updateStatus?.status, updateStatus?.current_version, updateStatus?.target_version, updateStatus?.boot_id, restartingWait, currentVersion, checkResult?.latest_version])

  const doCheck = async () => {
    if (checking || activeJob || restartingWait) return
    setChecking(true)
    setCheckErr('')
    setActionErr('')
    try {
      const res = checkFn ? await checkFn() : await checkAppUpdate()
      setCheckResult(res)
      if (res.current_version) setCurrentVersion(res.current_version)
      if (variant === 'local' && res.runtime === 'docker') await loadLocalStatus()
    } catch (ex) {
      if (variant !== 'local' && ex && typeof ex === 'object' && 'status' in ex && (ex as { status?: number }).status === 401) {
        onUnauthorized?.()
        return
      }
      setCheckErr(ex instanceof Error ? ex.message : '检查失败，请稍后再试，或到 GitHub Releases 页面查看')
    } finally {
      setChecking(false)
    }
  }

  const doStart = async () => {
    if (variant !== 'local' || activeJob || restartingWait) return
    setActionErr('')
    restartRef.current = null
    setRestartingWait(false)
    setRestartTimedOut(false)
    try {
      const next = await startAppUpdate()
      setUpdateStatus(next)
    } catch (ex) {
      setActionErr(ex instanceof Error ? ex.message : '无法启动更新，请稍后再试')
    }
  }

  const doCancel = async () => {
    setActionErr('')
    try {
      const next = await cancelAppUpdate()
      setUpdateStatus(next)
    } catch (ex) {
      setActionErr(ex instanceof Error ? ex.message : '取消失败')
    }
  }

  const copyCommand = async (cmd: string) => {
    if (!cmd) return
    try {
      await navigator.clipboard.writeText(cmd)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch { /* 忽略剪贴板权限 */ }
  }

  const runtime = checkResult?.runtime || updateStatus?.runtime || ''
  const canAutoUpdate = variant === 'local' && !!(checkResult ? checkResult.can_auto_update : updateStatus?.can_auto_update)
  const showSteps = checkResult?.ok && checkResult.version_status === 'update_available' && !canAutoUpdate
  const steps = checkResult?.update_steps
  const rollbackNotice = variant === 'local' && updateStatus?.last_result && updateStatus.last_result.ok === false
    ? updateStatus.last_result
    : null

  return (
    <section
      className={variant !== 'local' ? 'a-page a-update-sec' : 'update-sec'}
      aria-label="版本与更新"
      data-testid="update-section"
    >
      <div className="update-head">
        <div>
          <h2>版本与更新</h2>
          <p className="small muted update-meta" data-testid="update-current-version">
            当前版本：{currentVersion ? `v${currentVersion}` : '—'}
            {runtime && RUNTIME_LABELS[runtime] ? ` · ${RUNTIME_LABELS[runtime]}` : ''}
          </p>
        </div>
        <button
          type="button"
          className={variant !== 'local' ? 'btn a-btn-pri' : 'btn btn-secondary'}
          data-testid="update-check-btn"
          disabled={checking || activeJob || restartingWait}
          onClick={() => { void doCheck() }}
        >
          {checking ? '检查中…' : '检查更新'}
        </button>
      </div>

      {rollbackNotice && (
        <div className="update-alert update-alert-err" role="alert" data-testid="update-rollback-error">
          <strong>{rollbackNotice.message}</strong>
          {rollbackNotice.detail && <span className="small muted">{rollbackNotice.detail}</span>}
        </div>
      )}

      {variant === 'local' && updateStatus?.leftover_warning && (
        <div className="update-alert update-alert-err" role="alert" data-testid="update-leftover-warning">
          <span>{updateStatus.leftover_warning}</span>
        </div>
      )}

      {checkErr && (
        <div className="update-alert update-alert-err" role="alert" data-testid="update-check-error">
          <span>{checkErr}</span>
          <a href={RELEASES_URL} target="_blank" rel="noopener noreferrer">前往 GitHub Releases</a>
        </div>
      )}

      {checkResult && !checkResult.ok && (
        <div className="update-alert update-alert-err" role="alert" data-testid="update-check-error">
          <span>{checkResult.message || '检查失败，请稍后再试，或到 GitHub Releases 页面查看'}</span>
          <a href={checkResult.release_url || RELEASES_URL} target="_blank" rel="noopener noreferrer">GitHub Releases</a>
        </div>
      )}

      {checkResult && checkResult.ok && (
        <div className="update-card" data-testid="update-result">
          {checkResult.version_status === 'up_to_date' && (
            <div className="update-row">
              <strong>已是最新版本（v{checkResult.current_version}）</strong>
              <a className="small" href={checkResult.release_url || RELEASES_URL} target="_blank" rel="noopener noreferrer">查看发布页</a>
            </div>
          )}

          {checkResult.version_status === 'unknown' && (
            <div className="update-row">
              <span>
                无法判断版本差异（当前 v{checkResult.current_version}，最新标签 {checkResult.tag_name || '未知'}），请到发布页查看。
              </span>
              <a className="small" href={checkResult.release_url || RELEASES_URL} target="_blank" rel="noopener noreferrer">GitHub Releases</a>
            </div>
          )}

          {checkResult.version_status === 'update_available' && (
            <>
              <div className="update-row">
                <strong>发现新版本：v{checkResult.latest_version}</strong>
                {checkResult.published_at && <span className="small muted">发布于 {formatDate(checkResult.published_at)}</span>}
                <a className="small" href={checkResult.release_url || RELEASES_URL} target="_blank" rel="noopener noreferrer">查看发布页</a>
              </div>

              {checkResult.release_notes && (
                <pre className="update-notes" data-testid="update-release-notes">{checkResult.release_notes}</pre>
              )}

              {checkResult.asset && (
                <p className="small muted update-asset" data-testid="update-asset-info">
                  Windows 发布包：{checkResult.asset.name}
                  {checkResult.asset.size > 0 ? `（${formatSize(checkResult.asset.size)}）` : ''}
                  {' · '}
                  <a href={checkResult.asset.download_url} target="_blank" rel="noopener noreferrer">手动下载</a>
                </p>
              )}

              {canAutoUpdate && !activeJob && !restartingWait && (
                <div className="update-auto-box">
                  <p className="small muted" data-testid="update-restart-note">更新期间程序会重启，数据不受影响</p>
                  <div className="update-actions">
                    <button
                      type="button"
                      className="btn btn-primary"
                      data-testid="update-start-btn"
                      onClick={() => { void doStart() }}
                    >
                      一键更新
                    </button>
                  </div>
                </div>
              )}

              {showSteps && steps && (
                <div className="update-steps" data-testid="update-steps">
                  <p className="small"><strong>更新步骤</strong></p>
                  <ol className="update-step-list">
                    {steps.steps.map((line, i) => <li key={i}>{line}</li>)}
                  </ol>
                  {steps.command && (
                    <div className="update-cmd-wrap">
                      <pre className="update-cmd" data-testid="update-command">{steps.command}</pre>
                      <button type="button" className="btn btn-secondary" onClick={() => { void copyCommand(steps.command) }}>
                        {copied ? '已复制' : '复制命令'}
                      </button>
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}

      {actionErr && (
        <div className="update-alert update-alert-err" role="alert" data-testid="update-action-error">{actionErr}</div>
      )}

      {variant === 'local' && (activeJob || restartingWait) && (
        <div className="update-progress-box" role="status" data-testid="update-progress">
          {restartingWait ? (
            restartTimedOut ? (
              <div data-testid="update-restart-timeout">
                <strong>服务超过 3 分钟仍未恢复，请手动重启程序后刷新页面。</strong>
                <div className="update-actions" style={{ marginTop: 8 }}>
                  <button type="button" className="btn btn-secondary" onClick={() => window.location.reload()}>刷新页面</button>
                </div>
              </div>
            ) : (
              <div data-testid="update-restarting-banner">
                <strong>{updateStatus?.message || '程序正在重启，更新完成后将自动刷新页面…'}</strong>
                <p className="small muted">更新期间程序会重启，数据不受影响。</p>
              </div>
            )
          ) : (
            <>
              <div className="update-row">
                <strong data-testid="update-phase">{updateStatus?.message || PHASE_LABELS[updateStatus?.phase || 'downloading'] || '正在更新…'}</strong>
                {updateStatus?.status === 'downloading' && updateStatus.total_bytes > 0 && (
                  <span className="small muted num" data-testid="update-bytes">
                    {formatSize(updateStatus.downloaded_bytes)} / {formatSize(updateStatus.total_bytes)}（{updateStatus.percent}%）
                  </span>
                )}
              </div>
              {updateStatus?.status === 'downloading' && (
                <div className="update-bar" aria-hidden="true">
                  <div className="update-bar-fill" style={{ width: `${Math.max(0, Math.min(100, updateStatus.percent))}%` }} />
                </div>
              )}
              <div className="update-actions" hidden={runtime === 'docker'}>
                <button type="button" className="btn btn-secondary" data-testid="update-cancel-btn" onClick={() => { void doCancel() }}>
                  取消
                </button>
              </div>
            </>
          )}
        </div>
      )}

      {variant === 'local' && updateStatus?.status === 'failed' && !activeJob && !restartingWait && (
        <div className="update-alert update-alert-err" role="alert" data-testid="update-error">
          <span>{updateStatus.error || '更新失败，请到 GitHub Releases 页面手动下载'}</span>
          <a href={checkResult?.release_url || RELEASES_URL} target="_blank" rel="noopener noreferrer">GitHub Releases</a>
        </div>
      )}

      {variant === 'local' && updateStatus?.status === 'cancelled' && !activeJob && !restartingWait && (
        <p className="small muted" role="status" data-testid="update-cancelled">已取消更新。</p>
      )}
    </section>
  )
}
