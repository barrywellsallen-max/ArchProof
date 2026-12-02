import { useEffect, useState } from 'react'
import { getLocalSettings, getRegBuildStatus, saveLocalSettings, testLocalSettings } from '../api'
import { RegBuildPanel } from '../components/RegBuildPanel'
import { UpdatePanel } from '../components/UpdatePanel'
import { useLocalMode } from '../localMode'
import type { LocalSettings, Provider, ConnectionResult } from '../types'

const providers: { id: Provider; prefix: string; title: string; purpose: string }[] = [
  { id: 'qwen', prefix: 'QWEN', title: '百炼', purpose: '改回百炼时需要' },
  { id: 'deepseek', prefix: 'DEEPSEEK', title: 'DeepSeek', purpose: '对话调度、检索判断与通俗说明' },
  { id: 'glm', prefix: 'GLM', title: '智谱', purpose: '规范检索、扫描件识别与图纸 AI 辅助识别' },
]
const errors = { auth: '认证失败，请检查 Key', network: '网络连接失败', timeout: '连接超时', other: '连接失败，请检查配置', '': '' }

export function Settings() {
  const { health, refresh } = useLocalMode()
  const [data, setData] = useState<LocalSettings | null>(null)
  const [dirty, setDirty] = useState<Record<string, string>>({})
  const [editing, setEditing] = useState<Record<string, boolean>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [results, setResults] = useState<ConnectionResult | null>(null)
  const [showRegBuild, setShowRegBuild] = useState(false)
  const load = () => getLocalSettings().then(setData).catch(() => setError('无法读取设置，请重试'))
  useEffect(() => {
    void load()
    getRegBuildStatus().then(s => { if (s.status !== 'idle') setShowRegBuild(true) }).catch(() => {})
  }, [])

  const save = async () => {
    setBusy(true); setError(''); setMessage(''); setResults(null)
    try {
      setData(await saveLocalSettings(dirty)); setDirty({}); setEditing({})
      await refresh(); setMessage('已保存，无需重启')
    } catch (e) { setError(e instanceof Error ? e.message : '保存失败，请重试') }
    finally { setBusy(false) }
  }
  const test = async () => {
    setBusy(true); setError(''); setMessage(''); setResults(null)
    try { setResults(await testLocalSettings()) }
    catch { setError('测试连接失败，请重试') }
    finally { setBusy(false) }
  }

  return <section className="acc-sec local-settings" data-testid="settings-page">
    <div className="settings-body">
      <h2>API Key</h2>
      <p className="settings-lead">填写自己的 API Key，模型费用由对应服务商收取。</p>
      {health?.regulations && (
        <div className="settings-reg-row">
          <p className="small muted" data-testid="regulations-status">
            当前规范库：{health.regulations.source}，{health.regulations.books_total} 本中已有 {health.regulations.books_ready} 本
            {health.regulations.missing.length > 0 && `；缺少：${health.regulations.missing_names.join('、')}`}
          </p>
          <button
            type="button"
            className="btn btn-secondary"
            data-testid="settings-regbuild-toggle"
            onClick={() => setShowRegBuild(v => !v)}
          >
            {showRegBuild ? '收起' : health.regulations.source === '未生成' ? '选择规范 PDF 文件夹' : '补充或更新规范'}
          </button>
        </div>
      )}
      {health?.regulations && showRegBuild && (
        <div className="settings-reg-panel" data-testid="settings-regbuild-panel">
          <RegBuildPanel
            mode={health.regulations.source === '未生成' ? 'missing' : 'supplement'}
            onActiveChange={active => { if (active) setShowRegBuild(true) }}
          />
        </div>
      )}
      {error && <div role="alert">{error}</div>}
      {!data ? <button className="btn btn-secondary" onClick={load}>重新读取设置</button> : <>
        <div className="settings-grid">
          {providers.map(provider => {
            const name = provider.prefix + '_API_KEY', item = data.items[name]
            const required = health?.keys_required.includes(provider.id)
            const clearing = dirty[name] === ''
            return <section className="settings-card" key={name} data-testid="settings-provider">
              <div className="settings-card-head"><h3>{provider.title} API Key</h3>{required && <span className="tag tag-req">必填</span>}</div>
              <p className="small muted">{provider.purpose}{!required && ' · 当前配置不需要'}</p>
              {item.set && !editing[name] ? <div className="settings-key-state">
                <span>{clearing ? '待清除（保存后生效）' : `已保存（${item.hint}）`}</span>
                {item.editable && <div className="actions">
                  <button className="btn btn-secondary" disabled={busy} onClick={() => setEditing({ ...editing, [name]: true })}>更换</button>
                  <button className="btn btn-secondary" disabled={busy || clearing} onClick={() => setDirty({ ...dirty, [name]: '' })}>清除</button>
                </div>}
              </div> : <label className="settings-field">
                <span>{provider.title} API Key</span>
                <input type="password" autoComplete="new-password" value={dirty[name] ?? ''} disabled={!item.editable || busy}
                  maxLength={200} onChange={e => setDirty({ ...dirty, [name]: e.target.value })} />
              </label>}
              {!item.editable && <p className="small muted">在 .env / 环境变量中修改</p>}
              {results && <p role="status">{results[provider.id].skipped ? '未填写，已跳过' : results[provider.id].ok ? '连接成功' : errors[results[provider.id].error]}</p>}
            </section>
          })}
        </div>
        <details className="settings-advanced"><summary>高级</summary>
          {providers.map(provider => {
            const name = provider.prefix + '_BASE_URL', item = data.items[name]
            return <label className="settings-field" key={name}>
              <span>{provider.title} API 地址</span>
              <input type="url" value={dirty[name] ?? item.value ?? ''} disabled={!item.editable || busy}
                onChange={e => setDirty({ ...dirty, [name]: e.target.value })} />
              <small className="muted">{item.editable ? `来源：${item.source === 'settings' ? '本机设置' : '内置默认'}；留空恢复默认地址` : '在 .env / 环境变量中修改'}</small>
            </label>
          })}
        </details>
        <p className="small muted settings-privacy">Key 只保存在本机 <code>{data.file}</code>，调用时直接发送给百炼 / DeepSeek / 智谱，不经过本项目的任何服务器。</p>
        <div className="actions">
          <button className="btn btn-primary" disabled={busy} onClick={save}>保存</button>
          <button className="btn btn-secondary" disabled={busy || Object.keys(dirty).length > 0} onClick={test}>测试连接</button>
          {busy && <span role="status">处理中…</span>}
        </div>
        {Object.keys(dirty).length > 0 && <p className="small muted">请先保存，再测试当前配置。</p>}
        {message && <p role="status">{message}</p>}
      </>}
      <UpdatePanel variant="local" />
    </div>
  </section>
}
