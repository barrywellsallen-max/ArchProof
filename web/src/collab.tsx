// 阶段 5 多人协作的共用小件（画板 S5Members / S5Drawing / S5Log）：头像缩写、当前登录人、冲突对话框。
// 只在后端返回了协作字段（shared / author / confirmed_by / given_by 等）时才用到；单成员项目与不在项目里的窗口不会出现这些字段，界面与阶段 5 之前相同。
import { createContext, useContext, type ReactNode } from 'react'
import { Dlg } from './components/ProjectDialogs'

/** 当前登录的人（Workspace 提供）：用来把"自己"显示成"你"、判断"是不是我" */
export const ViewerContext = createContext<{ uid: string; username: string | null } | null>(null)
export const useViewer = () => useContext(ViewerContext)

/** 用户名 → 头像配色：按本次打开页面后第一次见到的先后依次取色（同一用户名在页面里始终同一种颜色，前几位成员互不相同）；颜色令牌在 styles.css 的 --av-c* */
const AV_COLORS = 6
const seenNames = new Map<string, number>()
export function avatarIndex(name: string): number {
  let i = seenNames.get(name)
  if (i === undefined) { i = seenNames.size % AV_COLORS; seenNames.set(name, i) }
  return i
}
export const initialOf = (name: string) => (name || '?').slice(0, 1).toUpperCase()

export function Avatar({ name, size = 'md', agent = false }: { name: string; size?: 'sm' | 'md' | 'lg'; agent?: boolean }) {
  return (
    <span className={`av av-${size} ` + (agent ? 'av-agent' : `av-c${avatarIndex(name)}`)} data-testid="avatar" title={name} aria-hidden="true">
      {agent ? 'A' : initialOf(name)}
    </span>
  )
}

/** "A、B"（后端 confirmed_by 的写法）里自己的用户名换成"你"，与后端"看的人自己写作你"一致 */
export function whoText(names: string | undefined | null, me: string | null | undefined): string {
  if (!names) return ''
  return names.split('、').map(n => (me && n === me ? '你' : n)).join('、')
}

/** 冲突对话框（画板 S5Drawing Ⓒ）：别人已经改过，刷新看对方的修改后再决定要不要重新提交；正文用后端 detail */
export function StaleDialog({ kind, by, message, busy, onCancel, onRefresh }: {
  kind: 'drawing' | 'project'; by: string; message: string; busy?: boolean; onCancel: () => void; onRefresh: () => void
}): ReactNode {
  const title = kind === 'drawing' ? `这份图纸已被 ${by} 修改` : `项目信息已被 ${by} 修改`
  return (
    <Dlg label={kind === 'drawing' ? '图纸已被修改' : '项目信息已被修改'} testId="stale-dialog" role="alertdialog" onEsc={onCancel} width={460}>
      <h2 style={{ fontSize: 18 }} data-testid="stale-title">{title}</h2>
      <p style={{ fontSize: 14, lineHeight: 1.7 }} data-testid="stale-text">{message}</p>
      <p className="small muted">刷新后先看对方改了什么，再决定要不要重新提交你的修改。</p>
      <div className="pd-actions">
        <button type="button" className="btn btn-secondary pd-btn" data-testid="stale-cancel" disabled={busy} onClick={onCancel}>取消</button>
        <button type="button" className="btn btn-primary pd-btn" data-testid="stale-refresh" disabled={busy} onClick={onRefresh}>{busy ? '正在刷新……' : '刷新查看对方的修改'}</button>
      </div>
    </Dlg>
  )
}
