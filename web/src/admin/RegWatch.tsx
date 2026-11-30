// 管理后台"规范时效"页（画板 Ⓘ AdminTime.dc.html，方案 docs/阶段6方案_规范时效监测.md 第 6、10 节）：
// 抓取状态卡片 + 立即抓取、待确认 / 已处理 / 全部公告三个标签、公告详情与三个操作。只提醒、不自动改库。
import { useCallback, useEffect, useState } from 'react'
import { fmtStamp } from '../format'
import { AdminError, adminApi, type RegNoticeFilter, type RegNoticeRow, type RegWatchStatus } from './api'

const TABS: { id: RegNoticeFilter; t: string }[] = [
  { id: 'pending', t: '待确认' },
  { id: 'done', t: '已处理' },
  { id: 'all', t: '全部公告' },
]
const STATUS_LABEL: Record<RegNoticeRow['status'], string> = { pending: '待确认', ignored: '已忽略', checking: '核对中', written: '已写入', unrelated: '无关' }
const STATUS_TEXT: Partial<Record<RegNoticeRow['status'], string>> = {
  ignored: '已忽略：不改动规范库，用户端不显示提醒。',
  checking: '已确认有效：进入写入流程（修改条文、重建知识库）。写入完成前用户端继续显示「核对中」。写入完成后点“已写入”。',
  written: '已写入：用户端的提醒已消失。',
  unrelated: '与本库清单无关：只在“全部公告”里留档，用户端不显示。',
}
const ERROR_KIND: Record<string, string> = { network: '网络失败', http: '网站返回异常', parse: '页面结构变化，解析不到公告' }

/** 匹配依据的一项：后端给文字就原样显示；给对象时取常见字段拼成一句，都没有时显示原始 JSON */
function matchText(m: unknown): string {
  if (typeof m === 'string') return m
  if (m && typeof m === 'object') {
    const o = m as Record<string, unknown>
    const parts = ['text', 'code', 'where', 'position', 'location', 'note'].map(k => o[k]).filter(v => typeof v === 'string' && v) as string[]
    if (parts.length) return parts.join(' · ')
    return JSON.stringify(m)
  }
  return String(m)
}

function StatusTag({ status }: { status: RegNoticeRow['status'] }) {
  const cls = status === 'pending' ? 'rw-tag-pending' : status === 'checking' || status === 'written' ? 'rw-tag-ok' : 'rw-tag-grey'
  return <span className={`tag rw-tag ${cls}`} data-testid="notice-status">{STATUS_LABEL[status] ?? status}</span>
}

export function RegWatch({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [watch, setWatch] = useState<RegWatchStatus | null>(null)
  const [watchErr, setWatchErr] = useState('')
  const [tab, setTab] = useState<RegNoticeFilter>('pending')
  const [list, setList] = useState<RegNoticeRow[] | null>(null)
  const [listErr, setListErr] = useState('')
  const [sel, setSel] = useState<number | null>(null)
  const [running, setRunning] = useState(false)
  const [runMsg, setRunMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [actBusy, setActBusy] = useState(false)
  const [actErr, setActErr] = useState('')

  const fail = useCallback((e: unknown, set: (s: string) => void) => {
    if (e instanceof AdminError && e.status === 401) onUnauthorized(); else set(e instanceof Error ? e.message : '加载失败')
  }, [onUnauthorized])
  const loadWatch = useCallback(() => adminApi.regWatch().then(w => { setWatch(w); setWatchErr('') }).catch(e => fail(e, setWatchErr)), [fail])
  const loadList = useCallback((t: RegNoticeFilter) => adminApi.regNotices(t).then(d => {
    setList(d.notices); setListErr('')
    setSel(cur => (cur != null && d.notices.some(n => n.id === cur) ? cur : d.notices[0]?.id ?? null))
  }).catch(e => fail(e, setListErr)), [fail])

  useEffect(() => { loadWatch() }, [loadWatch])
  useEffect(() => { setList(null); setActErr(''); loadList(tab) }, [tab, loadList])

  const runNow = async () => {
    if (running) return
    setRunning(true); setRunMsg(null)
    try {
      await adminApi.regWatchRun()
      setRunMsg({ ok: true, text: '已触发抓取，状态已刷新' })
    } catch (e) {
      if (e instanceof AdminError && e.status === 401) { onUnauthorized(); return }
      setRunMsg({ ok: false, text: e instanceof AdminError && e.status === 429 ? '1 小时内只能手动抓取一次' : e instanceof Error ? e.message : '抓取失败' })
    } finally { setRunning(false) }
    loadWatch(); loadList(tab)
  }

  const act = async (n: RegNoticeRow, a: 'ignore' | 'confirm' | 'written') => {
    if (actBusy) return
    setActBusy(true); setActErr('')
    try { await adminApi.regNoticeAct(n.id, a) } catch (e) {
      if (e instanceof AdminError && e.status === 401) { onUnauthorized(); return }
      setActErr(e instanceof AdminError && e.status === 409 ? '这条公告的状态已经变了，列表已刷新' : e instanceof Error ? e.message : '操作失败')
    } finally { setActBusy(false) }
    loadList(tab)
  }

  const cur = list?.find(n => n.id === sel) ?? null
  const lr = watch?.last_run ?? null
  const every = watch ? (watch.interval_days === 7 ? '每周' : `每 ${watch.interval_days} 天`) : ''

  return (
    <div className="a-page" data-testid="reg-watch-page">
      <div className="a-toolbar">
        <h1 className="a-h1">规范时效</h1>
        <span className="rw-run">
          {watch && <span className="small muted num" data-testid="rw-freq">{watch.enabled ? `${every}自动抓取一次` : '自动抓取未开启'}</span>}
          <button className="btn btn-secondary" onClick={runNow} disabled={running} data-testid="rw-run">{running ? '抓取中……' : '立即抓取'}</button>
        </span>
      </div>
      {runMsg && <div className={runMsg.ok ? 'rw-note ok' : 'rw-note err'} role="status" data-testid="rw-run-msg">{runMsg.text}</div>}

      {watchErr && <div className="muted">{watchErr}</div>}
      {watch && (
        <div className="a-card rw-status" data-testid="rw-status">
          <span className="small muted">来源：<a href={watch.source_url} target="_blank" rel="noopener noreferrer" data-testid="rw-source">{watch.source_url}</a></span>
          {!lr && <strong className="muted" data-testid="rw-result">尚未抓取过</strong>}
          {lr && lr.ok && <strong className="rw-good" data-testid="rw-result">{fmtStamp(lr.finished_at ?? lr.started_at)} 抓取成功</strong>}
          {lr && !lr.ok && (
            <strong className="rw-bad" data-testid="rw-result">
              {fmtStamp(lr.finished_at ?? lr.started_at)} 抓取失败{lr.error_kind ? `（${ERROR_KIND[lr.error_kind] ?? lr.error_kind}）` : ''}{lr.message ? `：${lr.message}` : ''}
            </strong>
          )}
          {lr && lr.ok && <span className="small muted num" data-testid="rw-counts">新公告 {lr.new_count} 条，其中与清单相关 {lr.related_count} 条</span>}
          {lr && !lr.ok && watch.consecutive_failures > 0 && <span className="small muted num" data-testid="rw-fails">已连续失败 {watch.consecutive_failures} 次</span>}
          <span className="small muted num" data-testid="rw-last-success">上次成功：{watch.last_success_at ? fmtStamp(watch.last_success_at) : '还没有成功过'}</span>
        </div>
      )}

      <div className="rw-cols">
        <section className="rw-list" aria-label="公告列表">
          <div className="seg-tabs rw-tabs" role="tablist" aria-label="公告范围">
            {TABS.map(t => (
              <button key={t.id} role="tab" aria-selected={tab === t.id} className={'seg-tab' + (tab === t.id ? ' on' : '')} data-testid={`rw-tab-${t.id}`} onClick={() => setTab(t.id)}>{t.t}</button>
            ))}
          </div>
          {listErr && <div className="muted rw-pad">{listErr}</div>}
          {!list && !listErr && <div className="muted rw-pad">加载中……</div>}
          {list && list.length === 0 && <div className="muted rw-pad" data-testid="rw-empty">{tab === 'pending' ? '没有待确认的公告' : '没有公告'}</div>}
          {list && list.length > 0 && (
            <ul className="rw-items">
              {list.map(n => (
                <li key={n.id}>
                  <button className={'rw-item' + (n.id === sel ? ' on' : '')} data-testid="notice-item" data-id={n.id} aria-pressed={n.id === sel} onClick={() => { setSel(n.id); setActErr('') }}>
                    <span className="rw-item-head"><strong>{n.affected.length ? n.affected.map(a => a.code).join('、') : n.title}</strong><StatusTag status={n.status} /></span>
                    <span className="small">{n.change_type}</span>
                    <span className="small muted">{n.title}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="rw-detail" aria-label="公告详情" data-testid="rw-detail">
          {!cur && <div className="muted">选择左侧的一条公告查看详情</div>}
          {cur && (
            <>
              <div className="rw-detail-head"><h2>{cur.title}</h2><StatusTag status={cur.status} /></div>
              <dl className="rw-dl">
                <dt>变化类型</dt><dd data-testid="d-type">{cur.change_type}</dd>
                <dt>来源</dt><dd data-testid="d-src">{[cur.publisher, cur.published_date && `发布于 ${cur.published_date}`].filter(Boolean).join(' · ') || '—'}</dd>
                <dt>匹配依据</dt><dd data-testid="d-match">{cur.match.length ? cur.match.map((m, i) => <div key={i}>{matchText(m)}</div>) : '—'}</dd>
                <dt>影响</dt>
                <dd data-testid="d-impact">
                  {cur.affected.length === 0 ? '不在本库清单' : cur.affected.map(a => (
                    <div key={a.code}>《{a.name}》（{a.code}）{a.qa_enabled === undefined ? '' : a.qa_enabled ? ' · 参与问答检索' : ' · 不参与问答检索'}</div>
                  ))}
                </dd>
                {cur.attachments.length > 0 && (
                  <><dt>附件</dt><dd data-testid="d-attach">{cur.attachments.map((a, i) => <div key={i}><a href={a.url} target="_blank" rel="noopener noreferrer">{a.name || a.url}</a></div>)}</dd></>
                )}
                {cur.status_at && <><dt>处理记录</dt><dd className="num" data-testid="d-by">{[cur.status_by, fmtStamp(cur.status_at)].filter(Boolean).join(' · ')}</dd></>}
              </dl>
              <a className="rw-open" href={cur.source_url} target="_blank" rel="noopener noreferrer" data-testid="open-notice">打开公告原文</a>
              <p className="small muted rw-warn">只提醒、不自动改库：确认后按「修改条文 → 重建知识库」的流程写入，条文编号、数值、时效都以公告原文和 PDF 为准。</p>
              {STATUS_TEXT[cur.status] && <div className="rw-note ok" data-testid="d-done-text">{STATUS_TEXT[cur.status]}</div>}
              {actErr && <div className="rw-note err" role="alert" data-testid="rw-act-err">{actErr}</div>}
              {(cur.status === 'pending' || cur.status === 'checking') && (
                <div className="rw-actions">
                  {cur.status === 'pending' && <>
                    <button className="btn btn-secondary" disabled={actBusy} onClick={() => act(cur, 'ignore')} data-testid="act-ignore">与本库无关，忽略</button>
                    <button className="btn a-btn-pri" disabled={actBusy} onClick={() => act(cur, 'confirm')} data-testid="act-confirm">确认有效，进入写入流程</button>
                  </>}
                  {cur.status === 'checking' && <button className="btn a-btn-pri" disabled={actBusy} onClick={() => act(cur, 'written')} data-testid="act-written">已写入</button>}
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  )
}
