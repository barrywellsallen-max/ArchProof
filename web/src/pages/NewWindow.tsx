// 新窗口（画板 Main.dc.html）：今天查规范，还是自查图纸？——直接输入文字 = 规范检索；点"上传图纸"选 DWG 再回车 = 图纸自查。
// 输入框里的文字发送由外层（Workspace.send）处理，第一条消息带 project_id；图纸只把已选文件与项目交给外层，进入现有的图纸上传页。
// 阶段 2 任务 ⑤：输入组件 NwBox 拆出来，项目首页（画板 Project.dc.html）"在本项目中新开窗口"复用它（项目固定为本项目）。
import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { SidebarProject } from '../types'
import { IconFolder, IconSend, IconUpload } from '../components/Icons'

const EXAMPLES = ['住宅公共楼梯梯段净宽最小是多少', '建筑防火有哪些要求', '查一下 GB 50096 第 6.3.2 条']
const NO_PROJECT = '不放入项目'

/** 输入框 + 上传图纸 + 放入项目 + 发送。fixedProject：项目固定（项目首页），不显示"放入项目"下拉，右侧写说明 */
export function NwBox({ projects, projectId, fixedProject, rows = 3, placeholder, sideNote, loading, inputLocked, disabledText, disabledReason, busy, onProject, onSend, onStartDrawing }: {
  projects: SidebarProject[]
  projectId: string | null
  fixedProject?: boolean
  rows?: number
  /** 没有选图纸时输入框的占位文字（默认：直接输入规范问题……） */
  placeholder?: string
  sideNote?: ReactNode
  loading: boolean
  /** 今日提问次数用完：输入框锁定 */
  inputLocked: boolean
  /** 文字提问不可发送（次数用完、本地版缺 Key）；图纸上传仍可进入上传页（那里自己判断额度与 Key） */
  disabledText: boolean
  disabledReason?: string
  busy: boolean
  onProject?: (id: string | null) => void
  onSend: (text: string) => void
  onStartDrawing: (file: File, projectId: string | null) => void
}) {
  const [text, setText] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [fileErr, setFileErr] = useState('')
  const [dropOpen, setDropOpen] = useState(false)
  const pick = useRef<HTMLInputElement>(null)
  const area = useRef<HTMLTextAreaElement>(null)
  const current = projects.find(p => p.id === projectId) ?? null
  const label = current ? current.name : NO_PROJECT

  useEffect(() => { area.current?.focus() }, [])
  useEffect(() => {
    if (!dropOpen) return
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') setDropOpen(false) }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [dropOpen])

  const choose = (f: File | null | undefined) => {
    if (!f) return
    if (!/\.dwg$/i.test(f.name)) { setFileErr('仅接受 .dwg 文件（天正 T3 导出的 DWG）'); return }
    setFileErr(''); setFile(f)
  }
  const canText = !!text.trim() && !busy && !loading && !disabledText
  const canSend = file ? !busy && !loading : canText
  const submit = () => {
    if (file) { onStartDrawing(file, projectId); return }
    if (canText) onSend(text)
  }
  const onKey = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit() }
  }

  return (
    <>
      <div className="nw-box" data-testid="nw-box">
        {file && (
          <span className="nw-chip" data-testid="nw-file">
            <IconUpload size={14} />
            <span className="nw-chip-name" data-testid="nw-file-name">{file.name}</span>
            <button type="button" aria-label="移除图纸" data-testid="nw-file-remove" onClick={() => setFile(null)}>×</button>
          </span>
        )}
        <label className="nw-ta">
          <span className="sr-only">提问</span>
          <textarea ref={area} rows={rows} maxLength={500} value={text} data-testid="input" aria-label="输入问题"
            disabled={!file && inputLocked}
            placeholder={file ? '按回车开始图纸自查' : disabledText ? (disabledReason || '暂时不能提问') : (placeholder ?? '直接输入规范问题，如：27 层住宅需要几部消防电梯？')}
            onChange={e => setText(e.target.value)} onKeyDown={onKey} />
        </label>
        <div className="nw-bar">
          <button type="button" className="btn btn-secondary nw-btn" data-testid="nw-attach" title="上传天正 T3 格式 DWG，进入图纸自查" onClick={() => pick.current?.click()}>
            <IconUpload size={15} />上传图纸
          </button>
          <input ref={pick} type="file" accept=".dwg" hidden data-testid="nw-file-input" onChange={e => { choose(e.target.files?.[0]); e.target.value = '' }} />
          <span className="grow" />
          {fixedProject ? (
            sideNote && <span className="small muted nw-side-note" data-testid="nw-side-note">{sideNote}</span>
          ) : (
            <div className="nw-proj-wrap">
              <button type="button" className="btn btn-secondary nw-btn nw-proj" aria-expanded={dropOpen} aria-haspopup="listbox" title="选择项目" data-testid="nw-project"
                onClick={() => setDropOpen(o => !o)}><IconFolder size={15} /><span className="nw-proj-name">{label}</span> ▾</button>
              {dropOpen && (
                <>
                  <div className="nw-cover" onClick={() => setDropOpen(false)} />
                  <div className="nw-drop" role="listbox" aria-label="放入项目" data-testid="nw-project-list">
                    {[{ id: null as string | null, name: NO_PROJECT }, ...projects.map(p => ({ id: p.id as string | null, name: p.name }))].map(o => (
                      <button key={o.id ?? 'none'} type="button" role="option" aria-selected={o.id === projectId} className={o.id === projectId ? 'on' : ''}
                        data-testid="nw-project-option" data-pid={o.id ?? ''} onClick={() => { onProject?.(o.id); setDropOpen(false) }}>{o.name}</button>
                    ))}
                  </div>
                </>
              )}
            </div>
          )}
          <button type="button" className="btn btn-primary btn-icon nw-send" aria-label="发送" data-testid="send" disabled={!canSend} onClick={submit}><IconSend size={16} /></button>
        </div>
      </div>
      {fileErr && <div className="a-error" role="alert" data-testid="nw-file-error">{fileErr}</div>}
    </>
  )
}

export function NewWindow({ projects, projectId, standardsCount, quotaText, loading, inputLocked, disabledText, disabledReason, busy, extras, onProject, onSend, onStartDrawing, onStandards }: {
  projects: SidebarProject[]
  projectId: string | null
  standardsCount: number
  /** 提问额度说明（今日还可提问 N 条 / 问答不限次数） */
  quotaText: string
  loading: boolean
  inputLocked: boolean
  disabledText: boolean
  disabledReason?: string
  busy: boolean
  /** 输入框上方的补充内容：额度提示、检索范围开关、本地版 Key 提示 */
  extras?: ReactNode
  onProject: (id: string | null) => void
  onSend: (text: string) => void
  onStartDrawing: (file: File, projectId: string | null) => void
  onStandards: () => void
}) {
  const current = projects.find(p => p.id === projectId) ?? null
  const hint = current
    ? `这个窗口会放入「${current.name}」，与项目里的其他窗口共用项目记忆与项目信息。`
    : '不放入项目时，记忆只在这个窗口内有效；放入项目后，项目里的各个窗口共用同一份项目记忆与项目信息。'

  return (
    <main className="nw" data-testid="new-window">
      <div className="nw-center" data-testid="empty-hello">
        <h1 className="nw-title">今天查规范，还是自查图纸？</h1>
        {extras}
        <NwBox projects={projects} projectId={projectId} loading={loading} inputLocked={inputLocked} disabledText={disabledText} disabledReason={disabledReason}
          busy={busy} onProject={onProject} onSend={onSend} onStartDrawing={onStartDrawing} />
        <p className="small muted nw-hint" data-testid="nw-hint">{hint}</p>
        <div className="nw-examples" data-testid="nw-examples">
          {EXAMPLES.map(x => <button key={x} type="button" className="nw-example" disabled={disabledText || busy} onClick={() => onSend(x)}>{x}</button>)}
        </div>
      </div>
      <p className="small muted nw-foot" data-testid="quota-left">{quotaText}</p>
      <p className="small muted nw-foot">已收录规范{standardsCount ? ` ${standardsCount} 本` : ''} · <button type="button" className="nw-link" data-testid="open-standards" onClick={onStandards}>查看清单</button> · AI 可能会犯错，结果仅供参考。</p>
    </main>
  )
}
