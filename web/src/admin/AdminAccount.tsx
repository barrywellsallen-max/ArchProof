import { useState } from 'react'
import { AdminError, adminApi } from './api'

/** 管理员账号页（画板 Ⓜ AdminAccount.dc.html）：修改当前管理员账号或密码，成功后退出到登录页。 */
export function AdminAccount({
  currentUsername,
  onSaved,
  onUnauthorized,
  forced = false,
}: {
  currentUsername: string
  onSaved: (message: string) => void
  onUnauthorized: () => void
  forced?: boolean
}) {
  const [username, setUsername] = useState(currentUsername)
  const [oldPassword, setOldPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy) return
    setErr('')
    const trimmed = username.trim()
    if (!trimmed) { setErr('管理员账号不能为空'); return }
    const changedUser = trimmed !== currentUsername
    if (!changedUser && !newPassword) { setErr('请修改管理员账号或填写新密码'); return }
    if (newPassword && newPassword !== confirmPassword) { setErr('两次输入的新密码不一致'); return }
    if (!oldPassword) { setErr('请输入当前密码'); return }
    setBusy(true)
    try {
      await adminApi.updateAccount({
        old_password: oldPassword,
        new_username: changedUser ? trimmed : undefined,
        new_password: newPassword || undefined,
      })
      onSaved(forced ? '密码已修改，请用新密码登录' : '已保存。下次登录请用新的账号和密码。')
    } catch (ex) {
      if (ex instanceof AdminError && ex.status === 401 && ex.code === 'unauthorized') {
        onUnauthorized()
      } else {
        setErr(ex instanceof AdminError ? ex.message : '保存失败，请稍后重试')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="a-page" data-testid="admin-account-page">
      <h1 className="a-h1">{forced ? '首次登录修改密码' : '管理员账号'}</h1>
      {forced && <p className="muted">请把主管理员给你的临时密码换成自己的密码，至少 10 位</p>}
      <form className="a-account-card" aria-label="修改管理员账号和密码" data-testid="admin-account-form" onSubmit={submit}>
        {!forced && <label className="a-field">
          管理员账号
          <input
            className="a-field-input"
            value={username}
            onChange={e => { setUsername(e.target.value); setErr('') }}
            autoComplete="username"
            data-testid="account-username"
          />
        </label>}
        <label className="a-field">
          {forced ? '临时密码' : '当前密码'}
          <input
            className="a-field-input"
            type="password"
            value={oldPassword}
            onChange={e => { setOldPassword(e.target.value); setErr('') }}
            autoComplete="current-password"
            data-testid="account-old-password"
          />
        </label>
        <label className="a-field">
          新密码
          <input
            className="a-field-input"
            type="password"
            value={newPassword}
            onChange={e => { setNewPassword(e.target.value); setErr('') }}
            autoComplete="new-password"
            data-testid="account-new-password"
          />
        </label>
        <label className="a-field">
          确认新密码
          <input
            className="a-field-input"
            type="password"
            value={confirmPassword}
            onChange={e => { setConfirmPassword(e.target.value); setErr('') }}
            autoComplete="new-password"
            data-testid="account-confirm-password"
          />
        </label>
        {err && <div className="a-login-err" role="alert" data-testid="account-error">{err}</div>}
        <div className="a-account-foot">
          <button type="submit" className="btn a-btn-pri" disabled={busy} data-testid="account-save">
            {busy ? '保存中……' : '保存修改'}
          </button>
        </div>
      </form>
    </div>
  )
}
