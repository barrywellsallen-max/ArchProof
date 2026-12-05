// 个人中心（画板 Account.dc.html，在线）与本地版设置（画板 LocalSettings.dc.html，本地）：都不显示左栏，左上"返回应用"。
// 在线：分区"账号"（改密码、改密保、退出）与"项目管理"；本地：分区"API Key"与"项目管理"。阶段 2 任务 ⑤ 起两处都有"记忆管理"分区（项目表、导出、导入、窗口记忆入口）。
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { ApiError, changePassword, getProject, setSecq } from '../api'
import { IconBack } from '../components/Icons'
import { MemoryManagement } from '../components/MemoryManagement'
import { RefreshButton } from '../components/RefreshButton'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../panelCache'
import type { Me, ProjectDetail, SidebarProject, SidebarWindow } from '../types'
import { AppearanceSettings } from '../components/AppearanceSettings'
import { Settings } from './Settings'

/** 密保问题预设：与登录页（Login.tsx）一致；登录页是任务 ① 的成果，这里复制一份而不去改它 */
const PRESET_QUESTIONS = ['你第一份工作所在的设计院叫什么？', '你本科毕业设计的题目是什么？', '你小学班主任的姓氏是什么？'] as const
const CUSTOM_OPTION = '自定义问题…'

type Tab = { id: string; label: string }

function PageFrame({ testId, title, tabs, tab, onTab, onBack, badge, children }: {
  testId: string; title: string; tabs: Tab[]; tab: string; onTab: (id: string) => void; onBack: () => void; badge?: string; children: ReactNode
}) {
  return (
    <div className="acc" data-testid={testId}>
      <header className="acc-top">
        <button className="btn btn-secondary" data-testid="acc-back" onClick={onBack}><IconBack />返回应用</button>
        <span className="acc-brand">筑查 <span className="brand-en">ArchProof</span></span>
        {badge && <span className="tag tag-grey" data-testid="acc-badge">{badge}</span>}
      </header>
      <main className="acc-main">
        <div className="acc-wrap">
          <nav className="acc-nav" aria-label={title}>
            <h1>{title}</h1>
            {tabs.map(t => (
              <button key={t.id} className={'acc-tab' + (tab === t.id ? ' on' : '')} aria-current={tab === t.id ? 'true' : undefined} data-testid={`acc-tab-${t.id}`} onClick={() => onTab(t.id)}>{t.label}</button>
            ))}
          </nav>
          <div className="acc-content">{children}</div>
        </div>
      </main>
    </div>
  )
}

const md = (ts: number) => {
  try { return new Date(ts * 1000).toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit', timeZone: 'Asia/Shanghai' }) } catch { return '' }
}

/** 项目管理表：项目 / 窗口 / 图纸 / 记忆 / 最近使用 / 操作；编辑、删除、新建与左栏共用 Workspace 里的对话框。 */
export function ProjectManagement({ projects, onNew, onEdit, onDelete, onUnauthorized }: {
  projects: SidebarProject[]
  onNew: () => void
  onEdit: (p: { id: string; name: string }) => void
  onDelete: (p: { id: string; name: string }) => void
  onUnauthorized: () => void
}) {
  const readCached = useCallback((list: SidebarProject[]) => {
    const map: Record<string, ProjectDetail> = {}
    for (const p of list) {
      const d = getPanelCache<ProjectDetail>(panelKeys.project(p.id))
      if (d) map[p.id] = d
    }
    return map
  }, [])
  const [details, setDetails] = useState<Record<string, ProjectDetail>>(() => readCached(projects))
  const [refreshing, setRefreshing] = useState(false)
  const [refreshErr, setRefreshErr] = useState('')
  const key = projects.map(p => `${p.id}:${p.updated_at}:${p.windows.length}`).join('|')
  useEffect(() => {
    let alive = true
    const cached = readCached(projects)
    if (Object.keys(cached).length > 0) setDetails(prev => ({ ...prev, ...cached }))
    Promise.all(projects.map(p => {
      const pk = panelKeys.project(p.id)
      const tok = getPanelToken(pk)
      return getProject(p.id).then(d => ({ d, ch: putPanelCache(pk, d, tok) }))
        .catch(e => { if (e instanceof ApiError && e.status === 401) onUnauthorized(); return null })
    }))
      .then(list => {
        if (!alive) return
        const fresh = list.filter((x): x is { d: ProjectDetail; ch: boolean | null } => !!x && x.ch !== null)
        if (!fresh.length) return
        setDetails(prev => {
          let changed = false
          const next = { ...prev }
          for (const { d, ch } of fresh) {
            if (ch || !prev[d.id]) { next[d.id] = d; changed = true }
          }
          return changed ? next : prev
        })
      })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, onUnauthorized])

  const doRefresh = async () => {
    if (refreshing) return
    setRefreshing(true); setRefreshErr('')
    try {
      const list = await Promise.all(projects.map(p => getProject(p.id)))
      const next: Record<string, ProjectDetail> = {}
      for (const d of list) {
        setPanelCache(panelKeys.project(d.id), d)
        next[d.id] = d
      }
      setDetails(next)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setRefreshErr(e instanceof Error ? e.message : '刷新失败，请重试')
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <section className="acc-sec" data-testid="acc-projects">
      <div className="acc-sec-head">
        <div className="panel-head-row">
          <h2>项目管理 <span className="small muted num" style={{ fontWeight: 400 }} data-testid="acc-project-count">{projects.length} 个项目</span></h2>
          <RefreshButton testId="acc-projects-refresh" spinning={refreshing} onClick={() => void doRefresh()} />
        </div>
        <button className="btn btn-primary" data-testid="acc-new-project" onClick={onNew}>＋ 新建项目</button>
      </div>
      {refreshErr && <div className="pd-err" role="alert" data-testid="acc-projects-error">{refreshErr}</div>}
      {projects.length === 0 ? <div className="muted" data-testid="acc-projects-empty">还没有项目。点右上角“新建项目”，或在左栏新建。</div> : (
        <div className="acc-table-wrap">
          <table className="acc-table">
            <thead><tr><th>项目</th><th>窗口</th><th>图纸</th><th>记忆</th><th>最近使用</th><th><span className="sr-only">操作</span></th></tr></thead>
            <tbody>
              {projects.map(p => {
                const d = details[p.id]
                const versions = d ? d.drawings.reduce((n, x) => n + (x.revision || 1), 0) : 0
                return (
                  <tr key={p.id} data-testid="acc-project-row" data-pid={p.id}>
                    <td style={{ fontWeight: 600 }} data-testid="acc-project-name">{p.name}</td>
                    <td className="num" data-testid="acc-project-windows">{d ? d.windows.length : p.windows.length}</td>
                    <td className="num" data-testid="acc-project-drawings">{d ? (d.drawings.length ? `${d.drawings.length} 份${versions > d.drawings.length ? ` · ${versions} 版` : ''}` : '—') : '…'}</td>
                    <td className="num" data-testid="acc-project-memories">{d ? (typeof d.memories_total === 'number' ? `${d.memories_total} 条` : Array.isArray(d.memories) ? `${d.memories.length} 条` : '—') : '…'}</td>
                    <td className="num muted">{md(p.updated_at)}</td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <button className="btn btn-ghost" data-testid="acc-edit" onClick={() => onEdit(p)}>编辑</button>
                      {p.role !== 'member' && <button className="btn btn-ghost" style={{ color: 'var(--c-fail)' }} data-testid="acc-delete" onClick={() => onDelete(p)}>删除</button>}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function PasswordDialog({ onClose, onDone, onUnauthorized }: { onClose: () => void; onDone: () => void; onUnauthorized: () => void }) {
  const [oldPw, setOldPw] = useState('')
  const [newPw, setNewPw] = useState('')
  const [confirmPw, setConfirmPw] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy) return
    if (newPw !== confirmPw) { setErr('两次输入的新密码不一致'); return }
    setBusy(true); setErr('')
    try { await changePassword(oldPw, newPw); onDone() }
    catch (ex) {
      if (ex instanceof ApiError && ex.status === 401 && ex.code !== 'wrong_password') { onUnauthorized(); return }
      setErr(ex instanceof Error ? ex.message : '网络异常，请稍后重试'); setBusy(false)
    }
  }
  return (
    <div className="login-overlay">
      <form className="login-card login-dialog" role="dialog" aria-label="修改密码" onSubmit={submit} data-testid="pw-dialog">
        <h2>修改密码</h2>
        <label className="login-field"><span>旧密码</span>
          <input className="input" type="password" autoFocus autoComplete="current-password" value={oldPw} aria-label="旧密码" data-testid="pw-old" onChange={e => setOldPw(e.target.value)} /></label>
        <label className="login-field"><span>新密码</span>
          <input className="input" type="password" autoComplete="new-password" value={newPw} aria-label="新密码" data-testid="pw-new" onChange={e => setNewPw(e.target.value)} /></label>
        <label className="login-field"><span>确认新密码</span>
          <input className="input" type="password" autoComplete="new-password" value={confirmPw} aria-label="确认新密码" data-testid="pw-confirm" onChange={e => setConfirmPw(e.target.value)} /></label>
        {err && <span className="err" role="alert" data-testid="pw-error">{err}</span>}
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="btn btn-secondary" style={{ flex: 1 }} data-testid="pw-cancel" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" style={{ flex: 1 }} data-testid="pw-submit" disabled={busy || !oldPw || !newPw || !confirmPw}>保存</button>
        </div>
      </form>
    </div>
  )
}

function SecqDialog({ onClose, onDone, onUnauthorized }: { onClose: () => void; onDone: () => void; onUnauthorized: () => void }) {
  const [select, setSelect] = useState<string>(PRESET_QUESTIONS[0])
  const [custom, setCustom] = useState('')
  const [answer, setAnswer] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy) return
    const q = (select === CUSTOM_OPTION ? custom : select).trim()
    if (!q) { setErr('请输入密保问题'); return }
    setBusy(true); setErr('')
    try { await setSecq(q, answer); onDone() }
    catch (ex) {
      if (ex instanceof ApiError && ex.status === 401) { onUnauthorized(); return }
      setErr(ex instanceof Error ? ex.message : '网络异常，请稍后重试'); setBusy(false)
    }
  }
  return (
    <div className="login-overlay">
      <form className="login-card login-dialog" role="dialog" aria-label="修改密保问题" onSubmit={submit} data-testid="secq-dialog">
        <h2>修改密保问题</h2>
        <p className="small muted" style={{ lineHeight: 1.7 }}>忘记密码时回答这个问题即可重置。</p>
        <label className="login-field"><span>密保问题</span>
          <select className="input" aria-label="密保问题" value={select} data-testid="secq-question" onChange={e => setSelect(e.target.value)}>
            {PRESET_QUESTIONS.map(q => <option key={q} value={q}>{q}</option>)}
            <option value={CUSTOM_OPTION}>{CUSTOM_OPTION}</option>
          </select></label>
        {select === CUSTOM_OPTION && (
          <label className="login-field"><span>自定义问题</span>
            <input className="input" value={custom} maxLength={50} placeholder="请输入自定义密保问题（1–50 字）" aria-label="自定义问题" data-testid="secq-custom-question" onChange={e => setCustom(e.target.value)} /></label>
        )}
        <label className="login-field"><span>答案</span>
          <input className="input" autoFocus value={answer} aria-label="答案" data-testid="secq-answer" onChange={e => setAnswer(e.target.value)} /></label>
        {err && <span className="err" role="alert" data-testid="secq-error">{err}</span>}
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="btn btn-secondary" style={{ flex: 1 }} data-testid="secq-cancel" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" style={{ flex: 1 }} data-testid="secq-submit" disabled={busy || !answer.trim() || (select === CUSTOM_OPTION && !custom.trim())}>保存</button>
        </div>
      </form>
    </div>
  )
}

interface ManageProps {
  projects: SidebarProject[]
  /** 未放入项目的窗口（记忆管理里统计窗口记忆） */
  windows: SidebarWindow[]
  onNewProject: () => void
  onEditProject: (p: { id: string; name: string }) => void
  onDeleteProject: (p: { id: string; name: string }) => void
  onUnauthorized: () => void
  onBack: () => void
}

export function AccountPage({ me, onLogout, ...m }: ManageProps & { me: Me; onLogout: () => void }) {
  const [tab, setTab] = useState('account')
  const [dialog, setDialog] = useState<'none' | 'pw' | 'secq'>('none')
  const [msg, setMsg] = useState('')
  const name = me.username || ''
  const closeDialog = useCallback(() => setDialog('none'), [])
  const created = (me as Me & { created_at?: number }).created_at
  return (
    <PageFrame testId="account-page" title="个人中心" tabs={[{ id: 'account', label: '账号' }, { id: 'appearance', label: '外观' }, { id: 'projects', label: '项目管理' }, { id: 'memory', label: '记忆管理' }]} tab={tab} onTab={setTab} onBack={m.onBack}>
      {tab === 'account' && (
        <section className="acc-sec" data-testid="acc-account">
          <h2>账号</h2>
          {msg && <div className="acc-ok" role="status" data-testid="acc-msg">{msg}</div>}
          <div className="acc-card">
            <span className="sb-avatar sb-avatar-lg" aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span>
            <span className="grow acc-who"><span data-testid="acc-username">{name}</span>
              <span className="small muted num" data-testid="acc-meta">{created ? `${md(created)} 注册 · ` : ''}{me.need_secq ? '尚未设置密保问题' : '已设置密保问题'}</span></span>
            <button className="btn btn-secondary" data-testid="acc-change-password" onClick={() => { setMsg(''); setDialog('pw') }}>修改密码</button>
            <button className="btn btn-secondary" data-testid="acc-change-secq" onClick={() => { setMsg(''); setDialog('secq') }}>修改密保问题</button>
            <button className="btn btn-secondary" data-testid="logout" onClick={onLogout}>退出登录</button>
          </div>
        </section>
      )}
      {tab === 'appearance' && <AppearanceSettings />}
      {tab === 'projects' && <ProjectManagement projects={m.projects} onNew={m.onNewProject} onEdit={m.onEditProject} onDelete={m.onDeleteProject} onUnauthorized={m.onUnauthorized} />}
      {tab === 'memory' && <MemoryManagement projects={m.projects} windows={m.windows} onUnauthorized={m.onUnauthorized} />}
      {dialog === 'pw' && <PasswordDialog onClose={closeDialog} onUnauthorized={m.onUnauthorized} onDone={() => { setDialog('none'); setMsg('密码已修改') }} />}
      {dialog === 'secq' && <SecqDialog onClose={closeDialog} onUnauthorized={m.onUnauthorized} onDone={() => { setDialog('none'); setMsg('密保问题已更新') }} />}
    </PageFrame>
  )
}

export function LocalSettingsPage(m: ManageProps) {
  const [tab, setTab] = useState('apikey')
  return (
    <PageFrame testId="settings-shell" title="设置" tabs={[{ id: 'apikey', label: 'API Key' }, { id: 'appearance', label: '外观' }, { id: 'projects', label: '项目管理' }, { id: 'memory', label: '记忆管理' }]} tab={tab} onTab={setTab} onBack={m.onBack} badge="本地版 · 只在这台电脑上使用">
      {tab === 'apikey' && <Settings />}
      {tab === 'appearance' && <AppearanceSettings />}
      {tab === 'projects' && <ProjectManagement projects={m.projects} onNew={m.onNewProject} onEdit={m.onEditProject} onDelete={m.onDeleteProject} onUnauthorized={m.onUnauthorized} />}
      {tab === 'memory' && <MemoryManagement projects={m.projects} windows={m.windows} onUnauthorized={m.onUnauthorized} />}
    </PageFrame>
  )
}
