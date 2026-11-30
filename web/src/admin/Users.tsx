import { useCallback, useEffect, useState } from 'react'
import { adminApi, type Choices, type Tags, type UserRow } from './api'
import { LIB_STATUS, RatioView, fmtDate, fmtTime } from './ui'

const EMPTY: Tags = { major: '', years: '', org: '' }

function TagSelects({ value, onChange, choices, testPrefix }: { value: Tags; onChange: (t: Tags) => void; choices: Choices; testPrefix: string }) {
  const sel = (key: keyof Tags, label: string, opts: string[]) => (
    <label>{label}
      <select value={value[key]} onChange={e => onChange({ ...value, [key]: e.target.value })} data-testid={`${testPrefix}-${key}`}>
        <option value="">（不填）</option>{opts.map(o => <option key={o}>{o}</option>)}
      </select>
    </label>
  )
  return <>{sel('major', '专业', choices.major)}{sel('years', '从业年限', choices.years)}{sel('org', '单位类型', choices.org)}</>
}

function statusOf(u: UserRow): { label: string; cls: string } {
  if (u.disabled) return { label: '已停用', cls: 'a-status-off' }
  if (u.must_change || u.status === '待改密') return { label: '待改密', cls: 'a-status-warn' }
  return { label: '正常', cls: 'a-status-ok' }
}

/** 用户管理页（画板 Ⓙ AdminUsers.dc.html）：列表、画像标签编辑、生成一次性临时密码、停用 / 恢复。 */
export function Users({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [users, setUsers] = useState<UserRow[] | null>(null)
  const [choices, setChoices] = useState<Choices>({ major: [], years: [], org: [] })
  const [err, setErr] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const [editTags, setEditTags] = useState<Tags>(EMPTY)
  const [confirmReset, setConfirmReset] = useState<UserRow | null>(null)
  const [tempInfo, setTempInfo] = useState<{ uid: string; username: string; temp_password: string } | null>(null)
  const [busyUid, setBusyUid] = useState<string | null>(null)

  const load = useCallback(() => {
    adminApi.users().then(d => { setUsers(d.users); setChoices(d.choices) }).catch(e => { if (e.status === 401) onUnauthorized(); else setErr(e.message) })
  }, [onUnauthorized])
  useEffect(() => { load() }, [load])

  const fail = (e: { status?: number; message: string }) => { if (e.status === 401) onUnauthorized(); else setErr(e.message) }
  const saveEdit = async (uid: string) => {
    setErr('')
    try { await adminApi.editUser(uid, editTags); setEditing(null); load() } catch (e) { fail(e as Error) }
  }
  const toggle = async (u: UserRow) => {
    setErr('')
    try { await adminApi.setDisabled(u.uid, !u.disabled); load() } catch (e) { fail(e as Error) }
  }
  const doReset = async () => {
    if (!confirmReset || busyUid) return
    const target = confirmReset
    setErr(''); setBusyUid(target.uid)
    try {
      const r = await adminApi.tempPassword(target.uid)
      setTempInfo({ uid: r.uid, username: target.username || target.uid, temp_password: r.temp_password })
      setConfirmReset(null)
      load()
    } catch (e) { fail(e as Error) } finally { setBusyUid(null) }
  }

  return (
    <div className="a-page" data-testid="users-page">
      <div className="a-users-head">
        <h1 className="a-h1">
          用户管理
          {users && <span className="muted num a-h1-count" data-testid="users-count">{users.length} 个账号</span>}
        </h1>
        <span className="small muted">用户自行注册登录；后台只查看、停用与重置密码，不存真实姓名。</span>
      </div>
      {err && <div className="a-error" role="alert">{err}</div>}

      {confirmReset && (
        <div className="a-temp-confirm" role="alertdialog" aria-label="确认重置密码" data-testid="reset-confirm-box">
          <span className="a-temp-msg">
            确认为 <strong>{confirmReset.username || confirmReset.uid}</strong>（<span className="num">{confirmReset.uid}</span>）重置密码？将生成一次性临时密码，对方当前登录立即失效，登录后须改密码并重设密保问题。
          </span>
          <button className="btn a-btn-pri" disabled={busyUid === confirmReset.uid} onClick={doReset} data-testid="reset-confirm">
            {busyUid === confirmReset.uid ? '生成中……' : '确认重置'}
          </button>
          <button className="btn btn-secondary" onClick={() => setConfirmReset(null)} data-testid="reset-cancel">取消</button>
        </div>
      )}

      {tempInfo && (
        <div className="a-temp-banner" role="status" data-testid="temp-password-box">
          <span className="a-temp-msg">
            已为 <strong>{tempInfo.username}</strong> 生成临时密码{' '}
            <strong className="num a-temp-val" data-testid="temp-password-value">{tempInfo.temp_password}</strong>
            ，只显示这一次。对方登录后须改密码并重设密保问题。
          </span>
          <button className="btn a-btn-pri" onClick={() => setTempInfo(null)} data-testid="close-temp">我已转告，关闭</button>
        </div>
      )}

      <div className="a-table-wrap">
        <table className="a-table a-users-table" data-testid="users-table">
          <thead>
            <tr>
              <th>用户名</th>
              <th>用户编号</th>
              <th>画像标签</th>
              <th>注册</th>
              <th>最近使用</th>
              <th>项目</th>
              <th>用量 / 对话</th>
              <th>个人规范库</th>
              <th>状态</th>
              <th style={{ textAlign: 'right', position: 'relative' }}><span className="sr-only" style={{ left: 0, top: 0 }}>操作</span></th>
            </tr>
          </thead>
          <tbody>
            {users?.length === 0 && <tr><td colSpan={10} className="muted">还没有用户账号。用户在登录页自行注册。</td></tr>}
            {users?.map(u => {
              const st = statusOf(u)
              return (
                <tr key={u.uid} className={u.disabled ? 'a-row-off' : ''} data-testid="user-row" data-uid={u.uid}>
                  <td style={{ fontWeight: 600 }} data-testid="user-username">{u.username || '—'}</td>
                  <td className="num nowrap" data-testid="user-uid">{u.uid}</td>
                  <td data-testid="user-tags">
                    {editing === u.uid
                      ? <div className="a-inline"><TagSelects value={editTags} onChange={setEditTags} choices={choices} testPrefix="edit" /></div>
                      : ([u.major, u.years, u.org].filter(Boolean).join(' · ') || <span className="muted">—</span>)}
                  </td>
                  <td className="num muted nowrap">{fmtDate(u.created_at)}</td>
                  <td className="num muted nowrap">{fmtTime(u.last_active)}</td>
                  <td className="num" data-testid="user-projects">{u.projects_count ?? 0}</td>
                  <td>
                    <div className="a-usage-cell">
                      <span className="num small">今日 {u.used_today} · 对话 {u.turns}</span>
                      <span className="small"><RatioView r={u.good_rate} /></span>
                    </div>
                  </td>
                  <td data-testid="user-library">
                    {u.personal_library && u.personal_library.docs > 0 ? (
                      <div className="a-lib">
                        <span className="num" data-testid="user-library-docs"><b>{u.personal_library.docs}</b> 本 · {u.personal_library.pages} 页</span>
                        <span className="small muted num" data-testid="user-library-ocr">OCR {u.personal_library.ocr_pages} 页</span>
                        <span className="small muted" data-testid="user-library-status">
                          {LIB_STATUS.filter(([k]) => u.personal_library!.by_status[k]).map(([k, t]) => `${t} ${u.personal_library!.by_status[k]}`).join('　')}
                        </span>
                      </div>
                    ) : <span className="muted" data-testid="user-library-none">—</span>}
                  </td>
                  <td data-testid="user-status"><span className={`tag a-status-tag ${st.cls}`}>{st.label}</span></td>
                  <td className="nowrap" style={{ textAlign: 'right' }}>
                    {editing === u.uid ? (
                      <><button className="btn btn-primary" onClick={() => saveEdit(u.uid)} data-testid="edit-save">保存</button>{' '}
                        <button className="btn btn-secondary" onClick={() => setEditing(null)}>取消</button></>
                    ) : (
                      <>
                        <button className="btn btn-ghost a-act-btn" onClick={() => { setEditing(u.uid); setEditTags({ major: u.major, years: u.years, org: u.org }) }} data-testid="edit-tags">编辑标签</button>
                        <button className="btn btn-ghost a-act-btn" onClick={() => { setConfirmReset(u); setTempInfo(null) }} data-testid="reset-password">重置密码</button>
                        <button
                          className={'btn btn-ghost a-act-btn ' + (u.disabled ? 'a-act-pass' : 'a-act-danger')}
                          onClick={() => toggle(u)}
                          data-testid="toggle-user"
                        >
                          {u.disabled ? '恢复' : '停用'}
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}
