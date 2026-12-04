// 阶段 7 任务 ③："我的规则"管理页（画板 Ⓑ S8Rules.dc.html），挂在 Shell 外框里，与"我的规范库"同级。
// 左侧规则列表；右侧规则详情（含生效范围全局开关、选图纸试跑与验收、编辑 / 暂停 / 恢复 / 删除）或新建 / 编辑表单。
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  ApiError, confirmMyRule, createMyRule, deleteMyRule, getMyRuleCatalog, listDrawingTasks,
  listMyRules, pauseMyRule, resumeMyRule, setMyRuleGlobal, trialMyRule, updateMyRule, validateMyRule,
} from '../api'
import {
  CAT_OPS, DEFAULT_CATALOG, DOOR_SIDE_OPTIONS, METRIC_LABELS, NUM_OPS, OBJECT_LABELS, OBJECT_ORDER, OP_LABELS,
  filterSummary, fullRequirement, notifyMyRulesChanged, ruleHintNotes, shortRequirement,
  sourceDetailHead, sourceDetailText, sourceTagLabel, trialStatCounts, unitsForMetric,
} from '../myRules'
import type {
  DrawingFocusTarget, DrawingTaskItem, MyRule, MyRuleCatalog, MyRuleDraft, MyRuleEvalResult,
  MyRuleFilter, MyRuleItem, MyRuleObject, MyRuleOp, MyRuleValidateResult, MyRuleWhen,
} from '../types'

interface Props {
  ruleId: string | null
  onSelectRule: (ruleId: string | null) => void
  onLocateOnDrawing: (target: DrawingFocusTarget) => void
  onUnauthorized: () => void
}

function statusTagClass(status: string): string {
  if (status === '已验收') return 'mr-tag mr-tag-ok'
  if (status === '已暂停') return 'mr-tag mr-tag-paused'
  return 'mr-tag mr-tag-pending'
}

function defaultMetricOf(catalog: MyRuleCatalog, obj: MyRuleObject): string {
  const keys = Object.keys(catalog.objects[obj] ?? {})
  return keys[0] ?? 'area_m2'
}

function defaultUnitOf(catalog: MyRuleCatalog, obj: MyRuleObject, metric: string): string {
  return catalog.objects[obj]?.[metric]?.[0] ?? 'm'
}

interface FormState {
  name: string
  nameTouched: boolean
  object: MyRuleObject
  metric: string
  op: MyRuleOp
  value: string
  unit: string
  categories: string[]
  sideA: string
  sideB: string
  floorFrom: string
  floorTo: string
  stairType: '' | '公共' | '套内'
  project: '' | '新建' | '改造'
  urban: '' | 'true' | 'false'
  heightMin: string
  heightMax: string
  storeysMin: string
  storeysMax: string
  sourceType: '条文' | '自定义要求'
  standardCode: string
  clauseId: string
  tier: 'official' | 'personal'
  customText: string
}

function emptyForm(catalog: MyRuleCatalog): FormState {
  const obj: MyRuleObject = 'stair'
  const metric = 'riser_mm' in (catalog.objects.stair ?? {}) ? 'riser_mm' : defaultMetricOf(catalog, obj)
  const unit = defaultUnitOf(catalog, obj, metric)
  return {
    name: `${OBJECT_LABELS[obj]}${METRIC_LABELS[metric] ?? ''}`,
    nameTouched: false,
    object: obj,
    metric,
    op: '≤',
    value: '',
    unit,
    categories: [],
    sideA: '',
    sideB: '',
    floorFrom: '',
    floorTo: '',
    stairType: '',
    project: '',
    urban: '',
    heightMin: '',
    heightMax: '',
    storeysMin: '',
    storeysMax: '',
    sourceType: '条文',
    standardCode: '',
    clauseId: '',
    tier: 'official',
    customText: '',
  }
}

function formFromRule(rule: MyRule): FormState {
  const f = rule.filter ?? {}
  const w = rule.when ?? {}
  return {
    name: rule.name,
    nameTouched: true,
    object: rule.object,
    metric: rule.metric,
    op: rule.op,
    value: String(rule.value),
    unit: rule.unit,
    categories: f.categories ? [...f.categories] : [],
    sideA: f.sides?.[0] ?? '',
    sideB: f.sides?.[1] ?? '',
    floorFrom: f.from != null ? String(f.from) : '',
    floorTo: f.to != null ? String(f.to) : '',
    stairType: w.stair_type ?? '',
    project: w.project ?? '',
    urban: w.urban === true ? 'true' : w.urban === false ? 'false' : '',
    heightMin: w.building_height_m?.min != null ? String(w.building_height_m.min) : '',
    heightMax: w.building_height_m?.max != null ? String(w.building_height_m.max) : '',
    storeysMin: w.storeys?.min != null ? String(w.storeys.min) : '',
    storeysMax: w.storeys?.max != null ? String(w.storeys.max) : '',
    sourceType: rule.source.type,
    standardCode: rule.source.type === '条文' ? rule.source.standard_code : '',
    clauseId: rule.source.type === '条文' ? rule.source.clause_id : '',
    tier: rule.source.type === '条文' && rule.source.tier === 'personal' ? 'personal' : 'official',
    customText: rule.source.type === '自定义要求' ? rule.source.text : '',
  }
}

function buildDraft(f: FormState): MyRuleDraft {
  const filter: MyRuleFilter = {}
  if ((f.object === 'room' || f.object === 'unit') && f.categories.length) {
    filter.categories = [...f.categories]
  } else if (f.object === 'door' && f.sideA && f.sideB) {
    filter.sides = [f.sideA, f.sideB]
  } else if (f.object === 'floor') {
    if (f.floorFrom.trim()) filter.from = Number(f.floorFrom.trim())
    if (f.floorTo.trim()) filter.to = Number(f.floorTo.trim())
  }
  const when: MyRuleWhen = {}
  if (f.stairType) when.stair_type = f.stairType
  if (f.project) when.project = f.project
  if (f.urban === 'true') when.urban = true
  else if (f.urban === 'false') when.urban = false
  if (f.heightMin.trim() || f.heightMax.trim()) {
    when.building_height_m = {}
    if (f.heightMin.trim()) when.building_height_m.min = Number(f.heightMin.trim())
    if (f.heightMax.trim()) when.building_height_m.max = Number(f.heightMax.trim())
  }
  if (f.storeysMin.trim() || f.storeysMax.trim()) {
    when.storeys = {}
    if (f.storeysMin.trim()) when.storeys.min = Number(f.storeysMin.trim())
    if (f.storeysMax.trim()) when.storeys.max = Number(f.storeysMax.trim())
  }
  const val = f.metric === 'has_category' ? f.value : Number(f.value)
  const source = f.sourceType === '条文'
    ? { type: '条文' as const, standard_code: f.standardCode.trim(), clause_id: f.clauseId.trim(), tier: f.tier }
    : { type: '自定义要求' as const, text: f.customText.trim() }
  return {
    name: f.name.trim(),
    object: f.object,
    filter,
    metric: f.metric,
    op: f.op,
    value: val,
    unit: f.unit,
    when,
    source,
  }
}

export function MyRulesPane({ ruleId, onSelectRule, onLocateOnDrawing, onUnauthorized }: Props) {
  const [catalog, setCatalog] = useState<MyRuleCatalog>(DEFAULT_CATALOG)
  const [rules, setRules] = useState<MyRule[]>([])
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')
  const [drawings, setDrawings] = useState<DrawingTaskItem[]>([])

  // 右侧视图模式：详情 | 新建 | 编辑
  const [mode, setMode] = useState<'detail' | 'new' | 'edit'>('detail')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [form, setForm] = useState<FormState>(() => emptyForm(DEFAULT_CATALOG))
  const [validating, setValidating] = useState(false)
  const [validated, setValidated] = useState<MyRuleValidateResult | null>(null)
  const [formErr, setFormErr] = useState('')
  const [saving, setSaving] = useState(false)

  // 详情操作状态
  const [actBusy, setActBusy] = useState(false)
  const [actErr, setActErr] = useState('')
  const [delConfirm, setDelConfirm] = useState(false)

  // 试跑状态（按 rule_id 缓存本次会话试跑结果）
  const [trialTaskId, setTrialTaskId] = useState('')
  const [trialBusy, setTrialBusy] = useState(false)
  const [trialErr, setTrialErr] = useState('')
  const [trials, setTrials] = useState<Record<string, { taskId: string; fileName: string; result: MyRuleEvalResult }>>({})
  const [confirmedNote, setConfirmedNote] = useState<Record<string, string>>({})

  const loadAll = useCallback(async () => {
    setLoading(true); setLoadErr('')
    try {
      const [rulesResp, catResp, tasksResp] = await Promise.all([
        listMyRules(),
        getMyRuleCatalog().catch(() => DEFAULT_CATALOG),
        listDrawingTasks().catch(() => ({ tasks: [] as DrawingTaskItem[] })),
      ])
      setRules(rulesResp.rules)
      setCatalog(catResp)
      const doneTasks = tasksResp.tasks.filter(t => t.status === 'done')
      setDrawings(doneTasks)
      setTrialTaskId(cur => (cur && doneTasks.some(t => t.task_id === cur) ? cur : doneTasks[0]?.task_id ?? ''))
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setLoadErr(e instanceof Error ? e.message : '没有读取到我的规则，请重试')
    } finally {
      setLoading(false)
    }
  }, [onUnauthorized])

  useEffect(() => { void loadAll() }, [loadAll])

  const selectedRule = useMemo(() => {
    if (!rules.length) return null
    if (ruleId) {
      const hit = rules.find(r => r.rule_id === ruleId)
      if (hit) return hit
    }
    return rules[0]
  }, [rules, ruleId])

  // 切换规则时清掉确认删除、报错
  useEffect(() => {
    setDelConfirm(false)
    setActErr('')
    setTrialErr('')
  }, [selectedRule?.rule_id, mode])

  const updateForm = (patch: Partial<FormState>) => {
    setForm(prev => ({ ...prev, ...patch }))
    setValidated(null)
    setFormErr('')
  }

  const handleObjectChange = (obj: MyRuleObject) => {
    const metric = defaultMetricOf(catalog, obj)
    const unit = defaultUnitOf(catalog, obj, metric)
    const isCat = metric === 'has_category'
    setForm(prev => ({
      ...prev,
      object: obj,
      metric,
      unit,
      op: isCat ? '含' : '≥',
      value: isCat ? (catalog.categories[0] ?? '卧室') : '',
      categories: [],
      sideA: '',
      sideB: '',
      floorFrom: '',
      floorTo: '',
      name: prev.nameTouched ? prev.name : `${OBJECT_LABELS[obj]}${METRIC_LABELS[metric] ?? ''}`,
    }))
    setValidated(null)
    setFormErr('')
  }

  const handleMetricChange = (metric: string) => {
    const unit = defaultUnitOf(catalog, form.object, metric)
    const isCat = metric === 'has_category'
    setForm(prev => ({
      ...prev,
      metric,
      unit,
      op: isCat ? '含' : (NUM_OPS.includes(prev.op) ? prev.op : '≥'),
      value: isCat ? (catalog.categories[0] ?? '卧室') : (prev.metric === 'has_category' ? '' : prev.value),
      name: prev.nameTouched ? prev.name : `${OBJECT_LABELS[prev.object]}${METRIC_LABELS[metric] ?? ''}`,
    }))
    setValidated(null)
    setFormErr('')
  }

  const openCreate = () => {
    setForm(emptyForm(catalog))
    setEditingId(null)
    setValidated(null)
    setFormErr('')
    setMode('new')
  }

  const openEdit = (r: MyRule) => {
    setForm(formFromRule(r))
    setEditingId(r.rule_id)
    setValidated(null)
    setFormErr('')
    setMode('edit')
  }

  const closeForm = () => {
    setMode('detail')
    setEditingId(null)
    setValidated(null)
    setFormErr('')
  }

  const runValidate = async () => {
    setValidating(true); setFormErr(''); setValidated(null)
    try {
      const draft = buildDraft(form)
      const res = await validateMyRule(draft)
      setValidated(res)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setFormErr(e instanceof Error ? e.message : '校验失败，请重试')
    } finally {
      setValidating(false)
    }
  }

  const submitForm = async () => {
    if (!validated?.ok || saving) return
    setSaving(true); setFormErr('')
    try {
      const draft = buildDraft(form)
      const saved = mode === 'edit' && editingId
        ? await updateMyRule(editingId, draft)
        : await createMyRule(draft)
      const r = saved.rule
      setRules(prev => {
        const exists = prev.some(x => x.rule_id === r.rule_id)
        return exists ? prev.map(x => (x.rule_id === r.rule_id ? r : x)) : [...prev, r]
      })
      if (mode === 'edit' && editingId) {
        setTrials(prev => { const next = { ...prev }; delete next[editingId]; return next })
      }
      notifyMyRulesChanged()
      onSelectRule(r.rule_id)
      setMode('detail')
      setEditingId(null)
      setValidated(null)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setFormErr(e instanceof Error ? e.message : '保存失败，请重试')
    } finally {
      setSaving(false)
    }
  }

  const replaceRule = (updated: MyRule) => {
    setRules(prev => prev.map(x => (x.rule_id === updated.rule_id ? updated : x)))
    notifyMyRulesChanged()
  }

  const toggleGlobal = async (r: MyRule) => {
    if (actBusy) return
    setActBusy(true); setActErr('')
    try {
      replaceRule(await setMyRuleGlobal(r.rule_id, !r.global))
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setActErr(e instanceof Error ? e.message : '切换失败，请重试')
    } finally { setActBusy(false) }
  }

  const togglePause = async (r: MyRule) => {
    if (actBusy) return
    setActBusy(true); setActErr('')
    try {
      replaceRule(r.status === '已暂停' ? await resumeMyRule(r.rule_id) : await pauseMyRule(r.rule_id))
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setActErr(e instanceof Error ? e.message : '操作失败，请重试')
    } finally { setActBusy(false) }
  }

  const doDelete = async (r: MyRule) => {
    if (actBusy) return
    setActBusy(true); setActErr('')
    try {
      await deleteMyRule(r.rule_id)
      const rest = rules.filter(x => x.rule_id !== r.rule_id)
      setRules(rest)
      notifyMyRulesChanged()
      setDelConfirm(false)
      onSelectRule(rest[0]?.rule_id ?? null)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setActErr(e instanceof Error ? e.message : '删除失败，请重试')
    } finally { setActBusy(false) }
  }

  const runTrial = async (r: MyRule) => {
    if (!trialTaskId || trialBusy) return
    setTrialBusy(true); setTrialErr('')
    try {
      const res = await trialMyRule(r.rule_id, trialTaskId)
      const fileName = drawings.find(d => d.task_id === trialTaskId)?.filename ?? trialTaskId
      setTrials(prev => ({ ...prev, [r.rule_id]: { taskId: trialTaskId, fileName, result: res } }))
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (e instanceof ApiError && e.code === 'analysis_expired') {
        setTrialErr(e.message || '读图数据已过期，请重新上传后试跑')
      } else {
        setTrialErr(e instanceof Error ? e.message : '试跑失败，请重试')
      }
    } finally { setTrialBusy(false) }
  }

  const doConfirm = async (r: MyRule) => {
    if (actBusy) return
    setActBusy(true); setTrialErr('')
    try {
      const updated = await confirmMyRule(r.rule_id)
      replaceRule(updated)
      const tr = trials[r.rule_id]
      if (tr) {
        const d = new Date()
        const md = `${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')}`
        setConfirmedNote(prev => ({ ...prev, [r.rule_id]: `已验收（${md}，${tr.fileName}）` }))
        // 同步更新当前试跑显示状态（若需重新试跑看验收后档位，用户可再点试跑）
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      setTrialErr(e instanceof Error ? e.message : '确认有效失败，请重试')
    } finally { setActBusy(false) }
  }

  const locateHit = (taskId: string, item: MyRuleItem) => {
    onLocateOnDrawing({
      taskId,
      objectId: item.object_id,
      x: item.location?.x,
      y: item.location?.y,
      view: item.location?.view,
      ts: Date.now(),
    })
  }

  const metricKeys = Object.keys(catalog.objects[form.object] ?? {})
  const canonicalUnit = defaultUnitOf(catalog, form.object, form.metric)
  const unitOptions = unitsForMetric(canonicalUnit)
  const isHasCat = form.metric === 'has_category'
  const doorSides = DOOR_SIDE_OPTIONS(catalog.categories)
  const showForm = mode === 'new' || mode === 'edit'

  return (
    <div className="page-body mr-page" data-testid="my-rules-page">
      <div className="mr-inner">
        <div className="mr-top">
          <h1 className="mr-title">我的规则</h1>
          <button type="button" className="btn btn-primary mr-btn-pri" data-testid="mr-new-btn" onClick={openCreate}>＋ 新建规则</button>
        </div>

        {loading ? (
          <div className="small muted" role="status" data-testid="mr-loading">正在读取……</div>
        ) : loadErr ? (
          <div className="box" role="alert" data-testid="mr-load-error">
            <div>{loadErr}</div>
            <button type="button" className="btn btn-primary" style={{ alignSelf: 'flex-start' }} onClick={() => void loadAll()}>重试</button>
          </div>
        ) : (
          <div className="mr-layout">
            {/* 左侧规则列表 */}
            <div className="mr-list-col" data-testid="mr-list">
              <div className="mr-list-head">
                <h3>全部规则</h3>
                <span className="small muted num" data-testid="mr-count">{rules.length} 条</span>
              </div>
              {rules.length === 0 ? (
                <div className="small muted mr-empty" data-testid="mr-empty">
                  还没有我的规则。可在图纸评论里说要求，或点右上角「＋ 新建规则」创建。
                </div>
              ) : (
                rules.map(r => {
                  const active = !showForm && selectedRule?.rule_id === r.rule_id
                  return (
                    <button
                      type="button"
                      key={r.rule_id}
                      className={'mr-item' + (active ? ' active' : '')}
                      aria-current={active ? 'true' : undefined}
                      data-testid="mr-list-item"
                      data-rule-id={r.rule_id}
                      onClick={() => { setMode('detail'); onSelectRule(r.rule_id) }}
                    >
                      <span className="mr-item-name">{r.name}</span>
                      <span className="num small">{shortRequirement(r)}</span>
                      <span className="mr-item-tags">
                        <span className={statusTagClass(r.status)} data-testid="mr-item-status">{r.status}</span>
                        <span className="mr-tag mr-tag-src" data-testid="mr-item-source">{sourceTagLabel(r)}</span>
                      </span>
                    </button>
                  )
                })
              )}
            </div>

            {/* 右侧：新建 / 编辑规则 */}
            {showForm ? (
              <section className="mr-card" aria-label={mode === 'edit' ? '编辑规则' : '新建规则'} data-testid="mr-form">
                <div className="mr-card-head">
                  <h2>{mode === 'edit' ? '编辑规则' : '新建规则'}</h2>
                  <button type="button" className="btn btn-secondary mr-btn-sm" data-testid="mr-form-cancel" onClick={closeForm}>取消</button>
                </div>

                <div className="mr-kv mr-kv-form">
                  <label className="l" htmlFor="mr-name">名称</label>
                  <input id="mr-name" className="input" maxLength={120} value={form.name} placeholder="例如：楼梯踏步高度" data-testid="mr-f-name"
                    onChange={e => updateForm({ name: e.target.value, nameTouched: true })} />

                  <label className="l" htmlFor="mr-obj">对象</label>
                  <select id="mr-obj" className="input" value={form.object} data-testid="mr-f-object"
                    onChange={e => handleObjectChange(e.target.value as MyRuleObject)}>
                    {OBJECT_ORDER.filter(k => k in catalog.objects).map(k => (
                      <option key={k} value={k}>{OBJECT_LABELS[k]}</option>
                    ))}
                  </select>

                  <label className="l" htmlFor="mr-met">指标</label>
                  <select id="mr-met" className="input" value={form.metric} data-testid="mr-f-metric"
                    onChange={e => handleMetricChange(e.target.value)}>
                    {metricKeys.map(k => (
                      <option key={k} value={k}>{METRIC_LABELS[k] ?? k}</option>
                    ))}
                  </select>

                  {/* 筛选（按对象） */}
                  {(form.object === 'room' || form.object === 'unit') && (
                    <>
                      <span className="l">适用于</span>
                      <div className="mr-cat-chips" data-testid="mr-f-categories">
                        {catalog.categories.map(cat => {
                          const checked = form.categories.includes(cat)
                          return (
                            <label key={cat} className={'mr-chip' + (checked ? ' on' : '')}>
                              <input type="checkbox" checked={checked}
                                onChange={() => updateForm({ categories: checked ? form.categories.filter(x => x !== cat) : [...form.categories, cat] })} />
                              <span>{cat}</span>
                            </label>
                          )
                        })}
                        <span className="small muted">{form.categories.length ? '' : '不选表示全部'}</span>
                      </div>
                    </>
                  )}
                  {form.object === 'door' && (
                    <>
                      <span className="l">门两侧</span>
                      <span className="mr-inline-row">
                        <select className="input" aria-label="门一侧" value={form.sideA} data-testid="mr-f-side-a"
                          onChange={e => updateForm({ sideA: e.target.value })}>
                          <option value="">不限</option>
                          {doorSides.map(c => <option key={c} value={c}>{c}</option>)}
                        </select>
                        <span className="muted">↔</span>
                        <select className="input" aria-label="门另一侧" value={form.sideB} data-testid="mr-f-side-b"
                          onChange={e => updateForm({ sideB: e.target.value })}>
                          <option value="">不限</option>
                          {doorSides.map(c => <option key={c} value={c}>{c}</option>)}
                        </select>
                      </span>
                    </>
                  )}
                  {form.object === 'floor' && (
                    <>
                      <span className="l">楼层范围</span>
                      <span className="mr-inline-row">
                        <input className="input num" type="number" min={1} placeholder="起始层" style={{ width: 96 }} value={form.floorFrom} data-testid="mr-f-floor-from"
                          onChange={e => updateForm({ floorFrom: e.target.value })} />
                        <span className="muted">至</span>
                        <input className="input num" type="number" min={1} placeholder="终止层" style={{ width: 96 }} value={form.floorTo} data-testid="mr-f-floor-to"
                          onChange={e => updateForm({ floorTo: e.target.value })} />
                        <span className="small muted">层（可留空）</span>
                      </span>
                    </>
                  )}

                  <span className="l">要求</span>
                  {isHasCat ? (
                    <span className="mr-inline-row">
                      <select aria-label="比较" className="input" style={{ width: 'auto' }} value={form.op} data-testid="mr-f-op"
                        onChange={e => updateForm({ op: e.target.value as MyRuleOp })}>
                        {CAT_OPS.map(o => <option key={o} value={o}>{OP_LABELS[o]}</option>)}
                      </select>
                      <select aria-label="房间类别" className="input" style={{ width: 'auto' }} value={form.value} data-testid="mr-f-value"
                        onChange={e => updateForm({ value: e.target.value })}>
                        {catalog.categories.map(c => <option key={c} value={c}>{c}</option>)}
                      </select>
                    </span>
                  ) : (
                    <span className="mr-inline-row">
                      <select aria-label="比较" className="input" style={{ width: 'auto' }} value={form.op} data-testid="mr-f-op"
                        onChange={e => updateForm({ op: e.target.value as MyRuleOp })}>
                        {NUM_OPS.map(o => <option key={o} value={o}>{OP_LABELS[o]}</option>)}
                      </select>
                      <input aria-label="限值" className="input num" type="number" step="any" style={{ width: 100 }} value={form.value} placeholder="数值" data-testid="mr-f-value"
                        onChange={e => updateForm({ value: e.target.value })} />
                      <select aria-label="单位" className="input" style={{ width: 'auto' }} value={form.unit} data-testid="mr-f-unit"
                        onChange={e => updateForm({ unit: e.target.value })}>
                        {unitOptions.map(u => <option key={u} value={u}>{u}</option>)}
                      </select>
                    </span>
                  )}

                  <span className="l">来源</span>
                  <div className="mr-src-col">
                    <div className="mr-radio-row">
                      <label><input type="radio" name="mr-src" checked={form.sourceType === '条文'} data-testid="mr-f-src-clause"
                        onChange={() => updateForm({ sourceType: '条文' })} /> 关联条文</label>
                      <label><input type="radio" name="mr-src" checked={form.sourceType === '自定义要求'} data-testid="mr-f-src-custom"
                        onChange={() => updateForm({ sourceType: '自定义要求' })} /> 自定义要求</label>
                    </div>
                    {form.sourceType === '条文' ? (
                      <div className="mr-inline-row">
                        <input aria-label="规范" className="input" style={{ width: 136 }} placeholder="规范编号 如 GB 55038" value={form.standardCode} data-testid="mr-f-std"
                          onChange={e => updateForm({ standardCode: e.target.value })} />
                        <input aria-label="条文号" className="input num" style={{ width: 88 }} placeholder="条文号" value={form.clauseId} data-testid="mr-f-clause"
                          onChange={e => updateForm({ clauseId: e.target.value })} />
                        <select aria-label="条文库" className="input" style={{ width: 'auto' }} value={form.tier} data-testid="mr-f-tier"
                          onChange={e => updateForm({ tier: e.target.value as 'official' | 'personal' })}>
                          <option value="official">官方库</option>
                          <option value="personal">我的规范库</option>
                        </select>
                      </div>
                    ) : (
                      <textarea aria-label="自定义要求原话" className="input" rows={2} placeholder="写下你的要求原话，例如：楼梯踏步宽度不得小于300mm" value={form.customText} data-testid="mr-f-custom-text"
                        onChange={e => updateForm({ customText: e.target.value })} />
                    )}
                  </div>
                </div>

                {/* 适用条件（选填） */}
                <details className="mr-when-fold" open={mode === 'edit' && !!(form.stairType || form.project || form.urban || form.heightMin || form.heightMax || form.storeysMin || form.storeysMax)}>
                  <summary className="small muted">适用条件（选填）</summary>
                  <div className="mr-kv mr-kv-form" style={{ marginTop: 10 }}>
                    <label className="l" htmlFor="mr-when-stair">楼梯类型</label>
                    <select id="mr-when-stair" className="input" style={{ width: 'auto' }} value={form.stairType}
                      onChange={e => updateForm({ stairType: e.target.value as FormState['stairType'] })}>
                      <option value="">不限</option><option value="公共">公共楼梯</option><option value="套内">套内楼梯</option>
                    </select>
                    <label className="l" htmlFor="mr-when-proj">新建 / 改造</label>
                    <select id="mr-when-proj" className="input" style={{ width: 'auto' }} value={form.project}
                      onChange={e => updateForm({ project: e.target.value as FormState['project'] })}>
                      <option value="">不限</option><option value="新建">新建</option><option value="改造">改造</option>
                    </select>
                    <label className="l" htmlFor="mr-when-urban">城镇 / 非城镇</label>
                    <select id="mr-when-urban" className="input" style={{ width: 'auto' }} value={form.urban}
                      onChange={e => updateForm({ urban: e.target.value as FormState['urban'] })}>
                      <option value="">不限</option><option value="true">城镇住宅</option><option value="false">非城镇住宅</option>
                    </select>
                    <span className="l">建筑高度 (m)</span>
                    <span className="mr-inline-row">
                      <input className="input num" type="number" step="any" placeholder="最小" style={{ width: 88 }} value={form.heightMin}
                        onChange={e => updateForm({ heightMin: e.target.value })} />
                      <span className="muted">–</span>
                      <input className="input num" type="number" step="any" placeholder="最大" style={{ width: 88 }} value={form.heightMax}
                        onChange={e => updateForm({ heightMax: e.target.value })} />
                    </span>
                    <span className="l">建筑层数</span>
                    <span className="mr-inline-row">
                      <input className="input num" type="number" min={1} placeholder="最小" style={{ width: 88 }} value={form.storeysMin}
                        onChange={e => updateForm({ storeysMin: e.target.value })} />
                      <span className="muted">–</span>
                      <input className="input num" type="number" min={1} placeholder="最大" style={{ width: 88 }} value={form.storeysMax}
                        onChange={e => updateForm({ storeysMax: e.target.value })} />
                    </span>
                  </div>
                </details>

                {/* 校验结果 */}
                {validated && validated.ok && (
                  <div className="mr-val-box ok" role="status" data-testid="mr-val-ok">
                    <span>
                      校验通过：{validated.rule.metric === 'has_category' ? `${validated.rule.op} ${validated.rule.value}` : `${validated.rule.value} ${validated.rule.unit}（${validated.rule.op}）`}
                      {validated.rule.level ? `；不满足时为「${validated.rule.level}」` : ''}
                    </span>
                    {validated.reasons.map((rs, i) => (
                      <span key={i} className="mr-val-sub" data-testid="mr-val-reason">{rs}</span>
                    ))}
                    {validated.rule.source?.text && (
                      <span className="mr-val-sub" data-testid="mr-val-source">
                        {validated.rule.source.type === '条文' ? '原文：' : '原话：'}{validated.rule.source.text}
                      </span>
                    )}
                    {validated.warnings.map((w, i) => (
                      <span key={i} className="mr-val-sub" data-testid="mr-val-warn">{w}</span>
                    ))}
                    {(validated.rule.uncovered ?? []).length > 0 && (
                      <span className="mr-val-sub">系统判断不了的条件：{(validated.rule.uncovered ?? []).join('、')}（结论最多为「需核对」）</span>
                    )}
                  </div>
                )}
                {validated && !validated.ok && (
                  <div className="mr-val-box err" role="alert" data-testid="mr-val-err">
                    <strong>校验未通过</strong>
                    <ul>
                      {validated.errors.map((er, i) => <li key={i}>{er}</li>)}
                    </ul>
                  </div>
                )}
                {formErr && <div className="pd-err" role="alert" data-testid="mr-form-err">{formErr}</div>}

                <div className="mr-form-actions">
                  <button type="button" className="btn btn-secondary mr-btn-sm" data-testid="mr-validate-btn" disabled={validating || saving} onClick={() => void runValidate()}>
                    {validating ? '校验中……' : '校验'}
                  </button>
                  <span className="grow" />
                  <button type="button" className="btn btn-secondary mr-btn-sm" onClick={closeForm}>取消</button>
                  <button type="button" className="btn btn-primary mr-btn-pri" data-testid="mr-save-btn" disabled={!validated?.ok || saving} onClick={() => void submitForm()}>
                    {saving ? '保存中……' : mode === 'edit' ? '保存修改' : '收录为待验收'}
                  </button>
                </div>
              </section>
            ) : selectedRule ? (
              /* 右侧：规则详情 */
              <section className="mr-card" aria-label="规则详情" data-testid="mr-detail" data-rule-id={selectedRule.rule_id}>
                <div className="mr-card-head">
                  <span className="mr-head-title">
                    <h2 data-testid="mr-detail-name">{selectedRule.name}</h2>
                    <span className={statusTagClass(selectedRule.status)} data-testid="mr-detail-status">{selectedRule.status}</span>
                  </span>
                  <span className="mr-head-actions">
                    <button type="button" className="btn btn-secondary mr-btn-sm" data-testid="mr-edit-btn" disabled={actBusy} onClick={() => openEdit(selectedRule)}>编辑</button>
                    <button type="button" className="btn btn-secondary mr-btn-sm" data-testid="mr-pause-btn" disabled={actBusy} onClick={() => void togglePause(selectedRule)}>
                      {selectedRule.status === '已暂停' ? '恢复' : '暂停'}
                    </button>
                    <button type="button" className="btn btn-secondary mr-btn-sm mr-btn-danger" data-testid="mr-delete-btn" disabled={actBusy} onClick={() => setDelConfirm(c => !c)}>删除</button>
                  </span>
                </div>

                {delConfirm && (
                  <div className="mr-del-box" role="alertdialog" data-testid="mr-delete-confirm">
                    <span>确认删除规则「{selectedRule.name}」？项目中的勾选与试跑记录也会一起清除。</span>
                    <span className="mr-del-actions">
                      <button type="button" className="btn btn-secondary mr-btn-sm" data-testid="mr-delete-cancel" disabled={actBusy} onClick={() => setDelConfirm(false)}>取消</button>
                      <button type="button" className="btn mr-btn-sm pd-danger" data-testid="mr-delete-yes" disabled={actBusy} onClick={() => void doDelete(selectedRule)}>确认删除</button>
                    </span>
                  </div>
                )}

                {actErr && <div className="pd-err" role="alert" data-testid="mr-act-err">{actErr}</div>}

                <div className="mr-kv" data-testid="mr-detail-kv">
                  <span className="l">要求</span>
                  <span className="num" data-testid="mr-detail-req">{fullRequirement(selectedRule)}</span>
                  <span className="l">适用于</span>
                  <span data-testid="mr-detail-filter">{filterSummary(selectedRule)}</span>
                  <span className="l">不满足时</span>
                  <span data-testid="mr-detail-level">
                    {selectedRule.level}
                    {selectedRule.status === '待验收' ? '（待验收阶段结论最多为「需核对」）' : ''}
                  </span>
                  <span className="l">来源</span>
                  <span className="mr-src-detail">
                    <span data-testid="mr-detail-src-head">{sourceDetailHead(selectedRule)}</span>
                    {sourceDetailText(selectedRule) && <span className="small muted" data-testid="mr-detail-src-text">{sourceDetailText(selectedRule)}</span>}
                  </span>
                </div>

                {(() => {
                  const notes = [...(selectedRule.warnings ?? []), ...ruleHintNotes(selectedRule, catalog)]
                  if (!notes.length) return null
                  return (
                    <div className="mr-hint-box" data-testid="mr-detail-hints">
                      {notes.map((n, i) => <p key={i}>{n}</p>)}
                    </div>
                  )
                })()}

                {/* 生效范围：仅"应用到全局图纸自查"开关（不显示已在哪些项目启用） */}
                <div className="mr-section" data-testid="mr-scope-section">
                  <h3>生效范围</h3>
                  <div className="mr-switch-row">
                    <button
                      type="button"
                      role="switch"
                      aria-checked={selectedRule.global}
                      aria-label="应用到全局图纸自查"
                      data-testid="mr-global-switch"
                      className={'mr-switch' + (selectedRule.global ? ' on' : '')}
                      disabled={actBusy}
                      onClick={() => void toggleGlobal(selectedRule)}
                    >
                      <span className="mr-switch-knob" />
                    </button>
                    <span>应用到全局图纸自查</span>
                    <span className="small muted">打开后，不在项目里的图纸也查这条</span>
                  </div>
                </div>

                {/* 验收：选图纸试跑 + 计数 + 命中列表 + 确认有效 */}
                <div className="mr-section" data-testid="mr-trial-section">
                  <h3>验收</h3>
                  <div className="mr-trial-bar">
                    <label htmlFor="trial-drawing" className="small muted">试跑图纸</label>
                    <select
                      id="trial-drawing"
                      className="input mr-trial-select"
                      data-testid="mr-trial-select"
                      value={trialTaskId}
                      disabled={drawings.length === 0 || trialBusy}
                      onChange={e => { setTrialTaskId(e.target.value); setTrialErr('') }}
                    >
                      {drawings.length === 0
                        ? <option value="">暂无已完成的图纸</option>
                        : drawings.map(d => <option key={d.task_id} value={d.task_id}>{d.filename}</option>)}
                    </select>
                    <button
                      type="button"
                      className="btn btn-secondary mr-btn-sm"
                      data-testid="mr-trial-btn"
                      disabled={!trialTaskId || trialBusy || drawings.length === 0}
                      onClick={() => void runTrial(selectedRule)}
                    >
                      {trialBusy ? '试跑中……' : '试跑'}
                    </button>
                  </div>

                  {trialErr && <div className="pd-err" role="alert" data-testid="mr-trial-err">{trialErr}</div>}

                  {(() => {
                    const tr = trials[selectedRule.rule_id]
                    if (!tr) return null
                    const st = trialStatCounts(tr.result)
                    const nonPass = tr.result.items.filter(it => it.status !== '未发现问题')
                    const passItems = tr.result.items.filter(it => it.status === '未发现问题')
                    const showFail = selectedRule.status === '已验收' || st.fail > 0
                    const showSuggest = st.suggest > 0 || (selectedRule.status === '已验收' && selectedRule.level === '建议')
                    return (
                      <div className="mr-trial-result" data-testid="mr-trial-result">
                        <div className="mr-stats" data-testid="mr-trial-stats">
                          <span className="mr-stat mr-stat-pass"><b className="num">{st.pass}</b><span className="small">满足</span></span>
                          {showFail && <span className="mr-stat mr-stat-fail"><b className="num">{st.fail}</b><span className="small">问题</span></span>}
                          {showSuggest && <span className="mr-stat mr-stat-warn"><b className="num">{st.suggest}</b><span className="small">建议</span></span>}
                          <span className="mr-stat mr-stat-check"><b className="num">{st.check}</b><span className="small">需核对</span></span>
                          <span className="mr-stat mr-stat-none"><b className="num">{st.unreadable}</b><span className="small">读不出</span></span>
                        </div>
                        <ul className="mr-hits" data-testid="mr-trial-hits">
                          {nonPass.map((it, idx) => {
                            const dotCls = it.status === '问题' ? 'fail' : it.status === '建议' ? 'suggest' : 'check'
                            const locText = it.location?.text ? `${it.location.text}：` : ''
                            const canLocate = it.location?.x != null || !!it.location?.view || (it.figures?.length ?? 0) > 0 || !it.object_id.endsWith('-unavailable')
                            return (
                              <li key={it.object_id + idx} className="mr-hit" data-testid="mr-trial-hit">
                                <span className={'mr-hit-dot ' + dotCls} />
                                <span className="mr-hit-text">{locText}{it.status === '需核对' ? it.finding || it.brief : it.brief || it.finding}</span>
                                {canLocate && (
                                  <button type="button" className="btn btn-ghost small mr-hit-link" data-testid="mr-trial-locate" onClick={() => locateHit(tr.taskId, it)}>在图上看 ›</button>
                                )}
                              </li>
                            )
                          })}
                          {passItems.length > 0 && (
                            <li className="mr-hit" data-testid="mr-trial-pass-summary">
                              <span className="mr-hit-dot pass" />
                              <span className="mr-hit-text">其余 {passItems.length} 处满足</span>
                            </li>
                          )}
                        </ul>
                      </div>
                    )
                  })()}

                  {selectedRule.status === '待验收' && (
                    <div className="mr-accept-row">
                      <button type="button" className="btn btn-primary mr-btn-pri" data-testid="mr-confirm-btn" disabled={actBusy} onClick={() => void doConfirm(selectedRule)}>
                        确认有效
                      </button>
                      <span className="small muted">确认后这条规则与官方规则一样正常判定结论</span>
                    </div>
                  )}
                  {selectedRule.status === '已验收' && (
                    <div className="small mr-accepted-text" data-testid="mr-accepted-text">
                      {confirmedNote[selectedRule.rule_id] ?? '已验收 · 与官方规则一样正常判定结论'}
                    </div>
                  )}
                  {selectedRule.status === '已暂停' && (
                    <div className="small muted" data-testid="mr-paused-text">
                      {selectedRule.pause_reason ? `已暂停（${selectedRule.pause_reason}）` : '已暂停 · 恢复后参与检查'}
                    </div>
                  )}
                </div>
              </section>
            ) : (
              <section className="mr-card mr-card-empty" data-testid="mr-empty-detail">
                <p className="muted">点右上角「＋ 新建规则」创建第一条规则，或在图纸窗口的评论里直接告诉助手。</p>
                <button type="button" className="btn btn-primary mr-btn-pri" style={{ alignSelf: 'flex-start' }} onClick={openCreate}>＋ 新建规则</button>
              </section>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
