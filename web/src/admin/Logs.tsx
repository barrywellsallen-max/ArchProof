import { useCallback, useEffect, useState } from 'react'
import { AdminViewContext } from '../components/tier'
import { AnswerView } from '../components/AnswerView'
import { FileName } from '../components/drawing/FileName'
import { FigureViewerProvider } from '../components/drawing/figures'
import { DrawingResultView } from '../components/drawing/Result'
import { LightboxProvider } from '../components/Lightbox'
import type { DrawingTask } from '../types'
import { adminApi, isTask, type Choices, type Filters, type LogDetailData, type LogRow, type TaskRow } from './api'
import { DRAWING_STATUS, MODE_LABEL, MODULE_LABEL, Pager, RES_LABEL, fmtTime } from './ui'

const MODES = ['FULL', 'LIMITED', 'FALLBACK', 'CLARIFY', 'OUTLINE', 'DEPRECATED', 'GET_CLAUSE', 'SEARCH', 'CHAT']
const noop = () => {}

function tagText(x: { major: string; years: string; org: string }) {
  return [x.major, x.years, x.org].filter(Boolean).join(' · ')
}

/** V0.5.1：开发期关闭了图纸额度或自动删除时，图纸页（日志筛选"图纸自查"、图纸记录详情）顶部的提示 */
export function DevNotice({ notices }: { notices: string[] }) {
  return <div className="notice dev-notice" role="status" data-testid="drawing-dev-notice">{notices.join('；')}</div>
}

/** 对话与图纸记录（规范检索与图纸自查合并，带筛选与分页）；支持一键只看 👎 反馈并展示原因。 */
export function Logs({ choices, uids, onUnauthorized, drawingNotices = [] }: {
  choices: Choices; uids: string[]; onUnauthorized: () => void; drawingNotices?: string[]
}) {
  const [draft, setDraft] = useState<Filters>({})
  const [filters, setFilters] = useState<Filters>({})
  const [page, setPage] = useState(1)
  const [data, setData] = useState<{ total: number; page_size: number; items: LogRow[] } | null>(null)
  const [err, setErr] = useState('')
  const [open, setOpen] = useState<number | null>(null)
  const [task, setTask] = useState<TaskRow | null>(null)
  const eff: Filters = filters
  const showDownReason = eff.feedback === 'down'

  useEffect(() => {
    let alive = true
    setErr('')
    adminApi.logs(eff, page, 20).then(d => { if (alive) setData(d) }).catch(e => {
      if (!alive) return
      if (e.status === 401) onUnauthorized(); else setErr(e.message)
    })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(eff), page, onUnauthorized])

  const set = (k: keyof Filters, v: string | boolean) => setDraft(d => ({ ...d, [k]: v }))
  const mod = draft.module ?? ''
  const drawing = mod === 'drawing'               // 选“图纸自查”：隐藏只适用于问答的筛选项，显示“图纸状态”
  const apply = () => {
    const f: Filters = { ...draft }
    if (f.module !== 'drawing') delete f.drawing_status
    else { delete f.mode; delete f.feedback; delete f.resolution; delete f.kind }
    setFilters(f); setPage(1)
  }
  const reset = () => { setDraft({}); setFilters({}); setPage(1) }
  const toggleDownOnly = () => {
    if (eff.feedback === 'down') {
      const next = { ...draft }; delete next.feedback
      const nextF = { ...filters }; delete nextF.feedback
      setDraft(next); setFilters(nextF); setPage(1)
    } else {
      const next = { ...draft, module: draft.module === 'drawing' ? '' : draft.module, feedback: 'down' }
      delete next.drawing_status
      setDraft(next); setFilters(next); setPage(1)
    }
  }

  return (
    <div className="a-page" data-testid="logs-page">
      <div className="a-toolbar">
        <h1 className="a-h1">对话与图纸记录</h1>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button
            type="button"
            className={'btn ' + (showDownReason ? 'a-btn-pri' : 'btn-secondary')}
            onClick={toggleDownOnly}
            data-testid="filter-down-only"
          >
            {showDownReason ? '已筛选：只看 👎 反馈' : '只看 👎 反馈'}
          </button>
          <a className="btn btn-secondary" href={adminApi.exportUrl(eff)} data-testid="export" download>导出 xlsx（当前筛选）</a>
        </div>
      </div>
      {filters.module === 'drawing' && drawingNotices.length > 0 && <DevNotice notices={drawingNotices} />}
      <form className="a-filters" data-testid="filters" onSubmit={e => { e.preventDefault(); apply() }}>
        <label>模块<select value={mod} onChange={e => set('module', e.target.value)} data-testid="f-module"><option value="">全部</option><option value="qa">规范检索</option><option value="drawing">图纸自查</option></select></label>
        <label>用户编号<select value={draft.uid ?? ''} onChange={e => set('uid', e.target.value)} data-testid="f-uid"><option value="">全部</option>{uids.map(u => <option key={u}>{u}</option>)}</select></label>
        <label>专业<select value={draft.major ?? ''} onChange={e => set('major', e.target.value)} data-testid="f-major"><option value="">全部</option>{[...choices.major, '未填写'].map(m => <option key={m}>{m}</option>)}</select></label>
        <label>起始日期<input type="date" value={draft.date_from ?? ''} onChange={e => set('date_from', e.target.value)} data-testid="f-from" /></label>
        <label>结束日期<input type="date" value={draft.date_to ?? ''} onChange={e => set('date_to', e.target.value)} data-testid="f-to" /></label>
        {drawing && (
          <label>图纸状态<select value={draft.drawing_status ?? ''} onChange={e => set('drawing_status', e.target.value)} data-testid="f-drawing-status"><option value="">全部</option>{DRAWING_STATUS.map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        )}
        {!drawing && <label>档位<select value={draft.mode ?? ''} onChange={e => set('mode', e.target.value)} data-testid="f-mode"><option value="">全部</option>{MODES.map(m => <option key={m} value={m}>{m} {MODE_LABEL[m]}</option>)}</select></label>}
        {!drawing && (
          <label>反馈<select value={draft.feedback ?? ''} onChange={e => set('feedback', e.target.value)} data-testid="f-feedback"><option value="">全部</option><option value="up">👍</option><option value="down">👎</option><option value="none">未评价</option></select></label>
        )}
        {!drawing && <label>对话解决状态<select value={draft.resolution ?? ''} onChange={e => set('resolution', e.target.value)} data-testid="f-resolution"><option value="">全部</option>{Object.entries(RES_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}<option value="none">未确认</option></select></label>}
        {!drawing && <label>规定任务 / 自主<select value={draft.kind ?? ''} onChange={e => set('kind', e.target.value)} data-testid="f-kind"><option value="">全部</option><option value="task">规定任务</option><option value="self">自主提问</option></select></label>}
        <label className="chk"><input type="checkbox" checked={!!draft.abnormal} onChange={e => set('abnormal', e.target.checked)} data-testid="f-abnormal" />仅看异常</label>
        <span className="a-filter-btns"><button className="btn btn-primary" type="submit" data-testid="apply">查询</button><button className="btn btn-secondary" type="button" onClick={reset} data-testid="reset">重置</button></span>
      </form>

      {err && <div className="muted">{err}</div>}
      <div className="a-table-wrap">
        <table className="a-table" data-testid="logs-table">
          <thead>
            <tr><th>时间</th><th>模块</th><th>用户</th><th>问题 / 图纸文件</th><th>档位 / 状态</th><th>反馈</th>{showDownReason && <th>👎 原因</th>}<th>耗时</th><th>对话解决 / 重新检查</th><th>类型 / 计次</th><th>异常</th></tr>
          </thead>
          <tbody>
            {data && data.items.length === 0 && <tr><td colSpan={showDownReason ? 11 : 10} className="muted">没有符合条件的记录</td></tr>}
            {data?.items.map(i => isTask(i) ? (
              <tr key={'t' + i.task_id} className="clickable" data-testid="log-row" data-record="task" data-task={i.task_id} onClick={() => setTask(i)}>
                <td className="num nowrap">{fmtTime(i.created_at)}</td>
                <td className="nowrap"><span className="tag tag-outline" data-testid="row-module">{MODULE_LABEL.drawing}</span></td>
                <td className="nowrap"><b data-testid="row-uid">{i.uid}</b> <span className="small muted">{i.major}</span></td>
                <td>
                  <div className="fname-cell" data-testid="row-filename"><FileName name={i.filename} /></div>
                  {i.counts && <div className="small muted" data-testid="row-counts">问题 {i.counts.问题} · 建议 {i.counts.建议} · 需核对 {i.counts.需核对} · 未发现问题 {i.counts.未发现问题}</div>}
                </td>
                <td className="nowrap"><span className="tag tag-neutral" data-testid="row-status">{i.drawing_status_label}</span></td>
                <td><span className="muted">—</span></td>
                {showDownReason && <td />}
                <td className="num nowrap">{i.seconds == null ? '—' : `${i.seconds} 秒`}</td>
                <td className="nowrap small" data-testid="row-recheck">重新检查 {i.recheck_count} 次 · 对话 {i.chat_turns} 轮</td>
                <td className="nowrap small" data-testid="row-counted">{i.counted ? '计入额度' : '不计额度'}</td>
                <td className="nowrap">{i.abnormal ? <span className="tag tag-outline" data-testid="row-abnormal" title={i.error}>{i.error || '异常'}</span> : ''}</td>
              </tr>
            ) : (
              <tr key={i.turn_id} className="clickable" data-testid="log-row" data-record="turn" data-turn={i.turn_id} onClick={() => setOpen(i.turn_id)}>
                <td className="num nowrap">{fmtTime(i.created_at)}</td>
                <td className="nowrap"><span className={'tag ' + (i.module === 'drawing' ? 'tag-outline' : 'tag-grey')} data-testid="row-module">{MODULE_LABEL[i.module ?? 'qa']}</span></td>
                <td className="nowrap"><b data-testid="row-uid">{i.uid}</b> <span className="small muted">{i.major}</span></td>
                <td><div className="q-cell">{i.question}{i.deleted && <> <span className="tag tag-grey" data-testid="row-deleted">已删除</span></>}</div>{i.filename && <div className="small muted" data-testid="row-filename"><FileName name={i.filename} /></div>}
                  {i.comment && <div className="small muted" data-testid="row-comment">{i.comment}</div>}</td>
                <td className="nowrap"><span className="tag tag-neutral">{i.mode}</span></td>
                <td>{i.feedback === 1 ? '👍' : i.feedback === -1 ? '👎' : <span className="muted">—</span>}</td>
                {showDownReason && <td data-testid="row-reason">{i.feedback_reason || <span className="muted">（未填原因）</span>}</td>}
                <td className="num nowrap">{i.total_s == null ? '—' : `${i.total_s} 秒`}</td>
                <td className="nowrap">{i.resolution ? RES_LABEL[i.resolution] : <span className="muted">未确认</span>}</td>
                <td className="nowrap">{i.kind === 'task' ? '规定任务' : '自主'}</td>
                <td className="nowrap">{i.abnormal ? <span className="tag tag-outline" data-testid="row-abnormal">{i.flags.timeout ? '超时失败' : i.flags.fallback ? '改用条文列表' : '调度降级'}</span> : ''}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data && <Pager page={page} pageSize={data.page_size} total={data.total} onPage={setPage} />}
      {open !== null && <LogDetail id={open} onClose={() => setOpen(null)} onUnauthorized={onUnauthorized} />}
      {task && <TaskDetail t={task} onClose={() => setTask(null)} notices={drawingNotices} />}
    </div>
  )
}

/** 图纸上传记录的详情：上面是记录字段，下面是管理员只读的结果页（复用结果页组件，不带修改表单和图纸助手）。到期 410 显示后端给的说明。 */
function TaskDetail({ t, onClose, notices = [] }: { t: TaskRow; onClose: () => void; notices?: string[] }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return (
    <div className="a-drawer-backdrop" onClick={e => { if (e.target === e.currentTarget) onClose() }}>
      <aside className="a-drawer" role="dialog" aria-label="图纸记录" data-testid="task-detail">
        <div className="a-drawer-head"><h3>图纸记录</h3><button className="btn btn-secondary" onClick={onClose} data-testid="detail-close">关闭</button></div>
        <div className="a-drawer-body">
          {notices.length > 0 && <DevNotice notices={notices} />}
          <div className="kv-grid">
            <KV k="时间">{fmtTime(t.created_at)}</KV>
            <KV k="用户" testId="d-user">{t.uid} <span className="muted small">{tagText(t) || '无画像标签'}</span></KV>
            <KV k="文件名" testId="d-filename"><FileName name={t.filename} /></KV>
            <KV k="图纸状态" testId="d-status">{t.drawing_status_label}{t.overall && <>　总体结论：{t.overall}</>}</KV>
            <KV k="四档计数（按检查项）" testId="d-counts">{t.counts ? `问题 ${t.counts.问题}　建议 ${t.counts.建议}　需核对 ${t.counts.需核对}　未发现问题 ${t.counts.未发现问题}` : '—'}</KV>
            <KV k="处理耗时">{t.seconds == null ? '—' : `${t.seconds} 秒`}</KV>
            <KV k="是否计入额度">{t.counted ? '计入' : '不计入'}</KV>
            <KV k="重新检查 / 对话">{t.recheck_count} 次 / {t.chat_turns} 轮</KV>
            {t.error && <KV k="失败原因" testId="d-error">{t.error}</KV>}
            <KV k="任务编号" testId="d-task">{t.task_id}</KV>
          </div>
          {['done', 'unsupported', 'incomplete', 'partial'].includes(t.drawing_status) || t.drawing_status === 'expired'
            ? <TaskResult taskId={t.task_id} />
            : <div className="small muted" data-testid="d-no-result">这条记录没有结果页（{t.drawing_status_label}）。</div>}
        </div>
      </aside>
    </div>
  )
}

/** 管理员只读的图纸结果页：GET /api/admin/drawing/check/{task_id}（可带 ?version=n）。 */
function TaskResult({ taskId: first }: { taskId: string }) {
  const [taskId, setTaskId] = useState(first)          // V0.5：同一份图纸的各版是不同任务，在这里切换
  useEffect(() => setTaskId(first), [first])
  const [task, setTask] = useState<DrawingTask | null>(null)
  const [err, setErr] = useState<{ status: number; message: string; body: Record<string, unknown> } | null>(null)
  const [switching, setSwitching] = useState(false)
  useEffect(() => {
    let alive = true
    setTask(null); setErr(null)
    adminApi.drawingTask(taskId).then(t => { if (alive) setTask(t) }).catch(e => { if (alive) setErr({ status: e.status ?? 0, message: e.message, body: e.body ?? {} }) })
    return () => { alive = false }
  }, [taskId])
  const pick = (v: number) => {
    setSwitching(true)
    adminApi.drawingTask(taskId, v).then(setTask).catch(e => setErr({ status: e.status ?? 0, message: e.message, body: e.body ?? {} })).finally(() => setSwitching(false))
  }
  if (err) {
    const b = err.body
    return (
      <div className="a-box" role="status" data-testid="d-result-error" data-status={err.status}>
        <div data-testid="d-result-error-text">{err.message}</div>
        {err.status === 410 && (b.file_name != null || b.seconds != null) && (
          <div className="small muted" data-testid="d-expired-stats" style={{ marginTop: 6 }}>
            仅保留的统计信息：{b.file_name ? `文件 ${String(b.file_name)}　` : ''}{b.seconds != null ? `耗时 ${String(b.seconds)} 秒　` : ''}{b.counted != null ? (b.counted ? '计入额度　' : '不计额度　') : ''}重新检查 {String(b.recheck_count ?? 0)} 次
          </div>
        )}
      </div>
    )
  }
  if (!task) return <div className="muted small" data-testid="d-result-loading">正在读取结果……</div>
  if (!task.result) return <div className="small muted" data-testid="d-no-result">没有结果页。</div>
  return (
    <FigureViewerProvider>
      <div className="admin-result" data-testid="admin-result">
        {(task.revisions?.length ?? 0) > 1 && <div className="small muted" data-testid="d-revisions">共 {task.revisions!.length} 版：{task.revisions!.map(r => `第 ${r.revision} 版${r.recheck?.summary_text ? `（${r.recheck.summary_text}）` : ''}`).join('；')}</div>}
        <DrawingResultView task={task} switching={switching} onPickVersion={pick} readOnly onPickRevision={setTaskId} />
      </div>
    </FigureViewerProvider>
  )
}

function KV({ k, children, testId }: { k: string; children: React.ReactNode; testId?: string }) {
  return <div className="kv" data-testid={testId}><span className="k">{k}</span><span className="v">{children}</span></div>
}

export function LogDetail({ id, onClose, onUnauthorized }: { id: number; onClose: () => void; onUnauthorized: () => void }) {
  const [d, setD] = useState<LogDetailData | null>(null)
  const [err, setErr] = useState('')
  const load = useCallback(() => {
    adminApi.detail(id).then(setD).catch(e => { if (e.status === 401) onUnauthorized(); else setErr(e.message) })
  }, [id, onUnauthorized])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])

  return (
    <div className="a-drawer-backdrop" onClick={e => { if (e.target === e.currentTarget) onClose() }}>
      <aside className="a-drawer" role="dialog" aria-label="问答详情" data-testid="log-detail">
        <div className="a-drawer-head"><h3>问答详情</h3><button className="btn btn-secondary" onClick={onClose} data-testid="detail-close">关闭</button></div>
        {err && <div className="muted">{err}</div>}
        {!d && !err && <div className="muted">加载中……</div>}
        {d && (
          <div className="a-drawer-body">
            <div className="kv-grid">
              <KV k="时间">{fmtTime(d.created_at)}</KV>
              <KV k="用户" testId="d-user">{d.uid} <span className="muted small">{tagText(d) || '无画像标签'}</span></KV>
              <KV k="该用户第几条">{d.seq}（{d.kind === 'task' ? '规定任务' : '自主提问'}）</KV>
              <KV k="档位 / 路由">{d.mode} {MODE_LABEL[d.mode] ?? ''} / {d.route || '—'}</KV>
              <KV k="整轮耗时">{d.total_s == null ? '—' : `${d.total_s} 秒`}　token {d.tokens}</KV>
              <KV k="对话解决状态" testId="d-resolution">{d.resolution ? RES_LABEL[d.resolution] : '未确认'}</KV>
              <KV k="反馈" testId="d-feedback">{d.feedback === 1 ? '👍' : d.feedback === -1 ? '👎' : '未评价'}{d.feedback_reason && <>　原因：{d.feedback_reason}</>}</KV>
              {d.module === 'drawing' && <KV k="模块 / 图纸" testId="d-module">图纸自查　{d.filename}</KV>}
              {d.comment && <KV k="图上评论" testId="d-comment">{d.comment.replace(/^图上评论：/, '')}{d.deleted && <> <span className="tag tag-grey" data-testid="d-deleted">已删除</span></>}</KV>}
              {!d.comment && d.deleted && <KV k="状态" testId="d-deleted">已删除</KV>}
              <KV k="异常">{d.abnormal ? [d.flags.timeout && '整轮超时失败', d.flags.fallback && '改用条文列表', d.flags.degraded && '调度降级'].filter(Boolean).join('、') : '无'}</KV>
            </div>
            <h4>问题</h4>
            <div className="a-box" data-testid="d-question">{d.question}</div>
            {d.rewritten && d.rewritten !== d.question && <><div className="small muted">改写后</div><div className="a-box" data-testid="d-rewritten">{d.rewritten}</div></>}
            {Object.keys(d.project).length > 0 && <KV k="项目信息" testId="d-project">{Object.entries(d.project).map(([k, v]) => `${k} ${v}`).join('；')}</KV>}
            <h4>工具调用</h4>
            <table className="a-table" data-testid="d-tools">
              <thead><tr><th>工具</th><th>参数</th><th>状态</th><th>耗时</th></tr></thead>
              <tbody>
                {d.tools.length === 0 && <tr><td colSpan={4} className="muted">没有调用工具</td></tr>}
                {d.tools.map((t, i) => (
                  <tr key={i}>
                    <td className="nowrap">{t.name}{t.by && <span className="small muted">（{t.by}）</span>}</td>
                    <td className="small">{JSON.stringify(t.args ?? {})}</td>
                    <td className="small">{t.status}{t.mode ? ` / ${t.mode}` : ''}{(t.error || t.errors?.length) && <div className="muted">{t.error || t.errors?.join('；')}</div>}</td>
                    <td className="num nowrap">{t.ms != null ? `${(t.ms / 1000).toFixed(1)} 秒` : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="small muted" data-testid="d-stages">各阶段耗时（秒）：{Object.entries(d.stages).filter(([, v]) => typeof v === 'number').map(([k, v]) => `${k} ${(v / 1000).toFixed(1)}`).join('　')}</div>
            <h4>回答</h4>
            {d.legacy
              ? <div className="a-box" data-testid="d-legacy"><span className="tag tag-grey">早期记录，仅显示文字</span><div style={{ whiteSpace: 'pre-wrap', marginTop: 8 }}>{d.answer}</div></div>
              : (
                <LightboxProvider>
                  <AdminViewContext.Provider value>
                    <div className="a-answer" data-testid="d-answer">
                      <AnswerView res={d.result!} activeCite={null} onCite={noop} onAsk={noop} onShowStandards={noop} />
                    </div>
                  </AdminViewContext.Provider>
                </LightboxProvider>
              )}
          </div>
        )}
      </aside>
    </div>
  )
}
