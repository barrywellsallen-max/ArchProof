import { useRef, useState } from 'react'
import { PROJECT_FIELDS, type ProjectInfo, type ProjectUpdate } from '../types'
import { fieldValue } from '../format'

const HINTS: Record<string, string> = {
  建筑类型: '如 住宅、办公楼', 建筑高度: '单位：米，如 54', 层数: '如 18，或 地下2层',
  用地性质: '如 居住用地', 所在地区: '如 上海、夏热冬冷地区', 耐火等级: '一级 / 二级 / 三级 / 四级',
}

export type Changed = Record<string, ProjectUpdate>

/** 格子内直接编辑，返回值以服务端为准。 */
export function ProjectGrid({ project, changed, turn, onPatch, prefix = 'proj', revision = 0 }: {
  project: ProjectInfo; changed: Changed; turn?: Record<string, string | number | null>
  onPatch: (field: string, value: string | null) => Promise<ProjectInfo>
  prefix?: string; revision?: number
}) {
  return <div className="proj-grid" data-testid={prefix === 'ov' ? 'ov-info-grid' : 'proj-grid'}>{PROJECT_FIELDS.map(f =>
    <Cell key={`${f}:${revision}`} f={f} project={project} ch={changed[f]} tv={turn?.[f]} onPatch={onPatch} prefix={prefix} />)}</div>
}
function Cell({ f, project, ch, tv, onPatch, prefix }: { f: string; project: ProjectInfo; ch?: ProjectUpdate; tv?: string | number | null; prefix: string; onPatch: (f: string, v: string | null) => Promise<ProjectInfo> }) {
  const original = project[f] == null ? '' : String(project[f])
  const [editing, setEditing] = useState(false), [draft, setDraft] = useState(''), [busy, setBusy] = useState(false), [err, setErr] = useState('')
  const lock = useRef(false), active = useRef(false)
  const save = async () => {
    if (!active.current || lock.current) return
    const v = draft.trim()
    if (v === original) { active.current = false; setEditing(false); return }
    if (v && (f === '建筑高度' || f === '层数') && !/[0-9]/.test(v)) { setErr(`没有识别出有效的${f}，请填数字`); return }
    lock.current = true; setBusy(true)
    try {
      await onPatch(f, v || null)
      active.current = false; setEditing(false)
      setErr('')
    } catch (e) { setErr(e instanceof Error ? e.message : '保存失败') }
    finally { lock.current = false; setBusy(false) }
  }
  return <div className={'proj-cell' + (!original ? ' is-empty' : '') + (ch ? ' flash' : '') + (tv != null ? ' is-turn' : '') + (busy ? ' is-saving' : '')} data-testid={`${prefix}-${f}`} data-turn={tv != null ? '1' : undefined}>
    <div className="label"><span>{f}{tv != null ? ' · 本轮' : ch && (ch.原值 == null ? ' · 新记录' : ch.新值 == null ? ' · 已清除' : ' · 已更新')}</span></div>
    {editing ? <input className="proj-input" autoFocus aria-label={`${f}的值`} placeholder={HINTS[f]} value={draft} maxLength={30} readOnly={busy}
      onChange={e => { setDraft(e.target.value); setErr('') }} onBlur={() => { if (!err) void save() }} onKeyDown={e => {
        if (e.nativeEvent.isComposing) return
        if (e.key === 'Enter') { e.preventDefault(); void save() }
        if (e.key === 'Escape') { active.current = false; setEditing(false); setErr('') }
      }} /> : <button type="button" className="proj-value value num" aria-label={`编辑${f}`} disabled={busy} onClick={() => { active.current = true; setDraft(original); setEditing(true); setErr('') }}>
      {tv != null ? <span data-testid={`turn-${f}`}>{fieldValue(f, tv)}<span className="small muted">（项目 {original ? fieldValue(f, project[f]) : '—'}）</span></span> : <>{ch && ch.原值 != null && ch.新值 != null && <span className="old">{String(ch.原值)}</span>}{original ? fieldValue(f, project[f]) : '—'}</>}
    </button>}
    {err && <span className="small proj-error" role="alert">{err}</span>}
  </div>
}

export function projectSummary(project: ProjectInfo): string {
  const parts: string[] = []
  if (project['建筑类型']) parts.push(String(project['建筑类型']))
  if (project['层数'] !== undefined) parts.push(/^[0-9]+$/.test(String(project['层数'])) ? `${project['层数']} 层` : String(project['层数']))
  if (!parts.length && project['建筑高度'] !== undefined) parts.push(`${project['建筑高度']} m`)
  return parts.join(' · ')
}
