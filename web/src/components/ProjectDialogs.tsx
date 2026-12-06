// 阶段 2 的对话框：新建 / 编辑项目（画板 Projects、ProjectEdit）、删除项目确认（Delete）、移入项目时的信息差异、删除窗口确认。
// 接口见 api.ts；错误一律显示后端的 detail（ApiError.message），不在前端改写。
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ApiError, deleteProject, getProject, getProjectMyRules, mismatchDiffs, createProject, patchProject, putProjectMyRules, resetDemoProject, staleOf } from '../api'
import { MemoryPanel } from './MemoryDialog'
import { RefreshButton } from './RefreshButton'
import { useMemoryTransfer } from './useMemoryTransfer'
import { StaleDialog } from '../collab'
import { formatValueUnit, groupRulesForProject, notifyMyRulesChanged, sourceDetailHead } from '../myRules'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../panelCache'
import { go, RULES_HASH } from '../route'
import { PROJECT_FIELDS, type InfoDiff, type MyRule, type ProjectDetail, type ProjectInfoValues, type ProjectMyRulesResp } from '../types'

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
export function ProjectFormDialog({ project, onClose, onSaved, onMemoryChanged, onUnauthorized }: {
  project?: { id: string } | null
  onClose: () => void
  onSaved: (p: ProjectDetail) => void
  onMemoryChanged: () => void
  onUnauthorized: () => void
}) {
  const edit = !!project
  const projectId = project?.id ?? null
  const infoOf = (d: ProjectDetail) => Object.fromEntries(PROJECT_FIELDS.map(f => [f, d.info?.[f] != null ? String(d.info[f]) : '']))
  const initProj = projectId ? getPanelCache<ProjectDetail>(panelKeys.project(projectId)) : undefined
  const initRules = projectId && initProj && initProj.role !== 'member'
    ? getPanelCache<ProjectMyRulesResp>(panelKeys.projectMyRules(projectId))
    : undefined

  const [loading, setLoading] = useState(edit && !initProj)
  const [slow, setSlow] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [loadSeq, setLoadSeq] = useState(0)
  const [name, setName] = useState(initProj?.name ?? '')
  const [desc, setDesc] = useState(initProj?.description || '')
  const [info, setInfo] = useState<Record<string, string>>(() => (initProj ? infoOf(initProj) : {}))
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  // 阶段 5：成员只能改项目信息（名称与说明只有所有者）；提交带 base_updated_at（页面上项目的 updated_at），别人已改过项目信息 → 409 stale_version
  const [isMember, setIsMember] = useState(initProj?.role === 'member')
  const [base, setBase] = useState<number | undefined>(initProj?.updated_at)
  const [orig, setOrig] = useState<Record<string, string> | null>(() => (initProj ? infoOf(initProj) : null))
  const [stale, setStale] = useState<{ by: string; message: string } | null>(null)
  const [staleBusy, setStaleBusy] = useState(false)
  // 阶段 7：项目编辑里的"我的规则"标签（只有项目所有者看得到；成员不显示）
  const [tab, setTab] = useState<'basic' | 'rules' | 'memory'>('basic')
  const [memoryCount, setMemoryCount] = useState<number | null>(() => (initProj ? (initProj.memories_total ?? initProj.memories?.length ?? 0) : null))
  const [ownerLoaded, setOwnerLoaded] = useState(!!initProj)
  const [rulesAllowed, setRulesAllowed] = useState(!!initProj && initProj.role !== 'member')
  const [rulesLoading, setRulesLoading] = useState(false)
  const [rulesRefreshing, setRulesRefreshing] = useState(false)
  const [rulesErr, setRulesErr] = useState('')
  const [allRules, setAllRules] = useState<MyRule[]>(initRules?.rules ?? [])
  const [ruleIds, setRuleIds] = useState<string[]>(initRules?.rule_ids ?? [])
  const [origRuleIds, setOrigRuleIds] = useState<string[]>(initRules?.rule_ids ?? [])
  const name0 = useRef<string | null>(initProj ? initProj.name : null)
  const desc0 = useRef<string | null>(initProj ? (initProj.description || '') : null)
  const origRef = useRef<Record<string, string> | null>(initProj ? infoOf(initProj) : null)
  const nameRef = useRef(name); nameRef.current = name
  const descRef = useRef(desc); descRef.current = desc
  const infoRef = useRef(info); infoRef.current = info
  const ruleIdsRef = useRef(ruleIds); ruleIdsRef.current = ruleIds
  const origRuleIdsRef = useRef(origRuleIds); origRuleIdsRef.current = origRuleIds
  const onUnauthRef = useRef(onUnauthorized)
  onUnauthRef.current = onUnauthorized

  useEffect(() => {
    if (!projectId) return
    const cached = getPanelCache<ProjectDetail>(panelKeys.project(projectId))
    const cachedRules = cached && cached.role !== 'member'
      ? getPanelCache<ProjectMyRulesResp>(panelKeys.projectMyRules(projectId))
      : undefined
    setTab('basic')
    setRulesErr('')
    if (cached) {
      const f = infoOf(cached)
      const member = cached.role === 'member'
      setName(cached.name); setDesc(cached.description || ''); name0.current = cached.name; desc0.current = cached.description || ''
      setInfo(f); setOrig(f); origRef.current = f; setBase(cached.updated_at); setIsMember(member)
      setMemoryCount(cached.memories_total ?? cached.memories?.length ?? 0)
      setOwnerLoaded(true); setRulesAllowed(!member)
      if (cachedRules) {
        setAllRules(cachedRules.rules); setRuleIds(cachedRules.rule_ids); setOrigRuleIds(cachedRules.rule_ids)
      }
    } else {
      setMemoryCount(null); setOwnerLoaded(false); setRulesAllowed(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId])

  useEffect(() => {
    if (!projectId) return
    let alive = true
    const projKey = panelKeys.project(projectId)
    const rulesKey = panelKeys.projectMyRules(projectId)
    const cached = loadSeq === 0 ? getPanelCache<ProjectDetail>(projKey) : undefined
    const hadCache = !!cached
    if (!hadCache) {
      setLoading(true); setSlow(false); setLoadFailed(false)
    }
    setErr('')
    const slowTimer = hadCache ? null : window.setTimeout(() => { if (alive) setSlow(true) }, 10_000)

    const applyProject = (d: ProjectDetail, fromBackground: boolean) => {
      const member = d.role === 'member'
      const freshInfo = infoOf(d)
      if (!fromBackground) {
        setName(d.name); setDesc(d.description || ''); name0.current = d.name; desc0.current = d.description || ''
        setInfo(freshInfo); setOrig(freshInfo); origRef.current = freshInfo; setBase(d.updated_at); setIsMember(member)
        setMemoryCount(prev => prev ?? (d.memories_total ?? d.memories?.length ?? 0))
        setOwnerLoaded(true); setLoading(false); setSlow(false)
      } else {
        // 后台静默更新：只更新用户尚未手动修改过的字段
        const oldOrig = origRef.current
        if (nameRef.current === (name0.current ?? '')) setName(d.name)
        if (descRef.current === (desc0.current ?? '')) setDesc(d.description || '')
        name0.current = d.name; desc0.current = d.description || ''
        setInfo(cur => Object.fromEntries(PROJECT_FIELDS.map(f => [f, oldOrig && (cur[f] ?? '') !== (oldOrig[f] ?? '') ? cur[f] ?? '' : freshInfo[f]])))
        setOrig(freshInfo); origRef.current = freshInfo; setBase(d.updated_at); setIsMember(member)
        setMemoryCount(d.memories_total ?? d.memories?.length ?? 0)
        setOwnerLoaded(true)
      }
    }

    const fetchMyRules = (pid: string) => {
      const cachedR = getPanelCache<ProjectMyRulesResp>(rulesKey)
      const hadRulesCache = !!cachedR
      setRulesAllowed(true)
      if (hadRulesCache) {
        setAllRules(cachedR.rules)
        setRuleIds(cachedR.rule_ids)
        setOrigRuleIds(cachedR.rule_ids)
        setRulesLoading(false)
      } else {
        setRulesLoading(true)
      }
      const rTok = getPanelToken(rulesKey)
      getProjectMyRules(pid).then(mr => {
        if (!alive) return
        const ch = putPanelCache(rulesKey, mr, rTok)
        if (ch === null) return
        if (ch || !hadRulesCache) {
          setAllRules(mr.rules)
          const dirty = ruleIdsRef.current.length !== origRuleIdsRef.current.length
            || ruleIdsRef.current.some(id => !origRuleIdsRef.current.includes(id))
          if (!hadRulesCache || !dirty) setRuleIds(mr.rule_ids)
          setOrigRuleIds(mr.rule_ids)
        }
        setRulesLoading(false)
      }).catch(e => {
        if (!alive) return
        if (e instanceof ApiError && e.status === 401) { onUnauthRef.current(); return }
        if (e instanceof ApiError && e.status === 403 && e.code === 'owner_only') {
          setRulesAllowed(false)
          setTab(t => t === 'rules' ? 'basic' : t)
          setRulesLoading(false)
          return
        }
        if (!hadRulesCache) setRulesErr(e instanceof Error ? e.message : '没有读取到我的规则')
        setRulesLoading(false)
      })
    }

    if (hadCache && cached.role !== 'member') {
      fetchMyRules(projectId)
    }

    const pTok = getPanelToken(projKey)
    getProject(projectId).then(d => {
      if (!alive) return
      if (slowTimer != null) window.clearTimeout(slowTimer)
      const ch = putPanelCache(projKey, d, pTok)
      if (ch === null) return
      if (ch || !hadCache) applyProject(d, hadCache)
      if (!hadCache && d.role !== 'member') fetchMyRules(projectId)
    }).catch(e => {
      if (slowTimer != null) window.clearTimeout(slowTimer)
      if (e instanceof ApiError && e.status === 401) { onUnauthRef.current(); return }
      if (alive && !hadCache) {
        setErr(e instanceof Error ? e.message : '没有读取到项目信息，请重试')
        setLoadFailed(true)
        setLoading(false)
        setSlow(false)
      }
    })
    return () => { alive = false; if (slowTimer != null) window.clearTimeout(slowTimer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, loadSeq])

  const retryLoad = () => setLoadSeq(s => s + 1)

  const refreshProjectRules = async () => {
    if (!projectId || rulesRefreshing) return
    setRulesRefreshing(true); setRulesErr('')
    try {
      const mr = await getProjectMyRules(projectId)
      setPanelCache(panelKeys.projectMyRules(projectId), mr)
      setAllRules(mr.rules)
      setRuleIds(mr.rule_ids)
      setOrigRuleIds(mr.rule_ids)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.status === 403 && e.code === 'owner_only') {
        setRulesAllowed(false)
        setTab(t => t === 'rules' ? 'basic' : t)
        return
      }
      setRulesErr(e instanceof Error ? e.message : '刷新规则失败，请重试')
    } finally {
      setRulesRefreshing(false)
    }
  }

  const rulesDirty = rulesAllowed && !rulesLoading && (
    ruleIds.length !== origRuleIds.length || ruleIds.some(id => !origRuleIds.includes(id))
  )

  const toggleRule = (id: string) => {
    setRuleIds(prev => (prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]))
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy || loading || loadFailed || !name.trim()) return
    setBusy(true); setErr('')
    // 项目信息提交全部 6 个字段（后端整体替换）：没填的不传，等于清除
    const values: ProjectInfoValues = {}
    for (const f of PROJECT_FIELDS) { const v = (info[f] ?? '').trim(); if (v) values[f] = v }
    const body = { name: name.trim(), description: desc.trim(), info: values }
    try {
      const saved = project
        ? await patchProject(project.id, isMember ? { info: values, ...(base != null ? { base_updated_at: base } : {}) } : { ...body, ...(base != null ? { base_updated_at: base } : {}) })
        : await createProject(body)
      if (project) {
        setBase(saved.updated_at)
        setPanelCache(panelKeys.project(project.id), saved)
      }
      if (project && rulesDirty) {
        await putProjectMyRules(project.id, ruleIds)
        setPanelCache(panelKeys.projectMyRules(project.id), { project_id: project.id, rule_ids: ruleIds, rules: allRules })
        notifyMyRulesChanged()
      }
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

  const showRulesTab = edit && ownerLoaded && !isMember && rulesAllowed
  const ruleGroups = showRulesTab ? groupRulesForProject(allRules) : []

  return (
    <>
    <Dlg label={edit ? '项目编辑' : '新建项目'} testId="project-dialog" onEsc={stale ? () => undefined : onClose} width={tab === 'memory' ? 700 : showRulesTab ? 640 : 600}>
      <div className="pd-form">
        <h2>{edit ? '项目编辑' : '新建项目'}</h2>
        {edit && (
          <div className="pf-tabs" role="tablist" data-testid="pf-tabs">
            <button type="button" role="tab" className={'pf-tab' + (tab === 'basic' ? ' on' : '')} aria-selected={tab === 'basic'} data-testid="pf-tab-basic" onClick={() => setTab('basic')}>基本信息</button>
            {showRulesTab && <button type="button" role="tab" className={'pf-tab' + (tab === 'rules' ? ' on' : '')} aria-selected={tab === 'rules'} data-testid="pf-tab-rules" onClick={() => setTab('rules')}>
              我的规则 <span className="num small" data-testid="pf-rules-count">{ruleIds.length}</span>
            </button>}
            <button type="button" role="tab" className={'pf-tab' + (tab === 'memory' ? ' on' : '')} aria-selected={tab === 'memory'} data-testid="pf-tab-memory" onClick={() => setTab('memory')}>
              项目记忆{memoryCount !== null && <> <span className="num small" data-testid="pf-memory-count">{memoryCount}</span></>}
            </button>
          </div>
        )}
        {tab === 'memory' && project ? (
          <ProjectMemoryTab id={project.id} name={name0.current ?? name} count={memoryCount} onCount={setMemoryCount} onChange={onMemoryChanged} onClose={onClose} onUnauthorized={onUnauthorized} />
        ) : (
          <form className="pd-form" onSubmit={submit}>
            {(!showRulesTab || tab === 'basic') ? (
              <>
                {loading && (
                  <div className="pf-status" role="status" data-testid="pf-loading">
                    <span className="small muted">{slow ? '读取较慢，仍在等待……' : '正在读取项目信息……'}</span>
                    {slow && <button type="button" className="btn btn-secondary pd-btn-sm" data-testid="pf-retry" onClick={retryLoad}>重试</button>}
                  </div>
                )}
                <label className="pd-f"><span className="k">项目名称</span>
                  <input className="input" value={name} maxLength={40} autoFocus disabled={loading || loadFailed || isMember} data-testid="pf-name" aria-required="true" onChange={ev => setName(ev.target.value)} /></label>
                <label className="pd-f"><span className="k">项目说明（选填）</span>
                  <textarea className="input" rows={2} maxLength={200} value={desc} disabled={loading || loadFailed || isMember} style={{ resize: 'none' }} data-testid="pf-desc" onChange={ev => setDesc(ev.target.value)} /></label>
                {isMember && <p className="small muted" data-testid="pf-member-note">项目名称与说明只有所有者可以修改；你可以修改下面的项目信息。</p>}
                <div className="pd-f">
                  <span className="k">项目信息（选填）</span>
                  <div className="pd-grid">
                    {PROJECT_FIELDS.map(f => (
                      <label className="pd-f" key={f}><span className="small muted">{INFO_LABEL[f].label}</span>
                        <input className="input" value={info[f] ?? ''} placeholder={INFO_LABEL[f].ph} maxLength={30} disabled={loading || loadFailed} data-testid={`pf-info-${f}`}
                          onChange={ev => setInfo({ ...info, [f]: ev.target.value })} /></label>
                    ))}
                  </div>
                </div>
              </>
            ) : (
              <div className="pf-rules-panel" data-testid="pf-rules-panel">
                <div className="pf-rules-head">
                  <p className="small muted">勾选的规则在这个项目的图纸自查里生效；官方 16 条照常全部检查。</p>
                  <RefreshButton testId="pf-rules-refresh" spinning={rulesRefreshing} onClick={() => void refreshProjectRules()} />
                </div>
                {rulesErr && <div className="pd-err" role="alert" data-testid="pf-rules-error">{rulesErr}</div>}
                {rulesLoading ? (
                  <div className="small muted" role="status" data-testid="pf-rules-loading">正在读取规则……</div>
                ) : ruleGroups.length === 0 && !rulesErr ? (
                  <div className="small muted" data-testid="pf-rules-empty">还没有我的规则。可在「我的规则」页新建，或在图纸评论里说出要求。</div>
                ) : ruleGroups.length > 0 ? (
                  <div className="pf-rule-groups">
                    {ruleGroups.map(g => (
                      <fieldset key={g.key} className="pf-rule-group" data-testid="pf-rule-group" data-dup={g.isDuplicate ? '1' : undefined}>
                        <legend className="small muted">{g.title}</legend>
                        {g.items.map(({ rule: r, stricter, hints }) => {
                          const on = ruleIds.includes(r.rule_id)
                          const stCls = r.status === '已验收' ? 'mr-tag mr-tag-ok' : r.status === '已暂停' ? 'mr-tag mr-tag-paused' : 'mr-tag mr-tag-pending'
                          return (
                            <label key={r.rule_id} className="pf-rule-row" data-testid="pf-rule-row" data-rule-id={r.rule_id}>
                              <input type="checkbox" checked={on} data-testid={`pf-rule-check-${r.rule_id}`} onChange={() => toggleRule(r.rule_id)} />
                              <span className="pf-rule-body">
                                <span className="pf-rule-head">
                                  <span className="pf-rule-name">{r.name}</span>
                                  <span className="num">{formatValueUnit(r)}</span>
                                  <span className={stCls}>{r.status}</span>
                                </span>
                                <span className="small muted">{sourceDetailHead(r)}</span>
                                {hints.map((h, i) => (
                                  <span key={i} className="small pf-rule-hint" data-testid={stricter && i === 0 ? 'pf-rule-stricter' : 'pf-rule-hint'}>{h}</span>
                                ))}
                              </span>
                            </label>
                          )
                        })}
                      </fieldset>
                    ))}
                  </div>
                ) : null}
                <button type="button" className="btn btn-ghost small pf-manage-link" data-testid="pf-manage-rules" onClick={() => { onClose(); go(RULES_HASH) }}>管理全部规则 ›</button>
              </div>
            )}
            {err && (
              <div className="pd-err pf-status" role="alert" data-testid="pf-error">
                <span>{err}</span>
                {loadFailed && <button type="button" className="btn btn-secondary pd-btn-sm" data-testid="pf-retry" onClick={retryLoad}>重试</button>}
              </div>
            )}
            <div className="pd-actions">
              <button type="button" className="btn btn-secondary pd-btn" data-testid="pf-cancel" onClick={onClose}>取消</button>
              <button type="submit" className="btn btn-primary pd-btn" data-testid="pf-submit" disabled={busy || loading || loadFailed || !name.trim()}>{edit ? '保存' : '创建项目'}</button>
            </div>
          </form>
        )}
      </div>
    </Dlg>
    {stale && <StaleDialog kind="project" by={stale.by} message={stale.message} busy={staleBusy} onCancel={() => setStale(null)} onRefresh={() => void refreshStale()} />}
    </>
  )
}

function ProjectMemoryTab({ id, name, count, onCount, onChange, onClose, onUnauthorized }: {
  id: string
  name: string
  count: number | null
  onCount: (n: number) => void
  onChange: () => void
  onClose: () => void
  onUnauthorized: () => void
}) {
  const [revision, setRevision] = useState(0)
  const project = { id, name }
  const { importControl, transferFeedback, busy, doExport } = useMemoryTransfer({
    projects: [project], fixedProject: id, onUnauthorized,
    onImported: () => { setRevision(n => n + 1); onChange() },
  })
  return (
    <div className="pf-memory-panel" role="tabpanel" aria-label="项目记忆" data-testid="pf-memory-panel">
      <MemoryPanel scope={{ kind: 'project', id, name }} onClose={onClose} onUnauthorized={onUnauthorized}
        onCount={onCount} onChange={onChange} revision={revision} refreshTestId="pf-memory-refresh" transfer={
          <>
            <div className="pf-memory-transfer">
              {importControl}
              <button type="button" className="btn btn-secondary" data-testid="mm-export" disabled={busy || !count} onClick={() => void doExport(project)}>导出</button>
            </div>
            {transferFeedback}
          </>
        } />
    </div>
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

/** 重置示例项目确认：409 drawing_running 显示专门提示，其他错误显示后端 detail。 */
export function ResetDemoDialog({ projectId, onClose, onReset, onUnauthorized }: {
  projectId: string
  onClose: () => void
  onReset: (oldProjectId: string, newProjectId: string) => void
  onUnauthorized: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const confirm = async () => {
    if (busy) return
    setBusy(true); setErr('')
    try {
      const r = await resetDemoProject(projectId)
      onReset(projectId, r.project_id)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.status === 409 && e.code === 'drawing_running') {
        setErr('示例里有图纸正在检查，请等检查结束后再重置')
      } else {
        setErr(e instanceof Error ? e.message : '没有重置成功，请重试')
      }
      setBusy(false)
    }
  }
  return (
    <Dlg label="重置示例项目" testId="reset-demo-dialog" role="alertdialog" onEsc={() => { if (!busy) onClose() }} danger width={500}>
      <h2 style={{ fontSize: 20 }} data-testid="rd-title">重置示例项目？</h2>
      <p style={{ fontSize: 14, lineHeight: 1.75 }} data-testid="rd-text">
        重置后，示例项目会恢复到初始状态：你在示例里做的提问、评论、确认、口径和新建的窗口都会清空，无法撤销。
      </p>
      {err && <div className="pd-err" role="alert" data-testid="rd-error">{err}</div>}
      <div className="pd-actions">
        <button type="button" className="btn btn-secondary pd-btn" data-testid="rd-cancel" disabled={busy} onClick={onClose}>取消</button>
        <button type="button" className="btn pd-btn pd-danger" data-testid="rd-confirm" disabled={busy} onClick={() => void confirm()}>
          {busy && <span className="mr-find-spinner" aria-hidden="true" />}
          {busy ? '重置中……' : '重置'}
        </button>
      </div>
    </Dlg>
  )
}

export { mismatchDiffs }
