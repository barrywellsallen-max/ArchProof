// 阶段 2 的对话框：新建 / 编辑项目（画板 Projects、ProjectEdit）、删除项目确认（Delete）、移入项目时的信息差异、删除窗口确认。
// 接口见 api.ts；错误一律显示后端的 detail（ApiError.message），不在前端改写。
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ApiError, deleteProject, getProject, mismatchDiffs, createProject, patchProject, staleOf } from '../api'
import { StaleDialog } from '../collab'
import { PROJECT_FIELDS, type InfoDiff, type ProjectDetail, type ProjectInfoValues } from '../types'

export function Dlg({ label, testId, onEsc, danger, children, width = 600, role = 'dialog' }: { label: string; testId: string; onEsc: () => void; danger?: boolean; children: ReactNode; width?: number; role?: 'dialog' | 'alertdialog' }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onEsc() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onEsc])
  return (
    <div className="pd-backdrop">
      <div className={'pd-dialog' + (danger ? ' danger' : '')} role={role} aria-label={label} data-testid={testId} style={{ maxWidth: width }}>{children}</div>
    </div>
  )
}

const INFO_LABEL: Record<(typeof PROJECT_FIELDS)[number], { label: string; ph: string }> = {
  建筑类型: { label: '建筑类型', ph: '如 住宅、办公楼' },
  建筑高度: { label: '建筑高度（m）', ph: '如 54' },
  层数: { label: '层数', ph: '如 18' },
  用地性质: { label: '用地性质', ph: '如 居住用地' },
  所在地区: { label: '所在地区', ph: '如 杭州' },
  耐火等级: { label: '耐火等级', ph: '一级 / 二级' },
}

/** 新建项目（project 为空）/ 项目编辑（project 为 {id}）：名称必填，说明与 6 项项目信息选填；后端 400 时在表单里显示 detail。 */
export function ProjectFormDialog({ project, onClose, onSaved, onUnauthorized }: {
  project?: { id: string } | null
  onClose: () => void
  onSaved: (p: ProjectDetail) => void
  onUnauthorized: () => void
}) {
  const edit = !!project
  const [loading, setLoading] = useState(edit)
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')
  const [info, setInfo] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  // 阶段 5：成员只能改项目信息（名称与说明只有所有者）；提交带 base_updated_at（页面上项目的 updated_at），别人已改过项目信息 → 409 stale_version
  const [isMember, setIsMember] = useState(false)
  const [base, setBase] = useState<number | undefined>(undefined)
  const [orig, setOrig] = useState<Record<string, string> | null>(null)
  const [stale, setStale] = useState<{ by: string; message: string } | null>(null)
  const [staleBusy, setStaleBusy] = useState(false)
  const name0 = useRef<string | null>(null)
  const desc0 = useRef<string | null>(null)
  const infoOf = (d: ProjectDetail) => Object.fromEntries(PROJECT_FIELDS.map(f => [f, d.info?.[f] != null ? String(d.info[f]) : '']))

  useEffect(() => {
    if (!project) return
    let alive = true
    getProject(project.id).then(d => {
      if (!alive) return
      setName(d.name); setDesc(d.description || ''); name0.current = d.name; desc0.current = d.description || ''
      setInfo(infoOf(d)); setOrig(infoOf(d)); setBase(d.updated_at); setIsMember(d.role === 'member')
      setLoading(false)
    }).catch(e => {
      if (e instanceof ApiError && e.status === 401) onUnauthorized()
      else if (alive) { setErr(e instanceof Error ? e.message : '没有读取到项目信息，请重试'); setLoading(false) }
    })
    return () => { alive = false }
  }, [project, onUnauthorized])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy || loading || !name.trim()) return
    setBusy(true); setErr('')
    // 项目信息提交全部 6 个字段（后端整体替换）：没填的不传，等于清除
    const values: ProjectInfoValues = {}
    for (const f of PROJECT_FIELDS) { const v = (info[f] ?? '').trim(); if (v) values[f] = v }
    const body = { name: name.trim(), description: desc.trim(), info: values }
    try {
      const saved = project
        ? await patchProject(project.id, isMember ? { info: values, ...(base != null ? { base_updated_at: base } : {}) } : { ...body, ...(base != null ? { base_updated_at: base } : {}) })
        : await createProject(body)
      onSaved(saved)
    } catch (ex) {
      if (ex instanceof ApiError && ex.status === 401) { onUnauthorized(); return }
      const st = staleOf(ex)
      if (st) { setStale(st); setBusy(false); return }
      setErr(ex instanceof Error ? ex.message : '没有保存成功，请重试')
      setBusy(false)
    }
  }

  /** 刷新查看对方的修改：重新读项目，你改过的字段保留你的值，没改过的字段换成最新值 */
  const refreshStale = async () => {
    if (!project) return
    setStaleBusy(true)
    try {
      const d = await getProject(project.id)
      const oldName = name0.current, oldDesc = desc0.current
      const fresh = infoOf(d)
      setInfo(cur => Object.fromEntries(PROJECT_FIELDS.map(f => [f, orig && (cur[f] ?? '') !== (orig[f] ?? '') ? cur[f] ?? '' : fresh[f]])))
      setOrig(fresh); setBase(d.updated_at); name0.current = d.name; desc0.current = d.description || ''
      if (!isMember) { setName(n => (n === (oldName ?? n) ? d.name : n)); setDesc(x => (x === (oldDesc ?? x) ? d.description || '' : x)) }
      setStale(null)
    } catch (ex) {
      if (ex instanceof ApiError && ex.status === 401) { onUnauthorized(); return }
      setStale(null); setErr(ex instanceof Error ? ex.message : '没有刷新成功，请重试')
    } finally { setStaleBusy(false) }
  }

  return (
    <>
    <Dlg label={edit ? '项目编辑' : '新建项目'} testId="project-dialog" onEsc={stale ? () => undefined : onClose}>
      <form className="pd-form" onSubmit={submit}>
        <h2>{edit ? '项目编辑' : '新建项目'}</h2>
        <label className="pd-f"><span className="k">项目名称</span>
          <input className="input" value={name} maxLength={40} autoFocus disabled={loading || isMember} data-testid="pf-name" aria-required="true" onChange={ev => setName(ev.target.value)} /></label>
        <label className="pd-f"><span className="k">项目说明（选填）</span>
          <textarea className="input" rows={2} maxLength={200} value={desc} disabled={loading || isMember} style={{ resize: 'none' }} data-testid="pf-desc" onChange={ev => setDesc(ev.target.value)} /></label>
        {isMember && <p className="small muted" data-testid="pf-member-note">项目名称与说明只有所有者可以修改；你可以修改下面的项目信息。</p>}
        <div className="pd-f">
          <span className="k">项目信息（选填）</span>
          <div className="pd-grid">
            {PROJECT_FIELDS.map(f => (
              <label className="pd-f" key={f}><span className="small muted">{INFO_LABEL[f].label}</span>
                <input className="input" value={info[f] ?? ''} placeholder={INFO_LABEL[f].ph} maxLength={30} disabled={loading} data-testid={`pf-info-${f}`}
                  onChange={ev => setInfo({ ...info, [f]: ev.target.value })} /></label>
            ))}
          </div>
        </div>
        {err && <div className="pd-err" role="alert" data-testid="pf-error">{err}</div>}
        <div className="pd-actions">
          <button type="button" className="btn btn-secondary pd-btn" data-testid="pf-cancel" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary pd-btn" data-testid="pf-submit" disabled={busy || loading || !name.trim()}>{edit ? '保存' : '创建项目'}</button>
        </div>
      </form>
    </Dlg>
    {stale && <StaleDialog kind="project" by={stale.by} message={stale.message} busy={staleBusy} onCancel={() => setStale(null)} onRefresh={() => void refreshStale()} />}
    </>
  )
}

/** 删除项目确认（画板 ⑦）：数字取 GET /api/projects/{id}；输入项目名称（或点"一键填入名称"）一致后才能删。 */
export function DeleteProjectDialog({ project, onClose, onDeleted, onUnauthorized }: {
  project: { id: string; name: string }
  onClose: () => void
  onDeleted: (id: string) => void
  onUnauthorized: () => void
}) {
  const [detail, setDetail] = useState<ProjectDetail | null>(null)
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  useEffect(() => {
    let alive = true
    getProject(project.id).then(d => { if (alive) setDetail(d) }).catch(e => { if (e instanceof ApiError && e.status === 401) onUnauthorized() })
    return () => { alive = false }
  }, [project.id, onUnauthorized])

  const qa = detail?.windows.filter(w => w.kind !== 'drawing').length ?? 0
  const dr = detail?.windows.filter(w => w.kind === 'drawing').length ?? 0
  const versions = detail?.drawings.reduce((n, d) => n + (d.revision || 1), 0) ?? 0
  const ok = typed === project.name
  const confirm = async () => {
    if (!ok || busy) return
    setBusy(true); setErr('')
    try { await deleteProject(project.id); onDeleted(project.id) }
    catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setErr(e instanceof Error ? e.message : '没有删除成功，请重试')
      setBusy(false)
    }
  }
  return (
    <Dlg label="删除项目" testId="delete-project-dialog" onEsc={onClose} danger width={560}>
      <h2 data-testid="dp-title">删除项目「{project.name}」？</h2>
      <p style={{ fontSize: 14 }}>将同时删除，<strong>删除后无法恢复</strong>：</p>
      {detail ? (
        <ul className="pd-list" data-testid="dp-list">
          <li data-testid="dp-windows">{qa + dr} 个窗口（规范检索 {qa}、图纸自查 {dr}）及其中的对话</li>
          <li data-testid="dp-drawings">图纸检查结果 {versions} 版（含复查对比与修订清单）</li>
          {Array.isArray(detail.memories) && <li data-testid="dp-memories">项目信息与项目记忆 {detail.memories.length} 条</li>}
          {detail.shared && <li data-testid="dp-shared">项目里其他成员上传的图纸也会一起删除</li>}
        </ul>
      ) : <div className="small muted" role="status">正在读取……</div>}
      <div className="pd-f">
        <label htmlFor="confirm-name" className="k">输入项目名称以确认</label>
        <div className="pd-row">
          <input id="confirm-name" className="input" value={typed} placeholder={project.name} data-testid="dp-name-input" onChange={e => setTyped(e.target.value)} />
          <button type="button" className="btn btn-secondary pd-btn-sm" data-testid="dp-fill" onClick={() => setTyped(project.name)}>一键填入名称</button>
        </div>
      </div>
      {err && <div className="pd-err" role="alert" data-testid="dp-error">{err}</div>}
      <div className="pd-actions">
        <button className="btn btn-secondary pd-btn" data-testid="dp-cancel" onClick={onClose}>取消</button>
        <button className="btn pd-btn pd-danger" data-testid="dp-confirm" disabled={!ok || busy} onClick={confirm}>删除项目</button>
      </div>
    </Dlg>
  )
}

const show = (v: string | number | null | undefined) => (v === null || v === undefined || v === '' ? '—' : String(v))

/** 移入项目时窗口与项目的项目信息不一致（后端 409 info_mismatch）：显示差异，用户二选一后再调一次。 */
export function MismatchDialog({ projectName, diffs, error, busy, onChoose, onCancel }: {
  projectName: string
  diffs: InfoDiff[]
  error: string
  busy: boolean
  onChoose: (c: 'use_project' | 'keep') => void
  onCancel: () => void
}) {
  return (
    <Dlg label="项目信息不一致" testId="mismatch-dialog" onEsc={onCancel} width={560}>
      <h2 style={{ fontSize: 20 }}>窗口里的项目信息与「{projectName}」不一致</h2>
      <p style={{ fontSize: 14, lineHeight: 1.7 }}>移入后这个窗口与项目里的其他窗口共用项目信息。请选择：按项目信息修改，或保持窗口里的内容不变（左栏会标注“项目信息不一致”）。</p>
      <table className="pd-table" data-testid="mm-table">
        <thead><tr><th>字段</th><th>窗口里的值</th><th>项目里的值</th></tr></thead>
        <tbody>{diffs.map(d => <tr key={d.field} data-testid="mm-row"><td>{d.field}</td><td className="num">{show(d.window_value)}</td><td className="num">{show(d.project_value)}</td></tr>)}</tbody>
      </table>
      {error && <div className="pd-err" role="alert" data-testid="mm-error">{error}</div>}
      <div className="pd-actions">
        <button className="btn btn-secondary pd-btn" data-testid="mm-cancel" disabled={busy} onClick={onCancel}>取消</button>
        <button className="btn btn-secondary pd-btn" data-testid="mm-keep" disabled={busy} onClick={() => onChoose('keep')}>保持不变</button>
        <button className="btn btn-primary pd-btn" data-testid="mm-use-project" disabled={busy} onClick={() => onChoose('use_project')}>按项目信息修改</button>
      </div>
    </Dlg>
  )
}

/** 删除窗口确认；图纸窗口的文案写明"检查结果与图纸文件一并删除"；409 drawing_running 等错误显示后端 detail。 */
export function DeleteWindowDialog({ title, drawing, error, busy, onConfirm, onCancel }: {
  title: string; drawing: boolean; error: string; busy: boolean; onConfirm: () => void; onCancel: () => void
}) {
  return (
    <Dlg label="删除窗口" testId="delete-window-dialog" onEsc={onCancel} danger width={480}>
      <h2 style={{ fontSize: 20 }} data-testid="dw-title">删除窗口「{title}」？</h2>
      <p style={{ fontSize: 14, lineHeight: 1.75 }} data-testid="dw-text">
        {drawing ? '窗口里的对话、检查结果与图纸文件一并删除，删除后无法恢复。' : '窗口里的对话将被删除，删除后无法恢复。'}
      </p>
      {error && <div className="pd-err" role="alert" data-testid="dw-error">{error}</div>}
      <div className="pd-actions">
        <button className="btn btn-secondary pd-btn" data-testid="dw-cancel" disabled={busy} onClick={onCancel}>取消</button>
        <button className="btn pd-btn pd-danger" data-testid="dw-confirm" disabled={busy} onClick={onConfirm}>删除窗口</button>
      </div>
    </Dlg>
  )
}

export { mismatchDiffs }
