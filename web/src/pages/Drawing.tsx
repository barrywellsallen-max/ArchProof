// 图纸自查的中间区域：#/drawing 是上传页，#/drawing/{task_id} 是某次检查的进度或结果。
// 外框（左栏）由 Workspace 提供，这里只负责中间区域的内容。
import { DrawingUpload } from '../components/drawing/Upload'
import { DrawingTaskView } from '../components/drawing/TaskView'
import type { DrawingFocusTarget, DrawingTask, Me, Quota } from '../types'

export function DrawingPane({ taskId, sessionId, windowName, me, mobile, back, shared, projectOwner, drawingProjectId, focusTarget, onClearFocus, initialFile, projectId, ensureSession, onStarted, onUnauthorized, onNewCheck, onSeen, onQuota, onSessionsChanged }: {
  taskId: string | null
  /** 已知的图纸窗口 session_id（切回时传给评论列表，省去重复请求 /api/drawing/window/{task_id}） */
  sessionId?: string | null
  /** 自定义窗口名称（已重命名时用于顶栏标题；未重命名时为 undefined） */
  windowName?: string
  me: Me
  mobile: boolean
  /** 阶段 3 确认页顶栏的返回（"‹ 返回项目" / "‹ 返回首页"） */
  back?: { label: string; onBack: () => void }
  /** 阶段 5：这份图纸的窗口在有其他成员的项目里 */
  shared?: boolean
  projectOwner?: boolean
  /** 阶段 7：图纸窗口所在项目 id（用于结果页比对项目勾选的我的规则是否变化） */
  drawingProjectId?: string | null
  /** 阶段 7：从"我的规则"试跑命中跳回图纸定位 */
  focusTarget?: DrawingFocusTarget | null
  onClearFocus?: () => void
  /** 新窗口里已选的图纸与项目（阶段 2）：上传页预填文件，上传时带 project_id */
  initialFile?: File | null
  projectId?: string | null
  ensureSession?: () => Promise<string | undefined>
  onStarted: (taskId: string, sessionId?: string) => void
  onUnauthorized: () => void
  onNewCheck: () => void
  onSeen: (task: DrawingTask) => void
  onQuota: (q: Quota) => void
  onSessionsChanged: () => void
}) {
  if (!taskId) return <DrawingUpload onStarted={onStarted} onUnauthorized={onUnauthorized} initialFile={initialFile} projectId={projectId} ensureSession={ensureSession} />
  return <DrawingTaskView key={taskId} taskId={taskId} sessionId={sessionId} windowName={windowName} me={me} mobile={mobile} back={back} shared={shared} projectOwner={projectOwner} drawingProjectId={drawingProjectId} focusTarget={focusTarget} onClearFocus={onClearFocus} onUnauthorized={onUnauthorized} onNewCheck={onNewCheck} onSeen={onSeen} onQuota={onQuota} onSessionsChanged={onSessionsChanged} />
}
