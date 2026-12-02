// 管理后台（/admin）：概览、用户管理、对话与图纸记录、规范时效、管理员账号。只做查看与用户账号管理。
import { useCallback, useEffect, useState } from 'react'
import { LightboxProvider } from '../components/Lightbox'
import { AdminAccount } from './AdminAccount'
import { AdminError, adminApi, type Choices, type AdminMe } from './api'
import { Logs } from './Logs'
import { Overview } from './Overview'
import { RegWatch } from './RegWatch'
import { Users } from './Users'
import { AdminManagement } from './AdminManagement'
import { UpdatePanel } from '../components/UpdatePanel'
import './admin.css'

type Tab = 'overview' | 'users' | 'logs' | 'regwatch' | 'account'
const TABS: { id: Tab; t: string }[] = [
  { id: 'overview', t: '概览' },
  { id: 'users', t: '用户管理' },
  { id: 'logs', t: '对话与图纸记录' },
  { id: 'regwatch', t: '规范时效' },
  { id: 'account', t: '管理员账号' },
]

function tabFromHash(): Tab {
  const h = location.hash.replace('#/', '')
  return TABS.find(t => t.id === h)?.id ?? 'overview'
}

/** 演示库（meta 表 demo = 1）：每个页面顶部固定显示，提醒这里的数据不是真实使用记录。 */
function DemoBanner({ fixed = false }: { fixed?: boolean }) {
  return <div className={'demo-banner' + (fixed ? ' fixed' : '')} role="status" data-testid="demo-banner">演示数据：非真实使用记录</div>
}

/** 管理员登录页（画板 Ⓛ AdminLogin.dc.html）。 */
function AdminLogin({ onDone, demo, savedNotice }: { onDone: () => void; demo: boolean; savedNotice?: string }) {
  const [u, setU] = useState('')
  const [p, setP] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy) return
    setBusy(true); setErr('')
    try { await adminApi.login(u.trim(), p); onDone() } catch (ex) { setErr(ex instanceof AdminError ? ex.message : '网络异常，请稍后重试') } finally { setBusy(false) }
  }
  return (
    <div className="a-login">
      {demo && <DemoBanner fixed />}
      <div className="a-login-brand">
        <h1>筑查</h1>
        <span className="tag a-login-badge">管理后台 · 仅限管理员</span>
      </div>
      <form className="a-login-card" onSubmit={submit} aria-label="管理员登录" data-testid="admin-login-form">
        <h2>管理员登录</h2>
        {savedNotice && <div className="a-login-saved" role="status" data-testid="account-saved">{savedNotice}</div>}
        <label className="a-field">
          管理员账号
          <input
            className={'a-field-input' + (err ? ' err' : '')}
            autoFocus
            autoComplete="username"
            value={u}
            onChange={e => { setU(e.target.value); setErr('') }}
            data-testid="admin-username"
          />
        </label>
        <label className="a-field">
          密码
          <input
            className={'a-field-input' + (err ? ' err' : '')}
            type="password"
            autoComplete="current-password"
            value={p}
            onChange={e => { setP(e.target.value); setErr('') }}
            data-testid="admin-password"
          />
        </label>
        {err && <div className="a-login-err" role="alert" data-testid="admin-login-error">{err}</div>}
        <button className="btn a-login-btn" type="submit" disabled={busy || !u || !p} data-testid="admin-login-submit">
          {busy ? '登录中……' : '登录'}
        </button>
      </form>
    </div>
  )
}

export default function AdminApp() {
  const [state, setState] = useState<'loading' | 'login' | 'in'>('loading')
  const [me, setMe] = useState<AdminMe | null>(null)
  const [forced, setForced] = useState(false)
  const [name, setName] = useState('')
  const [choices, setChoices] = useState<Choices>({ major: [], years: [], org: [] })
  const [uids, setUids] = useState<string[]>([])
  const [tab, setTab] = useState<Tab>(tabFromHash())
  const [demo, setDemo] = useState(false)
  const [notices, setNotices] = useState<string[]>([])       // V0.5.1：开发期关闭图纸额度 / 删除时的提示
  const [savedNotice, setSavedNotice] = useState('')

  const loadUids = useCallback(() => {
    adminApi.users().then(d => setUids(d.users.map(u => u.uid))).catch(() => {})
  }, [])
  const enter = useCallback((loadUsers = true) => {
    adminApi.me().then(m => {
      setMe(m); setForced(!!m.must_change_password); setName(m.username); setChoices(m.choices); setDemo(m.demo); setNotices(m.drawing_notices ?? [])
      setSavedNotice(''); setState('in'); if (!m.must_change_password && loadUsers) loadUids()
    }).catch(() => setState('login'))
  }, [loadUids])
  useEffect(() => { document.title = '管理后台'; enter() }, [enter])
  useEffect(() => { adminApi.status().then(s => setDemo(s.demo)).catch(() => {}) }, [])
  useEffect(() => {
    const on = () => setTab(tabFromHash())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  const toLogin = useCallback(() => { setSavedNotice(''); setState('login') }, [])
  const onAccountSaved = useCallback((msg: string) => {
    setSavedNotice(msg)
    try { history.replaceState(null, '', '#/overview'); setTab('overview') } catch { /* 忽略 */ }
    setState('login')
  }, [])

  useEffect(() => {
    const handler = (e: Event) => { if ((e as CustomEvent).detail === 'must_change_password') setForced(true); else enter(false) }
    window.addEventListener('admin-permission', handler)
    return () => window.removeEventListener('admin-permission', handler)
  }, [enter])

  const fetchAppVersion = useCallback(() => adminApi.health().then(h => h.version || ''), [])

  if (state === 'loading') return <div className="a-login" aria-busy="true" />
  if (state === 'login') return <AdminLogin onDone={enter} demo={demo} savedNotice={savedNotice} />
  return (
    <LightboxProvider>
      <div className="app a-shell" data-testid="admin-app">
        {demo && <DemoBanner />}
        <header className="a-shell-topbar">
          <strong className="a-shell-brand">筑查 · 仅限管理员</strong>
          <span style={{ flex: 1 }} />
          <span className="small muted" data-testid="admin-name">{name}</span><span className="tag tag-outline">{me?.role === 'owner' ? '主管理员' : '普通管理员'}</span>
          <button
            className="btn btn-secondary a-shell-logout"
            data-testid="admin-logout"
            onClick={async () => { try { await adminApi.logout() } catch { /* 退出失败也回到登录页 */ } toLogin() }}
          >
            退出
          </button>
        </header>
        {me?.has_owner === false && <div className="a-temp-confirm" role="status">还没有指定主管理员，管理员管理功能不可用。请在服务器上双击『创建管理员账号.bat』或运行 create_admin.sh 指定。</div>}
        {!!me?.owner_reset_at && <div className="a-temp-confirm" role="status">主管理员密码于 {new Date(me.owner_reset_at * 1000).toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' }).slice(0, 16)} 在服务器上被重设。如果不是主管理员本人操作，请立即检查服务器。</div>}
        {forced ? <main className="a-main a-owner-forced"><AdminAccount forced currentUsername={name} onSaved={onAccountSaved} onUnauthorized={toLogin} /></main> : <div className="a-shell-body">
          <nav className="a-sidebar" aria-label="后台导航">
            {TABS.map(t => (
              <a
                key={t.id}
                href={`#/${t.id}`}
                className={'a-nav-item' + (tab === t.id ? ' on' : '')}
                data-testid={`nav-${t.id}`}
                aria-current={tab === t.id ? 'page' : undefined}
              >
                {t.t}
              </a>
            ))}
          </nav>
          <main className="a-main">
            {tab === 'overview' && <Overview onUnauthorized={toLogin} />}
            {tab === 'users' && <Users onUnauthorized={toLogin} />}
            {tab === 'logs' && <Logs choices={choices} uids={uids} onUnauthorized={toLogin} drawingNotices={notices} />}
            {tab === 'regwatch' && <RegWatch onUnauthorized={toLogin} />}
            {tab === 'account' && <><AdminAccount currentUsername={name} onSaved={onAccountSaved} onUnauthorized={toLogin} />{me?.role === 'owner' && <UpdatePanel variant="panel" checkFn={adminApi.checkUpdate} versionFn={fetchAppVersion} onUnauthorized={toLogin} />}{me?.role === 'owner' && me.has_owner && <AdminManagement currentUsername={name} onUnauthorized={toLogin} />}</>}
          </main>
        </div>}
      </div>
    </LightboxProvider>
  )
}
