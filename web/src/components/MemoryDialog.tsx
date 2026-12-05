// 项目记忆 / 本窗口记忆弹窗（画板 Memory.dc.html）：类别筛选、＋ 添加、编辑、忘记（先确认）。
// 窗口在项目里时打开的是项目记忆（各窗口共用），不在项目里时打开本窗口记忆。
// 接口见 api.ts（docs/检索模块设计.md 第 7.10 节）；后端 400 / 409（重复、已满 50 / 20 条等）一律显示后端的 detail，前端不改写。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, addMemory, editMemory, forgetMemory, listMemories, listProjectCheckRules } from '../api'
import { fmtMD, fmtMDHM } from '../format'
import { getPanelCache, getPanelToken, panelKeys, putPanelCache, setPanelCache } from '../panelCache'
import { MEMORY_CATEGORIES, type CheckRule, type MemoryItem, type MemoryScope } from '../types'
import { RefreshButton } from './RefreshButton'
import { RULES_NOTE, RuleCards } from './drawing/rules/MemoryRules'

const MAX_LEN = 60
const ALL = '全部'
const RULES = '核对口径'      // 阶段 4：核对口径（画板 Ⓖ），数据来自口径接口，不是记忆的一类

/** 来源与参考次数（画板 m.src / m.uses）：自动写入取来源窗口，手动添加写"你添加"，导入的写文件名与导出人 */
export function memorySource(m: MemoryItem): string {
  if (m.origin === 'manual') return `你添加 · ${fmtMD(m.created_at)}`
  if (m.origin === 'import') return `导入自「${m.source?.file_name || '记忆文件'}」${m.source?.exported_by ? ` · 导出人 ${m.source.exported_by}` : ''} · ${fmtMD(m.created_at)}`
  const t = m.source?.window_title
  return `${t ? `来自窗口「${t}」` : '来自对话'} · ${fmtMDHM(m.created_at)}`
}
export const memoryUses = (n: number) => (n > 0 ? `参考过 ${n} 次` : '还没有被参考')

function CategorySelect({ value, onChange, testId, label }: { value: string; onChange: (v: string) => void; testId: string; label: string }) {
  return (
    <select className="input mem-cat-select" aria-label={label} value={value} data-testid={testId} onChange={e => onChange(e.target.value)}>
      {MEMORY_CATEGORIES.map(c => <option key={c} value={c}>{c}</option>)}
    </select>
  )
}

type MemoryProps = {
  scope: MemoryScope
  onClose: () => void
  onUnauthorized: () => void
}

export function MemoryDialog(props: MemoryProps) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') props.onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [props.onClose])

  const title = props.scope.kind === 'project' ? '项目记忆' : '本窗口记忆'
  return (
    <div className="mem-backdrop" data-testid="memory-backdrop">
      <section className="mem-panel" role="dialog" aria-label={title} data-testid="memory-dialog" data-scope={props.scope.kind}>
        <MemoryPanel {...props} />
      </section>
    </div>
  )
}

export function MemoryPanel({ scope, onClose, onCount, onChange, onUnauthorized, revision, transfer, refreshTestId = 'mem-refresh' }: MemoryProps & {
  onCount?: (n: number) => void
  onChange?: () => void
  revision?: number
  transfer?: React.ReactNode
  refreshTestId?: string
}) {
  const memKey = panelKeys.memories(scope)
  const rulesKey = scope.kind === 'project' ? panelKeys.projectCheckRules(scope.id) : null
  const [items, setItems] = useState<MemoryItem[] | null>(() => getPanelCache<MemoryItem[]>(memKey) ?? null)
  const [filter, setFilter] = useState<string>(ALL)
  const [adding, setAdding] = useState(false)
  const [newCat, setNewCat] = useState<string>(MEMORY_CATEGORIES[0])
  const [newText, setNewText] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState({ category: '', text: '' })
  const [confirming, setConfirming] = useState<string | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [rules, setRules] = useState<CheckRule[]>(() => (rulesKey ? getPanelCache<CheckRule[]>(rulesKey) ?? [] : []))
  const [ruleMsg, setRuleMsg] = useState('')
  const project = scope.kind === 'project'
  const aliveRef = useRef(true)
  useEffect(() => { aliveRef.current = true; return () => { aliveRef.current = false } }, [])

  const fail = useCallback((e: unknown, fallback: string) => {
    if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
    setErr(e instanceof Error ? e.message : fallback)
  }, [onUnauthorized])

  const apply = useCallback((list: MemoryItem[]) => { setItems(list); onCount?.(list.length) }, [onCount])

  useEffect(() => {
    let alive = true
    const cached = getPanelCache<MemoryItem[]>(memKey)
    const hadCache = cached !== undefined
    if (hadCache) {
      apply(cached)
    } else {
      setItems(null)
    }
    setErr('')
    const tok = getPanelToken(memKey)
    listMemories(scope).then(d => {
      if (!alive) return
      const ch = putPanelCache(memKey, d.memories, tok)
      if (ch === null) return
      if (ch || !hadCache) apply(d.memories)
    }).catch(e => {
      if (!alive) return
      if (e instanceof ApiError && e.status === 401) { onUnauthorized(); return }
      if (!hadCache) { setItems([]); fail(e, '没有读取到记忆，请重试') }
    })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope.kind, scope.id, revision])

  // 项目记忆里的核对口径：读不到（旧后端没有口径接口等）按没有口径处理，不打扰原来的记忆列表
  useEffect(() => {
    setRuleMsg('')
    if (scope.kind !== 'project' || !rulesKey) { setRules([]); return }
    const cached = getPanelCache<CheckRule[]>(rulesKey)
    const hadCache = cached !== undefined
    setRules(hadCache ? cached : [])
    let alive = true
    const tok = getPanelToken(rulesKey)
    listProjectCheckRules(scope.id).then(d => {
      if (!alive) return
      const ch = putPanelCache(rulesKey, d.rules, tok)
      if (ch === null) return
      if (ch || !hadCache) setRules(d.rules)
    }).catch(e => { if (alive && e instanceof ApiError && e.status === 401) onUnauthorized() })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope.kind, scope.id, revision])

  const doRefresh = useCallback(async () => {
    if (refreshing) return
    setRefreshing(true)
    setErr('')
    try {
      const [memRes, ruleRes] = await Promise.all([
        listMemories(scope),
        scope.kind === 'project' ? listProjectCheckRules(scope.id).catch(e => {
          if (e instanceof ApiError && e.status === 401) throw e
          return null
        }) : Promise.resolve(null),
      ])
      if (!aliveRef.current) return
      setPanelCache(memKey, memRes.memories)
      apply(memRes.memories)
      if (rulesKey && ruleRes) {
        setPanelCache(rulesKey, ruleRes.rules)
        setRules(ruleRes.rules)
      }
    } catch (e) {
      if (!aliveRef.current) return
      fail(e, '刷新失败，请重试')
    } finally {
      if (aliveRef.current) setRefreshing(false)
    }
  }, [apply, fail, memKey, refreshing, rulesKey, scope])

  const all = items ?? []
  const counts = useMemo(() => Object.fromEntries(MEMORY_CATEGORIES.map(c => [c, all.filter(m => m.category === c).length])), [all])
  const shown = filter === RULES ? [] : all.filter(m => filter === ALL || m.category === filter)
  const showRules = project && (filter === ALL || filter === RULES) && rules.length > 0
  const totalN = all.length + (project ? rules.length : 0)

  const saveNew = async () => {
    const text = newText.trim()
    if (!text) { setAdding(false); return }
    setBusy(true); setErr('')
    try {
      const m = await addMemory(scope, newCat, text)
      const next = [m, ...all]
      setPanelCache(memKey, next)
      apply(next); onChange?.(); setAdding(false); setNewText('')
    } catch (e) { fail(e, '没有添加成功，请重试') } finally { setBusy(false) }
  }
  const saveEdit = async (m: MemoryItem) => {
    const text = draft.text.trim()
    if (!text) { setErr('记忆内容不能为空'); return }
    setBusy(true); setErr('')
    try {
      const u = await editMemory(m.id, { category: draft.category, text })
      const next = all.map(x => (x.id === m.id ? u : x))
      setPanelCache(memKey, next)
      apply(next); onChange?.(); setEditing(null)
    } catch (e) { fail(e, '没有保存成功，请重试') } finally { setBusy(false) }
  }
  const doForget = async (m: MemoryItem) => {
    setBusy(true); setErr('')
    try {
      await forgetMemory(m.id)
      const next = all.filter(x => x.id !== m.id)
      setPanelCache(memKey, next)
      apply(next); onChange?.(); setConfirming(null)
    }
    catch (e) { fail(e, '没有忘记成功，请重试') } finally { setBusy(false) }
  }

  const title = project ? '项目记忆' : '本窗口记忆'
  const sub = scope.kind === 'project'
    ? `${scope.name}${scope.windows ? ` · ${scope.windows.qa + scope.windows.drawing} 个窗口共用（规范检索 ${scope.windows.qa}、图纸自查 ${scope.windows.drawing}）` : ''}`
    : `「${scope.title || '未命名窗口'}」`

  return (
    <>
        <div className="mem-head">
          <div className="mem-head-t">
            <div className="panel-head-row">
              <h2 data-testid="mem-title">{title} <span className="muted num mem-count" data-testid="mem-count">{totalN} 条</span></h2>
              <RefreshButton testId={refreshTestId} spinning={refreshing} onClick={() => void doRefresh()} />
            </div>
            <span className="small muted" data-testid="mem-sub">{sub}</span>
          </div>
          <button type="button" className="btn btn-secondary" data-testid="mem-close" onClick={onClose}>关闭</button>
        </div>
        {transfer}
        {filter === RULES && <p className="mem-note" data-testid="mem-rules-note">{RULES_NOTE}</p>}
        {filter !== RULES && <p className="mem-note" data-testid="mem-note">
          {project
            ? '对话中提到的项目事实、检查范围与回答偏好会自动记入。记忆不改变规则判定，只在本项目内使用。'
            : '对话中提到的项目事实、检查范围与回答偏好会自动记入。记忆不改变规则判定，只在这个窗口内使用。想让多个窗口共用，请新建项目，或右键窗口「移入项目」。'}
        </p>}

        <div className="mem-filters" role="group" aria-label="按类别筛选">
          {[ALL, ...MEMORY_CATEGORIES].map(c => {
            const n = c === ALL ? totalN : counts[c]
            return (
              <button key={c} type="button" className={'btn btn-secondary mem-f' + (filter === c ? ' on' : '')} aria-pressed={filter === c} data-testid={`mem-filter-${c}`} onClick={() => setFilter(c)}>{c} {n}</button>
            )
          })}
          {project && <button type="button" className={'btn btn-secondary mem-f' + (filter === RULES ? ' on' : '')} aria-pressed={filter === RULES} data-testid="mem-filter-stage4" onClick={() => setFilter(RULES)}>{RULES} {rules.length}</button>}
          <span className="grow" />
          {filter !== RULES && <button type="button" className="btn btn-primary" data-testid="mem-add" disabled={items === null} onClick={() => { setAdding(true); setEditing(null); setConfirming(null); setErr('') }}>＋ 添加</button>}
        </div>

        {err && <div className="pd-err" role="alert" data-testid="mem-error">{err}</div>}

        {adding && (
          <div className="mem-item mem-edit" data-testid="mem-new">
            <span className="small" style={{ color: 'var(--a700)' }}>新增一条</span>
            <div className="mem-edit-row">
              <CategorySelect value={newCat} onChange={setNewCat} testId="mem-new-category" label="记忆类别" />
              <span className="small muted num" data-testid="mem-new-len">{newText.length} / {MAX_LEN}</span>
            </div>
            <textarea className="input mem-ta" rows={2} maxLength={MAX_LEN} autoFocus value={newText} aria-label="记忆内容" data-testid="mem-new-text"
              placeholder="如：地下室不在本次自查范围" onChange={e => setNewText(e.target.value)} />
            <div className="mem-actions">
              <button type="button" className="btn btn-secondary" data-testid="mem-new-cancel" onClick={() => { setAdding(false); setNewText('') }}>取消</button>
              <button type="button" className="btn btn-primary" data-testid="mem-new-save" disabled={busy || !newText.trim()} onClick={saveNew}>保存</button>
            </div>
          </div>
        )}

        {items === null && <div className="muted small" role="status" data-testid="mem-loading">正在读取……</div>}
        {items !== null && shown.length === 0 && !showRules && <div className="muted mem-empty" data-testid="mem-empty">{filter === RULES ? '还没有核对口径。在图纸审查结果里点一项房间类别拿不准的需核对，勾选“记为核对口径”即可添加。' : all.length === 0 ? '还没有记忆。对话中提到的项目事实、检查范围与回答偏好会自动记入。' : '这个类别下没有记忆。'}</div>}
        <ul className="mem-list" data-testid="mem-list">
          {shown.map(m => {
            const isEdit = editing === m.id
            const isConfirm = confirming === m.id
            return (
              <li key={m.id} className={'mem-item' + (isEdit ? ' mem-edit' : '')} data-testid="mem-item" data-id={m.id}>
                {isEdit ? (
                  <>
                    <span className="small" style={{ color: 'var(--a700)' }}>编辑中 · {m.category}</span>
                    <div className="mem-edit-row">
                      <CategorySelect value={draft.category} onChange={v => setDraft({ ...draft, category: v })} testId="mem-edit-category" label="记忆类别" />
                      <span className="small muted num">{draft.text.length} / {MAX_LEN}</span>
                    </div>
                    <textarea className="input mem-ta" rows={2} maxLength={MAX_LEN} autoFocus value={draft.text} aria-label="记忆内容" data-testid="mem-edit-text"
                      onChange={e => setDraft({ ...draft, text: e.target.value })} />
                    <div className="mem-edit-foot">
                      <span className="mem-meta"><span>{memorySource(m)}</span></span>
                      <span className="mem-actions">
                        <button type="button" className="btn btn-secondary" data-testid="mem-edit-cancel" onClick={() => { setEditing(null); setErr('') }}>取消</button>
                        <button type="button" className="btn btn-primary" data-testid="mem-edit-save" disabled={busy || !draft.text.trim()} onClick={() => saveEdit(m)}>保存</button>
                      </span>
                    </div>
                  </>
                ) : (
                  <>
                    <div className="mem-row">
                      <span><span className="tag tag-grey mem-tag" data-testid="mem-cat">{m.category}</span><span data-testid="mem-text">{m.text}</span></span>
                      <span className="mem-row-btns">
                        <button type="button" className="btn btn-ghost" data-testid="mem-edit" onClick={() => { setEditing(m.id); setDraft({ category: m.category, text: m.text }); setConfirming(null); setAdding(false); setErr('') }}>编辑</button>
                        <button type="button" className="btn btn-ghost" data-testid="mem-forget" onClick={() => { setConfirming(m.id); setEditing(null); setAdding(false); setErr('') }}>忘记</button>
                      </span>
                    </div>
                    <span className="mem-meta"><span data-testid="mem-source">{memorySource(m)}</span><span className="num" data-testid="mem-uses">{memoryUses(m.uses)}</span></span>
                    {isConfirm && (
                      <div className="mem-confirm" data-testid="mem-forget-box">
                        <span className="grow">{project ? '忘记这条记忆？项目里的所有窗口之后都不再参考它；已经给出的回答与检查结果不变。' : '忘记这条记忆？这个窗口之后不再参考它；已经给出的回答与检查结果不变。'}</span>
                        <button type="button" className="btn btn-secondary" data-testid="mem-forget-cancel" onClick={() => setConfirming(null)}>取消</button>
                        <button type="button" className="btn mem-danger" data-testid="mem-forget-confirm" disabled={busy} onClick={() => doForget(m)}>忘记</button>
                      </div>
                    )}
                  </>
                )}
              </li>
            )
          })}
          {showRules && <RuleCards rules={rules} onChange={next => { if (rulesKey) setPanelCache(rulesKey, next); setRules(next); onChange?.() }} onMsg={setRuleMsg} onUnauthorized={onUnauthorized} onClose={onClose} />}
        </ul>
        {ruleMsg && <div className="rl-msg" role="status" data-testid="mem-rule-msg">{ruleMsg}</div>}
    </>
  )
}
