// 项目成员弹窗（阶段 5，画板 S5Members Ⓐ）：成员列表；所有者可按用户名添加、移除；成员可退出项目。
// 接口见 docs/检索模块设计.md 第 7.14 节；错误一律显示后端的 detail（user_not_found 用画板文案）；不是所有者不显示添加与移除。
import { useCallback, useEffect, useState } from 'react'
import { ApiError, addMember, getMembers, leaveProject, removeMember } from '../api'
import { Avatar } from '../collab'
import { fmtMD } from '../format'
import type { Member } from '../types'
import { Dlg } from './ProjectDialogs'
import { IconX } from './Icons'

const NOT_FOUND = '没有这个用户。请让对方先注册，再把用户名告诉你。'
const LEAVE_TEXT = '退出后这个项目从你的左栏消失。你上传的图纸留在项目里，其他成员照常可用；你在项目里的规范检索窗口移出项目、仍归你自己。'

export function MembersDialog({ projectId, projectName, role, demo, meUid, onClose, onChanged, onLeft, onUnauthorized }: {
  projectId: string; projectName: string
  /** 我在这个项目里的身份：所有者可管理，成员只能查看与退出 */
  role: 'owner' | 'member'
  demo?: boolean
  meUid: string
  onClose: () => void
  /** 添加 / 移除成员成功后：刷新项目详情与左栏 */
  onChanged: () => void
  /** 退出项目成功后：回到新窗口页并刷新左栏 */
  onLeft: () => void
  onUnauthorized: () => void
}) {
  const [members, setMembers] = useState<Member[] | null>(null)
  const [limit, setLimit] = useState(10)
  const [typed, setTyped] = useState('')
  const [err, setErr] = useState('')
  const [added, setAdded] = useState('')
  const [busy, setBusy] = useState(false)
  const [removing, setRemoving] = useState<Member | null>(null)
  const [leaving, setLeaving] = useState(false)
  const owner = role === 'owner'

  const fail = useCallback((e: unknown, fallback: string) => {
    if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
    setErr(e instanceof Error ? e.message : fallback)
  }, [onUnauthorized])
  const load = useCallback(async () => {
    try { const d = await getMembers(projectId); setMembers(d.members); setLimit(d.limit) } catch (e) { fail(e, '没有读取到成员，请重试') }
  }, [projectId, fail])
  useEffect(() => { void load() }, [load])

  const add = async () => {
    const name = typed.trim()
    if (!name || busy) return
    setBusy(true); setErr(''); setAdded('')
    try {
      await addMember(projectId, name)
      setTyped(''); setAdded(name)
      await load(); onChanged()
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.status === 403 && e.code === 'demo_project') setErr('示例项目不能添加成员')
      else if (e instanceof ApiError && e.code === 'user_not_found') setErr(NOT_FOUND)
      else setErr(e instanceof Error ? e.message : '没有添加成功，请重试')
    } finally { setBusy(false) }
  }
  const remove = async () => {
    if (!removing || busy) return
    setBusy(true); setErr(''); setAdded('')
    try { await removeMember(projectId, removing.uid); setRemoving(null); await load(); onChanged() }
    catch (e) { setRemoving(null); fail(e, '没有移除成功，请重试') } finally { setBusy(false) }
  }
  const leave = async () => {
    if (busy) return
    setBusy(true); setErr('')
    try { await leaveProject(projectId); onLeft() } catch (e) { setLeaving(false); fail(e, '没有退出成功，请重试') } finally { setBusy(false) }
  }

  const meta = (m: Member) => (m.role === 'owner' ? `创建项目 · ${fmtMD(m.created_at)}` : `${m.added_by ?? '所有者'} 于 ${fmtMD(m.created_at)} 加入`)
  return (
    <Dlg label="项目成员" testId="members-dialog" onEsc={onClose} width={520}>
      <div className="mb-head">
        <h2 className="grow" data-testid="members-title">项目成员</h2>
        <button type="button" className="btn btn-secondary btn-icon btn-quiet" aria-label="关闭" data-testid="members-close" onClick={onClose}><IconX size={16} /></button>
      </div>
      <p className="small muted" data-testid="members-project">{projectName} · {members ? `${members.length} / ${limit} 人` : '读取中……'}</p>

      {owner && !demo && (
        <div className="mb-add">
          <form className="mb-add-row" onSubmit={e => { e.preventDefault(); void add() }}>
            <label className="grow"><span className="sr-only">对方的用户名</span>
              <input className={'input' + (err ? ' err' : '')} placeholder="输入对方的用户名" value={typed} maxLength={40} autoComplete="off" data-testid="member-input"
                onChange={e => { setTyped(e.target.value); setErr(''); setAdded('') }} />
            </label>
            <button type="submit" className="btn btn-primary" data-testid="member-add" disabled={busy || !typed.trim()}>添加</button>
          </form>
          {err && <span role="alert" className="small mb-err" data-testid="member-error">{err}</span>}
          {added && <span role="status" className="small mb-ok" data-testid="member-added">已加入。对方左栏会出现这个项目。</span>}
        </div>
      )}
      {!owner && err && <span role="alert" className="small mb-err" data-testid="member-error">{err}</span>}

      <ul className="mb-list" data-testid="member-list">
        {(members ?? []).map(m => (
          <li className="mb-row" key={m.uid} data-testid="member-row" data-uid={m.uid} data-role={m.role}>
            <Avatar name={m.username} size="lg" />
            <span className="grow mb-name">
              <span data-testid="member-name">{m.username}{m.uid === meUid && <span className="small muted">（你）</span>}</span>
              <span className="small muted">{meta(m)}</span>
            </span>
            <span className={'small mb-role' + (m.role === 'owner' ? ' is-owner' : '')} data-testid="member-role">{m.role === 'owner' ? '所有者' : '成员'}</span>
            {owner && m.role !== 'owner' && (
              <button type="button" className="btn btn-secondary mb-remove" data-testid="member-remove" aria-label={`移除 ${m.username}`} disabled={busy} onClick={() => { setRemoving(m); setErr(''); setAdded('') }}>移除</button>
            )}
          </li>
        ))}
      </ul>

      {removing && (
        <div role="alert" className="mb-confirm" data-testid="member-remove-confirm">
          <span>移除 {removing.username} 后，他不能再访问这个项目；他上传的图纸留在项目里，他在项目里的规范检索窗口移出项目、仍归他自己。</span>
          <div className="mb-confirm-btns">
            <button type="button" className="btn btn-secondary" data-testid="member-remove-cancel" onClick={() => setRemoving(null)}>取消</button>
            <button type="button" className="btn mb-danger" data-testid="member-remove-ok" disabled={busy} onClick={() => void remove()}>确定移除</button>
          </div>
        </div>
      )}

      <p className="small muted mb-note" data-testid="members-note">{demo ? '示例项目仅自己试用，不能添加成员。' : '成员可以上传图纸、确认功能格局、改边界、评论、改项目信息与项目记忆、给核对口径；只能撤销自己给的口径、删除自己上传的图纸。添加、移除成员和删除项目只有所有者能做。'}</p>

      {!owner && !leaving && <div className="mb-leave"><button type="button" className="btn mb-danger-outline" data-testid="member-leave" onClick={() => setLeaving(true)}>退出项目</button></div>}
      {!owner && leaving && (
        <div role="alert" className="mb-confirm" data-testid="member-leave-confirm">
          <span>{LEAVE_TEXT}</span>
          <div className="mb-confirm-btns">
            <button type="button" className="btn btn-secondary" data-testid="member-leave-cancel" onClick={() => setLeaving(false)}>取消</button>
            <button type="button" className="btn mb-danger" data-testid="member-leave-ok" disabled={busy} onClick={() => void leave()}>确定退出</button>
          </div>
        </div>
      )}
    </Dlg>
  )
}
