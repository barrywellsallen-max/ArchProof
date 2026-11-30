import { useCallback, useEffect, useRef, useState } from 'react'
import { AdminError, adminApi, type AdminRow, type AuditRow } from './api'

/** 管理员账号页统一使用上海时区，避免日期重复。 */
function accountTime(value: number | null): string {
  return value ? new Date(value * 1000).toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' }).slice(0, 16) : '—'
}

const ACTIONS: Record<string, string> = { auto_owner: '自动指定主管理员', create_owner: '创建主管理员', add: '添加管理员', disable: '停用管理员', enable: '恢复管理员', 'reset-password': '重设密码', delete: '删除管理员', passwd: '命令行修改密码', reset_owner: '重设主管理员密码', designate_owner: '指定主管理员', rename_account: '修改账号名', change_password: '修改密码' }
type Operation = { action: string; username: string }

function ManageDialog({ operation, close, refreshed, onUnauthorized }: { operation: Operation; close: () => void; refreshed: () => void; onUnauthorized: () => void }) {
  const [username, setUsername] = useState(operation.username)
  const [password, setPassword] = useState('')
  const [temp, setTemp] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const action = operation.action
  const sensitive = ['add', 'reset-password', 'delete'].includes(action)
  useEffect(() => {
    const escape = (e: KeyboardEvent) => { if (e.key === 'Escape' && !busy) { e.preventDefault(); close() } }
    document.addEventListener('keydown', escape)
    return () => document.removeEventListener('keydown', escape)
  }, [busy, close])
  useEffect(() => {
    if (!busy) ref.current?.querySelector<HTMLElement>('input,button')?.focus()
  }, [busy, temp])
  useEffect(() => {
    const previous = document.activeElement as HTMLElement
    ref.current?.querySelector<HTMLElement>('input,button')?.focus()
    return () => previous?.focus()
  }, [])
  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); if (busy) return
    setBusy(true); setErr('')
    try {
      const result = await adminApi.manageAdmin(action, username, password)
      setPassword(''); refreshed()
      if (result.temp_password) setTemp(result.temp_password); else close()
    } catch (e) {
      if (e instanceof AdminError && e.code === 'unauthorized') onUnauthorized()
      else setErr(e instanceof Error ? e.message : '操作失败，请重试')
    } finally { setBusy(false) }
  }
  return <div className="backdrop a-owner-backdrop"><div ref={ref} className="a-login-card a-owner-dialog" role="dialog" aria-modal="true" aria-label={ACTIONS[action]} onKeyDown={e => {
    if (e.key === 'Escape' && !busy) { e.preventDefault(); close() }
    if (e.key === 'Tab') {
      const nodes = Array.from(ref.current!.querySelectorAll<HTMLElement>('input:not(:disabled),button:not(:disabled)'))
      const first = nodes[0], last = nodes[nodes.length - 1]
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus() }
      if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus() }
    }
  }}>
    <h2>{ACTIONS[action]}</h2>
    {temp ? <><p>用户名：{username}</p><strong className="num a-temp-val" data-testid="admin-temp-password">{temp}</strong><p>临时密码只显示这一次，请转告对方；对方首次登录必须修改密码</p><div className="a-owner-actions"><button className="btn btn-secondary" onClick={async () => { try { await navigator.clipboard.writeText(temp); setCopied(true) } catch { setErr('复制失败，请手动复制') } }}>{copied ? '已复制' : '复制'}</button><button autoFocus className="btn a-btn-pri" onClick={close}>我已转告，关闭</button></div>{err && <p role="alert">{err}</p>}</> :
      <form onSubmit={submit} className="a-owner-form">
        {action === 'add' ? <label className="a-field">用户名<input className="a-field-input" disabled={busy} value={username} onChange={e => setUsername(e.target.value)} autoComplete="off" required /></label> : <p>确认{ACTIONS[action]}：<strong>{username}</strong>？{action === 'delete' ? '删除后不能恢复，对方会立即退出登录' : action === 'reset-password' ? '对方会立即退出登录' : ''}</p>}
        {sensitive && <label className="a-field">你的当前密码<input className="a-field-input" type="password" autoComplete="off" disabled={busy} value={password} onChange={e => setPassword(e.target.value)} required /></label>}
        {err && <div className="a-error" role="alert">{err}</div>}
        <div className="a-owner-actions"><button className="btn btn-secondary" disabled={busy} type="button" onClick={close}>取消</button><button className={'btn ' + (action === 'delete' ? 'a-act-danger' : 'a-btn-pri')} disabled={busy} type="submit">{busy ? '提交中……' : '确认'}</button></div>
      </form>}
  </div></div>
}

export function AdminManagement({ currentUsername, onUnauthorized }: { currentUsername: string; onUnauthorized: () => void }) {
  const [admins, setAdmins] = useState<AdminRow[]>([])
  const [audit, setAudit] = useState<AuditRow[]>([])
  const [limit, setLimit] = useState(50)
  const [err, setErr] = useState('')
  const [operation, setOperation] = useState<Operation | null>(null)
  const load = useCallback(() => {
    Promise.all([adminApi.admins(), adminApi.audit(limit)]).then(([a, b]) => { setAdmins(a.admins); setAudit(b.audit); setErr('') }).catch(e => { if (e.code === 'unauthorized') onUnauthorized(); else setErr(e.message) })
  }, [limit, onUnauthorized])
  useEffect(load, [load])
  return <section className="a-page a-owner-management" aria-label="管理员管理">
    <div className="a-owner-heading"><h2>管理员列表</h2><button className="btn a-btn-pri" onClick={() => setOperation({ action: 'add', username: '' })}>添加管理员</button></div>
    {err && <div className="a-error" role="alert">{err}</div>}
    <div className="a-table-wrap"><table className="a-table" aria-label="管理员列表"><thead><tr>{['用户名', '角色', '状态', '创建时间', '最近登录', '操作'].map(t => <th key={t}>{t}</th>)}</tr></thead><tbody>{admins.map(a => <tr key={a.username} className={a.disabled ? 'a-row-off' : ''}><td>{a.username}</td><td>{a.username === currentUsername ? '主管理员（你）' : a.role === 'owner' ? '主管理员' : '普通管理员'}</td><td>{a.disabled ? '停用' : a.must_change_password ? '待改密码' : '可用'}</td><td>{accountTime(a.created_at)}</td><td>{accountTime(a.last_login_at)}</td><td><div className="a-owner-actions">{a.username !== currentUsername && a.role !== 'owner' && [a.disabled ? 'enable' : 'disable', 'reset-password', 'delete'].map(action => <button key={action} className={'btn btn-ghost ' + (action === 'delete' ? 'a-act-danger' : '')} onClick={() => setOperation({ action, username: a.username })}>{action === 'enable' ? '恢复' : action === 'disable' ? '停用' : action === 'delete' ? '删除' : '重设密码'}</button>)}</div></td></tr>)}</tbody></table></div>
    <h2 className="a-owner-audit-title">操作记录</h2><div className="a-table-wrap"><table className="a-table" aria-label="操作记录"><thead><tr>{['时间', '操作人', '动作', '对象', '说明'].map(t => <th key={t}>{t}</th>)}</tr></thead><tbody>{audit.map(a => <tr key={a.id}><td>{accountTime(a.created_at)}</td><td>{a.actor}</td><td>{ACTIONS[a.action] ?? a.action}</td><td>{a.target}</td><td>{a.detail || '—'}</td></tr>)}</tbody></table></div>{limit < 200 && audit.length >= 50 && <button className="btn btn-secondary a-owner-more" onClick={() => setLimit(200)}>更多</button>}
    {operation && <ManageDialog operation={operation} close={() => setOperation(null)} refreshed={load} onUnauthorized={onUnauthorized} />}
  </section>
}
