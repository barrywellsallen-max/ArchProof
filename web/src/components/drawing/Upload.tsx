// 图纸自查上传页：规则列表、适用范围、前提选项、隐私说明、文件大小上限、剩余次数全部来自 GET /api/drawing/rules，页面不写死这些内容。
import { useEffect, useRef, useState } from 'react'
import { ApiError, getDrawingRules, getProject, uploadDrawing } from '../../api'
import type { DrawingPremise, DrawingQuota, DrawingRules, PremiseKey } from '../../types'
import { IconLock, IconUpload } from '../Icons'
import { checkFile, urbanLabel } from './common'
import { KeyNotice, useLocalMode } from '../../localMode'
import { RulesEntry } from './RulesEntry'

const GROUPS: { key: PremiseKey; label: string }[] = [
  { key: 'stair_type', label: '楼梯类型' },
  { key: 'project', label: '项目性质' },
  { key: 'urban', label: '是否城镇住宅' },
  { key: 'building_type', label: '建筑类型' },
]

const optLabel = (key: PremiseKey, v: string | boolean) => (key === 'urban' ? urbanLabel(v as boolean) : String(v))

function fmtSize(n: number) {
  return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`
}

/** 阶段 2：initialFile / projectId 来自新窗口页（已选的图纸与项目）；sessionId 是这次检查用的新窗口编号（无项目时由外层先建好会话）；onStarted 带回后端返回的 session_id（左栏里的图纸窗口） */
export function DrawingUpload({ onStarted, onUnauthorized, initialFile, projectId, ensureSession }: {
  onStarted: (taskId: string, sessionId?: string) => void
  onUnauthorized: () => void
  initialFile?: File | null
  projectId?: string | null
  /** 没有放入项目时：先建出一个空窗口并返回它的编号，上传时带 session_id，后端把它转为图纸窗口（左栏才会出现） */
  ensureSession?: () => Promise<string | undefined>
}) {
  const { local, keysMissing: allMissing, health } = useLocalMode()
  const keysMissing = health?.drawing_keys_missing ?? allMissing
  const [rules, setRules] = useState<DrawingRules | null>(null)
  const [loadErr, setLoadErr] = useState('')
  const [premise, setPremise] = useState<DrawingPremise | null>(null)
  const [file, setFile] = useState<File | null>(null)
  const seeded = useRef(false)
  const [fileErr, setFileErr] = useState('')
  const [agree, setAgree] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [quota, setQuota] = useState<DrawingQuota | null>(null)
  const [drag, setDrag] = useState(false)
  const [height, setHeight] = useState('')
  const [projectHeight, setProjectHeight] = useState('')      // 阶段 3 任务 ③：项目信息里的建筑高度（预填；用户没改就按"项目信息"提交）
  const heightTouched = useRef(false)
  const [planAi, setPlanAi] = useState(true)
  const pick = useRef<HTMLInputElement>(null)

  const load = () => {
    setLoadErr('')
    getDrawingRules().then(r => { setRules(r); setPremise(r.premise_defaults); setQuota(r.quota) }).catch(e => {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setLoadErr(e instanceof ApiError ? e.message : '网络异常，没有读取到图纸自查的说明，请重试。')
    })
  }
  useEffect(load, [])

  // 放入项目的新窗口：建筑高度由项目信息预填（用户已经动过输入框就不覆盖）
  useEffect(() => {
    if (!projectId) return
    let alive = true
    getProject(projectId).then(p => {
      const n = parseFloat(String(p.info?.['建筑高度'] ?? ''))
      if (!alive || !Number.isFinite(n) || n <= 0) return
      const v = String(n)
      setProjectHeight(v)
      if (!heightTouched.current) setHeight(v)
    }).catch(() => { /* 读不到项目信息时不预填 */ })
    return () => { alive = false }
  }, [projectId])

  const choose = (f: File | null | undefined) => {
    if (!f || !rules) return
    setErr('')
    const bad = checkFile(f, rules.max_mb)
    setFileErr(bad)
    setFile(bad ? null : f)
  }

  // 新窗口页带来的图纸：规则读到后按同样的校验放进上传页（大小超限等照常提示）
  useEffect(() => {
    if (rules && initialFile && !seeded.current) { seeded.current = true; choose(initialFile) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rules, initialFile])

  const used = quota != null && !quota.unlimited && quota.remaining <= 0      // unlimited：额度关闭（V0.5.1，仅限开发）
  const canStart = !!rules && !!premise && !!file && agree && !busy && !used && !keysMissing

  const start = async () => {
    if (!canStart || !file || !premise) return
    setBusy(true); setErr('')
    try {
      const sessionId = projectId ? undefined : await ensureSession?.()
      const r = await uploadDrawing(file, { ...premise, building_height_m: height.trim() === '' ? null : Number(height) }, rules?.plan_ai?.available ? planAi : undefined,
        { sessionId, projectId: projectId || undefined }, height.trim() === '' ? undefined : (projectHeight !== '' && height.trim() === projectHeight ? '项目信息' : '用户填写'))
      onStarted(r.task_id, r.session_id)
    } catch (e) {
      if (e instanceof ApiError) {
        if (e.status === 401) { onUnauthorized(); return }
        if (e.code === 'drawing_daily_limit') setQuota(e.extra as unknown as DrawingQuota)
        setErr(e.message)
      } else setErr('网络异常，没有上传成功，请重试。')
      setBusy(false)
    }
  }

  return (
    <div className="page-body" data-testid="drawing-upload">
      <div className="page-inner">
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            <h1 className="page-title">图纸自查</h1><span className="tag tag-outline">BETA</span><RulesEntry />
          </div>
          {rules && <div style={{ fontSize: 16 }} className="muted" data-testid="drawing-scope">{rules.scope}</div>}
        </div>

        {!rules && !loadErr && <div className="muted small" role="status" data-testid="drawing-loading">正在读取……</div>}
        {loadErr && (
          <div className="box" role="alert" data-testid="drawing-load-error">
            <div style={{ fontSize: 15, lineHeight: 1.85 }}>{loadErr}</div>
            <button className="btn btn-primary" style={{ alignSelf: 'flex-start' }} onClick={load}>重试</button>
          </div>
        )}

        {rules && premise && (
          <div className="upload-column">
            <div className="upload-form">
              <div className={'dropzone' + (drag ? ' drag' : '') + (file ? ' has-file' : '')} data-testid="dropzone"
                onDragOver={e => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)}
                onDrop={e => { e.preventDefault(); setDrag(false); choose(e.dataTransfer.files?.[0]) }}>
                <span style={{ color: 'var(--a700)' }}><IconUpload /></span>
                {file ? (
                  <>
                    <span style={{ fontSize: 17, wordBreak: 'break-all', textAlign: 'center' }} data-testid="picked-file">{file.name}</span>
                    <span className="small muted">{fmtSize(file.size)}</span>
                  </>
                ) : (
                  <>
                    <span style={{ fontSize: 17 }}>拖入 DWG 文件，或点击选择</span>
                    <span className="small muted">仅接受 .dwg 文件 · 不超过 {rules.max_mb} MB</span>
                  </>
                )}
                <button className="btn btn-primary" data-testid="choose-file" disabled={busy} onClick={() => pick.current?.click()}>{file ? '更换文件' : '选择文件'}</button>
                <input ref={pick} type="file" accept=".dwg" hidden data-testid="file-input"
                  onChange={e => { choose(e.target.files?.[0]); e.target.value = '' }} />
              </div>
              {fileErr && <div className="a-error" role="alert" data-testid="file-error">{fileErr}</div>}

              <div className="premise" data-testid="premise">
                {GROUPS.map(g => {
                  const opts = rules.premise_options[g.key] as (string | boolean)[]
                  return (
                    <div className="premise-row" key={g.key}>
                      <span className="premise-label" id={`pl-${g.key}`}>{g.label}</span>
                      <div className="seg-tabs" role="radiogroup" aria-labelledby={`pl-${g.key}`}>
                        {opts.map(o => {
                          const on = premise[g.key] === o
                          return (
                            <button key={String(o)} className={'seg-tab' + (on ? ' on' : '')} role="radio" aria-checked={on} disabled={busy}
                              data-testid={`premise-${g.key}-${String(o)}`} onClick={() => setPremise({ ...premise, [g.key]: o })}>{optLabel(g.key, o)}</button>
                          )
                        })}
                      </div>
                      {rules.premise_help?.[g.key]?.[String(premise[g.key])] && (
                        <span className="small muted premise-help" data-testid={`premise-help-${g.key}`}>{rules.premise_help[g.key]![String(premise[g.key])]}</span>
                      )}
                    </div>
                  )
                })}
                {rules.premise_optional?.building_height_m && (
                  <div className="premise-row">
                    <label className="premise-label" htmlFor="premise-height">{rules.premise_optional.building_height_m.label}</label>
                    <input id="premise-height" className="premise-input" type="number" inputMode="decimal" step="0.01" disabled={busy} data-testid="premise-building_height_m"
                      min={rules.premise_optional.building_height_m.min} max={rules.premise_optional.building_height_m.max} placeholder={rules.premise_optional.building_height_m.placeholder}
                      value={height} onChange={e => { heightTouched.current = true; setHeight(e.target.value) }} />
                    {projectHeight !== '' && height.trim() === projectHeight && <span className="wt-src" data-testid="premise-height-src">项目信息</span>}
                    <span className="small muted premise-help" data-testid="premise-help-building_height_m">{rules.premise_optional.building_height_m.help}</span>
                  </div>
                )}
              </div>

              <div className="upload-assurance">
              {rules.plan_ai?.available && (
                <label className="plan-ai" data-testid="plan-ai">
                  <input type="checkbox" checked={planAi} disabled={busy} data-testid="plan-ai-toggle" onChange={e => setPlanAi(e.target.checked)} />
                  <span><b>{rules.plan_ai.label}</b>　<span className="small muted" data-testid="plan-ai-help">{rules.plan_ai.help}</span></span>
                </label>
              )}
              <div className="privacy" data-testid="privacy">
                <span style={{ marginTop: 4 }}><IconLock /></span>
                <span><b>隐私说明</b>　{rules.privacy}</span>
              </div>
              </div>
              <label style={{ alignSelf: 'center', display: 'flex', alignItems: 'center', gap: 8, fontSize: 14 }}>
                <input type="checkbox" checked={agree} disabled={busy} data-testid="agree-privacy" onChange={e => setAgree(e.target.checked)} /> 我已阅读隐私说明
              </label>

              {err && <div className="a-error" role="alert" data-testid="upload-error">{err}</div>}
              <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                <button className="btn btn-primary" disabled={!canStart} data-testid="start-check" onClick={start}>{busy ? '正在上传……' : '开始检查'}</button>
                <KeyNotice drawing />
                {quota && (
                  <span className="small muted" data-testid="drawing-quota">
                    {quota.unlimited ? (local ? '本地模式：不限次数' : '开发测试版本：不限每日次数') : used ? `今天的图纸自查次数已用完（每天最多 ${quota.daily_limit} 份），北京时间明天零点恢复。` : `今日还可检查 ${quota.remaining} 份（每天最多 ${quota.daily_limit} 份）`}
                  </span>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
