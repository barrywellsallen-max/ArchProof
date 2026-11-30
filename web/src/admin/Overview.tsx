import { useEffect, useState } from 'react'
import { fmtStamp } from '../format'
import { adminApi, type Overview as OverviewData, type SourceStats } from './api'
import { AvgView, Card, LineChart, MODE_LABEL, RatioView, pct } from './ui'

const RANGES = [{ v: 'today', t: '今天' }, { v: '7d', t: '近 7 天' }, { v: 'all', t: '全部' }]
const MODES = ['FULL', 'LIMITED', 'FALLBACK', 'CLARIFY', 'OUTLINE', 'DEPRECATED', 'GET_CLAUSE', 'SEARCH', 'CHAT']

/** 一类回答的指标卡：回答数、对话数、好评率、问题解决率 */
function SourceBlock({ title, s, testId, note }: { title: string; s: SourceStats; testId: string; note: string }) {
  return (
    <div data-testid={testId}>
      <h4 className="a-sub">{title}</h4>
      <div className="small muted" style={{ marginBottom: 8 }}>{note}</div>
      <div className="a-grid a-grid-2">
        <Card title="回答数" testId={`${testId}-answers`}><b className="num">{s.answers}</b></Card>
        <Card title="对话数" testId={`${testId}-sessions`}><b className="num">{s.sessions}</b></Card>
        <Card title="好评率" testId={`${testId}-good`} hint={`👍 ${s.up} / 👎 ${s.down}`}><RatioView r={s.good_rate} testId={`${testId}-good-r`} /></Card>
        <Card title="问题解决率" testId={`${testId}-resolution`} hint={`部分解决 ${s.resolution.partial} / 未解决 ${s.resolution.unresolved} / 跳过 ${s.resolution.skipped}`}>
          <RatioView r={s.resolution.rate} testId={`${testId}-resolution-r`} /></Card>
      </div>
    </div>
  )
}

export function Overview({ onUnauthorized }: { onUnauthorized: () => void }) {
  const [range, setRange] = useState('7d')
  const [o, setO] = useState<OverviewData | null>(null)
  const [err, setErr] = useState('')

  useEffect(() => {
    let alive = true
    setErr('')
    adminApi.overview(range).then(d => { if (alive) setO(d) }).catch(e => {
      if (!alive) return
      if (e.status === 401) onUnauthorized(); else setErr(e.message)
    })
    return () => { alive = false }
  }, [range, onUnauthorized])

  const maxMode = Math.max(1, ...Object.values(o?.modes ?? {}))
  return (
    <div className="a-page" data-testid="overview">
      <div className="a-toolbar">
        <h1 className="a-h1">概览</h1>
        <div className="seg-tabs" role="tablist" aria-label="时间范围">
          {RANGES.map(r => (
            <button key={r.v} role="tab" aria-selected={range === r.v} className={'seg-tab' + (range === r.v ? ' on' : '')} data-testid={`range-${r.v}`} onClick={() => setRange(r.v)}>{r.t}</button>
          ))}
        </div>
      </div>
      {o?.reg_watch_alert && (
        <div className="a-alert" role="alert" data-testid="reg-watch-alert">
          <strong>规范时效抓取已连续失败 {o.reg_watch_alert.consecutive_failures} 次</strong>
          {o.reg_watch_alert.last_error && <span data-testid="reg-watch-alert-error">最近错误：{o.reg_watch_alert.last_error}</span>}
          <span className="num" data-testid="reg-watch-alert-last">上次成功：{o.reg_watch_alert.last_success_at ? fmtStamp(o.reg_watch_alert.last_success_at) : '还没有成功过'}</span>
          <a href="#/regwatch" data-testid="reg-watch-alert-link">去“规范时效”页查看</a>
        </div>
      )}
      {err && <div className="muted">{err}</div>}
      {!o && !err && <div className="muted">加载中……</div>}
      {o && (
        <>
          <h3 className="a-sec">问题是否解决（核心指标）</h3>
          <div className="a-grid">
            <Card title="问题解决率" testId="m-resolution" hint="已解决对话 ÷ 已确认对话（不含跳过）"><RatioView r={o.resolution.rate} testId="m-resolution-r" /></Card>
            <Card title="部分解决 / 未解决 / 跳过" testId="m-res-split" hint={`未确认 ${o.resolution.unconfirmed} 个对话`}>
              <span className="num" data-testid="m-res-split-v"><b>{o.resolution.partial}</b> / <b>{o.resolution.unresolved}</b> / <b>{o.resolution.skipped}</b></span>
            </Card>
            <Card title="好评率" testId="m-good" hint="👍 ÷（👍 + 👎），按每轮最新评价"><RatioView r={o.good_rate} testId="m-good-r" /></Card>
            <Card title="👍 / 👎 / 未评价" testId="m-fb-split"><span className="num"><b>{o.up}</b> / <b>{o.down}</b> / <b>{o.unrated}</b></span></Card>
          </div>

          <h3 className="a-sec">样本与覆盖</h3>
          <div className="a-grid">
            <Card title="参与用户数" testId="m-participants" hint={`共 ${o.total_users} 个账号`}><b className="num">{o.participants}</b></Card>
            <Card title="对话数" testId="m-sessions"><b className="num">{o.sessions}</b></Card>
            <Card title="回答数（= 提问数）" testId="m-turns"><b className="num">{o.answers}</b></Card>
            <Card title="反馈覆盖率" testId="m-coverage" hint="有评价的回答 ÷ 全部回答"><RatioView r={o.feedback_coverage} testId="m-coverage-r" /></Card>
            <Card title="解决确认率" testId="m-confirm" hint="已确认的对话 ÷ 有回答的对话"><RatioView r={o.confirm_rate} testId="m-confirm-r" /></Card>
          </div>

          <h3 className="a-sec">使用意愿</h3>
          <div className="a-grid">
            <Card title="人均自主提问数" testId="m-self" hint={`前 ${o.task_question_count} 条为规定任务，之后为自主提问`}><AvgView a={o.willingness.avg_self_turns} unit="条" testId="m-self-r" /></Card>
            <Card title="人均活跃天数" testId="m-days"><AvgView a={o.willingness.avg_active_days} unit="天" testId="m-days-r" /></Card>
            <Card title="规定任务完成人数" testId="m-task" hint={`累计提问满 ${o.task_question_count} 条的用户 ÷ 全部用户`}><RatioView r={o.willingness.task_done} testId="m-task-r" /></Card>
          </div>

          {o.by_source && (
            <>
              <h3 className="a-sec">个人规范库</h3>
              <div className="a-two" data-testid="by-source">
                <SourceBlock title="引用了个人库的回答" s={o.by_source.personal} testId="src-personal" note="本轮回答引用了用户上传的文件；问题解决率按会话计，会话中任一轮引用了个人库就计入这一栏" />
                <SourceBlock title="其余回答（官方库）" s={o.by_source.official} testId="src-official" note="没有引用个人库的回答与会话" />
              </div>
            </>
          )}

          {o.drawing && (
            <>
              <h3 className="a-sec">图纸自查（BETA）</h3>
              <div className="a-grid" data-testid="drawing-stats">
                <Card title="上传次数" testId="m-d-uploads"><b className="num">{o.drawing.uploads}</b></Card>
                <Card title="完成" testId="m-d-done" hint="含整图问题"><b className="num">{o.drawing.done}</b></Card>
                <Card title="整图问题" testId="m-d-whole" hint="格式不支持 / 导出不完整 / 读取不全"><b className="num">{o.drawing.whole_problems}</b></Card>
                <Card title="失败与超时" testId="m-d-failed"><b className="num">{o.drawing.failed}</b></Card>
                <Card title="平均耗时" testId="m-d-avg" hint="完成任务的平均处理耗时"><b className="num">{o.drawing.avg_seconds == null ? '—' : `${o.drawing.avg_seconds.toFixed(1)} 秒`}</b></Card>
                <Card title="图纸对话轮数" testId="m-d-chat" hint="不计入规范检索的提问数与各项比率"><b className="num">{o.drawing.chat_turns}</b></Card>
                <Card title="图纸对话 👍 / 👎" testId="m-d-fb"><span className="num"><b>{o.drawing.chat_up}</b> / <b>{o.drawing.chat_down}</b></span></Card>
                <Card title="图纸对话好评率" testId="m-d-good" hint="👍 ÷（👍 + 👎）"><RatioView r={o.drawing.chat_good_rate} testId="m-d-good-r" /></Card>
                {o.drawing.item_feedback && <Card title="逐条反馈：不认同" testId="m-d-disagree" hint="设计师认为系统误判的条数，单独统计，不并入规范检索的问题解决率"><b className="num">{o.drawing.item_feedback.disagree}</b></Card>}
                {o.drawing.item_feedback && <Card title="逐条反馈：已解决 / 未解决" testId="m-d-itemfb" hint="已解决含复查确认"><span className="num"><b>{o.drawing.item_feedback.resolved}</b> / <b>{o.drawing.item_feedback.unresolved}</b></span></Card>}
                {o.drawing.item_feedback && <Card title="已解决：手动 / 复查确认" testId="m-d-resolved-src" hint="设计师手动选“已解决”与改后复查自动确认分开计数（V0.5）"><span className="num"><b>{o.drawing.item_feedback.resolved_manual ?? o.drawing.item_feedback.resolved}</b> / <b>{o.drawing.item_feedback.resolved_by_recheck ?? 0}</b></span></Card>}
                {o.drawing.revisions != null && <Card title="复查上传 / 转为新检查" testId="m-d-revisions" hint="上传修改后的图纸次数；与上一版差异过大、按新上传计额度的次数（V0.5）"><span className="num"><b>{o.drawing.revisions}</b> / <b>{o.drawing.revise_converted ?? 0}</b></span></Card>}
              </div>
            </>
          )}

          <div className="a-two">
            <div>
              <h3 className="a-sec">档位分布</h3>
              <div className="bars" data-testid="modes">
                {MODES.map(m => (
                  <div className="bar-row" key={m} data-testid={`mode-${m}`}>
                    <span className="bar-label">{m} <span className="muted small">{MODE_LABEL[m]}</span></span>
                    <span className="bar-track"><span className="bar-fill" style={{ width: `${(100 * (o.modes[m] ?? 0)) / maxMode}%` }} /></span>
                    <b className="num bar-n">{o.modes[m] ?? 0}</b>
                  </div>
                ))}
              </div>
            </div>
            <div>
              <h3 className="a-sec">异常与耗时</h3>
              <div className="a-grid a-grid-3">
                <Card title="整轮超时失败" testId="m-timeout"><b className="num">{o.abnormal.timeout}</b></Card>
                <Card title="改用条文列表" testId="m-fallback" hint="fallback_from = regulation_qa"><b className="num">{o.abnormal.fallback}</b></Card>
                <Card title="调度降级轮数" testId="m-degraded" hint="degraded 非空"><b className="num">{o.abnormal.degraded}</b></Card>
              </div>
              <div className="a-grid a-grid-3" style={{ marginTop: 12 }}>
                <Card title="整轮 P50" testId="m-p50"><b className="num">{o.latency.p50 == null ? '—' : `${o.latency.p50.toFixed(1)} 秒`}</b></Card>
                <Card title="整轮 P90" testId="m-p90"><b className="num">{o.latency.p90 == null ? '—' : `${o.latency.p90.toFixed(1)} 秒`}</b></Card>
                <Card title="最大值" testId="m-max"><b className="num">{o.latency.max == null ? '—' : `${o.latency.max.toFixed(1)} 秒`}</b></Card>
              </div>
            </div>
          </div>

          <h3 className="a-sec">趋势（按天）</h3>
          <div className="a-two">
            <div><div className="small muted">提问数</div><LineChart testId="trend-turns" points={o.trend.map(t => ({ label: t.day, y: t.turns }))} /></div>
            <div><div className="small muted">好评率</div><LineChart testId="trend-good" format={v => `${Math.round(v * 100)}%`} points={o.trend.map(t => ({ label: t.day, y: t.good_rate.rate }))} /></div>
          </div>

          <h3 className="a-sec">按专业</h3>
          <table className="a-table" data-testid="by-major">
            <thead><tr><th>专业</th><th>用户数</th><th>提问数</th><th>好评率</th></tr></thead>
            <tbody>
              {o.by_major.length === 0 && <tr><td colSpan={4} className="muted">这个时间范围内没有提问</td></tr>}
              {o.by_major.map(m => (
                <tr key={m.major} data-testid="major-row">
                  <td>{m.major}</td><td className="num">{m.users}</td><td className="num">{m.turns}</td>
                  <td><RatioView r={m.good_rate} /></td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="small muted" style={{ marginTop: 8 }}>好评率 {pct(o.good_rate.rate)}；样本少于 20 时比例旁会标注"样本较少，仅供参考"。</div>
        </>
      )}
    </div>
  )
}
