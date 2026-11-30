// 改后复查（V0.5，规则文档 docs/图纸自查规则_V0.5.md 第二、三节）：图纸版本切换、"上传修改后的图纸"、复查摘要与逐条复查结论。
// 只按接口字段渲染（result.recheck、task.revisions），前端不自行比较两版结果。
import { useRef, useState } from 'react'
import { ApiError, reviseDrawing } from '../../api'
import { drawingHash, go } from '../../route'
import type { DrawingPremise, DrawingRecheck, DrawingTask, RecheckVerdict } from '../../types'
import { IconChevron } from '../Icons'
import { useLocalMode } from '../../localMode'
import { formatClock } from './common'

/** 复查结论的颜色：已解决绿；无法对应蓝；本次新增红；仍存在、档位变化沿用中性色。
 *  V0.5.1 取消"需确认"一档（对象类别变化按新类别判断）；V0.5 时保存的旧结果中如有"需确认"，按蓝色原样显示 */
export const RECHECK_CLASS: Record<RecheckVerdict, string> = {
  已解决: 'rc-solved', 仍存在: 'rc-still', 档位变化: 'rc-moved', 无法对应: 'rc-blue', 本次新增: 'rc-new',
}
const LABEL_TEXT: Partial<Record<RecheckVerdict, string>> = { 本次新增: '新增' }

export function RecheckTag({ v, testId = 'recheck-tag' }: { v: RecheckVerdict; testId?: string }) {
  return <span className={'tag rc-tag ' + (RECHECK_CLASS[v] ?? 'rc-blue')} data-testid={testId} data-verdict={v}>{LABEL_TEXT[v] ?? v}</span>
}

/** 新版检查项的复查标签（接口 labels：键为 "规则编号|object_id"）；合并项取各成员中的第一个标签 */
export function labelOf(rc: DrawingRecheck | undefined, ruleId: string, objectIds: (string | undefined)[]): RecheckVerdict | undefined {
  if (!rc?.available || !rc.labels) return undefined
  for (const id of objectIds) {
    const v = rc.labels[`${ruleId}|${id ?? ''}`]
    if (v) return v
  }
  return undefined
}

/** 图纸版本切换：第 1 版、第 2 版……（每一版是一次上传；与"第 n 次修正"的判定版本不同） */
export function RevisionSwitch({ task, onPick }: { task: DrawingTask; onPick: (taskId: string) => void }) {
  const rs = task.revisions ?? []
  if (rs.length < 2) return null
  return (
    <div className="seg-tabs" role="tablist" aria-label="图纸版本" data-testid="revision-switch">
      {rs.map(r => {
        const on = r.task_id === task.task_id
        const busy = r.status === 'queued' || r.status === 'running'
        return (
          <button key={r.task_id} className={'seg-tab' + (on ? ' on' : '')} role="tab" aria-selected={on} data-testid={`revision-${r.revision}`}
            title={r.recheck?.summary_text || ''} onClick={() => !on && onPick(r.task_id)}>
            第 {r.revision} 版{busy ? '（处理中）' : r.status === 'expired' ? '（已过期）' : ''}
          </button>
        )
      })}
    </div>
  )
}

/** "上传修改后的图纸"：上传为下一版，前提默认沿用上一版。给了 premise（结果页）时先展开前提，可修改后再选图纸；
 *  没给（对话入口）时直接选图纸、沿用上一版前提。成功后跳到新版本的进度页 */
export function ReviseButton({ taskId, label = '上传修改后的图纸', primary = false, onUnauthorized, testId = 'revise-upload', premise, reviseQuota = true }: {
  taskId: string; label?: string; primary?: boolean; onUnauthorized?: () => void; testId?: string; premise?: DrawingPremise
  /** V0.5.1：false = 开发期关闭了"差异过大按新上传计额度" */
  reviseQuota?: boolean
}) {
  const input = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [open, setOpen] = useState(false)
  const [pm, setPm] = useState<DrawingPremise | undefined>(premise)
  const changed = !!premise && !!pm && JSON.stringify(premise) !== JSON.stringify(pm)
  const pick = async (f: File | undefined) => {
    if (!f) return
    setBusy(true); setError('')
    try {
      const r = await reviseDrawing(taskId, f, changed ? pm : undefined)
      go(drawingHash(r.task_id))
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onUnauthorized?.()
      else setError(e instanceof ApiError ? e.message : '上传失败，请重试')
    } finally {
      setBusy(false)
      if (input.current) input.current.value = ''
    }
  }
  return (
    <span className="revise-upload">
      <input ref={input} type="file" accept=".dwg" hidden data-testid={`${testId}-input`} onChange={e => void pick(e.target.files?.[0])} />
      <button className={'btn ' + (primary ? 'btn-primary' : 'btn-secondary')} disabled={busy} data-testid={testId} aria-expanded={premise ? open : undefined}
        onClick={() => (premise ? setOpen(o => !o) : input.current?.click())}>
        {busy ? '正在上传……' : label}
      </button>
      {error && <span className="small" role="alert" data-testid={`${testId}-error`} style={{ color: 'var(--c-fail)', marginLeft: 8 }}>{error}</span>}
      {premise && open && pm && (
        <span className="revise-panel" data-testid="revise-panel">
          <span className="small muted">前提沿用上一版，可修改：</span>
          <label className="small">楼梯类型 <select value={pm.stair_type} data-testid="revise-stair" onChange={e => setPm({ ...pm, stair_type: e.target.value })}>
            {['不确定', '公共', '套内'].map(v => <option key={v} value={v}>{v}</option>)}</select></label>
          <label className="small">项目 <select value={pm.project} data-testid="revise-project" onChange={e => setPm({ ...pm, project: e.target.value })}>
            {['新建', '改造'].map(v => <option key={v} value={v}>{v}</option>)}</select></label>
          <label className="small">城镇住宅 <select value={pm.urban ? '是' : '否'} data-testid="revise-urban" onChange={e => setPm({ ...pm, urban: e.target.value === '是' })}>
            {['是', '否'].map(v => <option key={v} value={v}>{v}</option>)}</select></label>
          <label className="small">建筑高度（m） <input type="number" min={1} max={600} style={{ width: 80 }} data-testid="revise-height" placeholder="选填"
            value={pm.building_height_m ?? ''} onChange={e => setPm({ ...pm, building_height_m: e.target.value === '' ? null : Number(e.target.value) })} /></label>
          <button className="btn btn-primary" disabled={busy} data-testid={`${testId}-pick`} onClick={() => input.current?.click()}>选择修改后的图纸（DWG）</button>
          <span className="small muted" data-testid="revise-quota-note">{reviseQuota ? '复查不计入每日图纸额度；与上一版差异过大时按新上传处理并计入额度' : '开发测试版本：复查不计额度（与上一版差异过大时仍按新上传处理）'}</span>
        </span>
      )}
    </span>
  )
}

const ORDER: RecheckVerdict[] = ['仍存在', '档位变化', '无法对应', '已解决']

/** 复查摘要与逐条结论（结果页顶部）。第 1 版（没有 recheck）不显示。 */
export function RecheckBox({ task, onPick }: { task: DrawingTask; onPick?: (taskId: string) => void }) {
  const rc = task.result?.recheck
  const [open, setOpen] = useState<RecheckVerdict | ''>('')
  if (!rc) return null
  const prev = rc.prev
  const prevLink = prev?.task_id && onPick
    ? <button className="clause-btn" data-testid="recheck-prev" onClick={() => onPick(prev.task_id)}>查看第 {prev.revision ?? '上'} 版</button> : null
  if (!rc.available) {
    return (
      <div className="recheck-box" data-testid="recheck-box" data-available="0">
        <div className="title-row"><h3>改后复查</h3>{prevLink}</div>
        <div data-testid="recheck-message">{rc.message}</div>
      </div>
    )
  }
  if (rc.offset) {
    return (
      <div className="recheck-box" data-testid="recheck-box" data-available="1" data-offset="1">
        <div className="title-row"><h3>改后复查（与第 {prev?.revision} 版对比）</h3>{prevLink}</div>
        <div role="alert" data-testid="recheck-offset">{rc.offset.message}</div>
      </div>
    )
  }
  const items = rc.items ?? []
  const s = rc.summary
  return (
    <div className="recheck-box" data-testid="recheck-box" data-available="1">
      <div className="title-row"><h3>改后复查（与第 {prev?.revision} 版对比）</h3>{prevLink}</div>
      <div className="recheck-summary" data-testid="recheck-summary">{rc.summary_text}</div>
      {s && (
        <div className="recheck-counts" role="tablist" aria-label="复查结论">
          {[...ORDER, '本次新增' as RecheckVerdict].map(v => {
            const n = v === '本次新增' ? (rc.new_items?.length ?? 0) : items.filter(x => x.verdict === v).length
            if (!n) return null
            return (
              <button key={v} role="tab" aria-selected={open === v} className={'recheck-count ' + RECHECK_CLASS[v] + (open === v ? ' on' : '')}
                data-testid={`recheck-count-${v}`} onClick={() => setOpen(o => (o === v ? '' : v))}>
                <RecheckTag v={v} testId="recheck-count-tag" /> <b>{n}</b>
                <span className={'chev' + (open === v ? ' open' : '')}><IconChevron size={12} /></span>
              </button>
            )
          })}
        </div>
      )}
      {open && open !== '本次新增' && (
        <ul className="recheck-list" data-testid="recheck-list">
          {items.filter(x => x.verdict === open).map((x, i) => (
            <li key={(x.prev_key ?? x.prev_object_id) + i} data-testid="recheck-item" data-verdict={x.verdict} data-rule={x.rule_id}>
              <RecheckTag v={x.verdict} />
              <span className="issue-rule">{x.rule_id}</span>
              <span>{x.item}</span>
              <span className="small muted">　上次：{x.prev_status}{x.new_status ? `　这次：${x.new_status}` : ''}</span>
              {x.category_changed && <span className="tag tag-outline small" data-testid="recheck-category">类别已变化</span>}
              {x.gone && <span className="tag tag-outline small" data-testid="recheck-gone">本次核对一致</span>}
              {x.values && <div className="small" data-testid="recheck-values">{x.values}</div>}
              {x.note && <div className="small muted" data-testid="recheck-note">{x.note}</div>}
              {x.verdict === '无法对应' && <div className="small muted" data-testid="recheck-why">新图纸上没有找到这个对象（被删除、移动太远或编号改变），请核对</div>}
              {x.prev_location && <div className="small muted">位置（上次）：{x.prev_location}</div>}
            </li>
          ))}
        </ul>
      )}
      {open === '本次新增' && (
        <ul className="recheck-list" data-testid="recheck-list">
          {(rc.new_items ?? []).map((x, i) => (
            <li key={(x.key ?? x.object_id) + i} data-testid="recheck-item" data-verdict="本次新增" data-rule={x.rule_id}>
              <RecheckTag v="本次新增" /><span className="issue-rule">{x.rule_id}</span><span>{x.item}</span>
              <span className="small muted">　{x.status}　{x.why}</span>
              {x.location && <div className="small muted">位置：{x.location}</div>}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** 图纸文件已删除（在线版 24 小时到期；本地版用户自己删了或移走）但检查结果仍在时的说明 */
export function FilesExpiredNote({ task }: { task: DrawingTask }) {
  const { local } = useLocalMode()
  if (!task.files_expired) return null
  if (local) {
    return (
      <div className="small muted" role="status" data-testid="files-expired">
        图纸文件已不在本机：定位图、审图批注与重新检查不可用；检查结果仍在，可以上传修改后的图纸与这一版对比。
      </div>
    )
  }
  return (
    <div className="small muted" role="status" data-testid="files-expired">
      图纸文件已超过保留时长被删除：定位图、审图批注与重新检查不可用；检查结果保留至 {task.results_expire_at ? formatClock(task.results_expire_at) : '—'}，可以上传修改后的图纸与这一版对比。
    </div>
  )
}
