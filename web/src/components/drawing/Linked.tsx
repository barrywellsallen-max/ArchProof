// 图纸相关回答（answer_mode = DRAWING）：图纸助手（页内对话）里显示的回答块。
import type { ChatResult } from '../../types'

/** 版本显示：0 = 原始识别，其余按"第 n 次修正"（与结果页版本切换一致） */
export const versionLabel = (v: number) => (v > 0 ? `第 ${v} 次修正` : '原始识别')

/** answer 是后端排版好的文字，原样显示；另显示对应的版本和"确认"快捷按钮。
 *  hideOpen：在图纸助手里（结果就显示在左边）不需要"查看完整结果"之类的链接。 */
export function DrawingAnswer({ res, canConfirm, onConfirm, onOpen, hideOpen }: {
  res: ChatResult; canConfirm: boolean; onConfirm: () => void; onOpen: (taskId: string) => void; hideOpen?: boolean
}) {
  const d = res.drawing
  return (
    <div className="box drawing-answer" data-testid="drawing-answer" data-tool={d?.tool}>
      <div className="title-row">
        <span className="tag tag-outline">图纸核对</span>
        {d && <span className="tag tag-grey" data-testid="drawing-answer-version">{versionLabel(d.version)}</span>}
      </div>
      <div className="drawing-text" data-testid="drawing-text">{res.answer}</div>
      {d && (
        <div className="drawing-actions">
          {d.awaiting_confirmation && canConfirm && (
            <button className="btn btn-primary" data-testid="drawing-confirm" onClick={onConfirm}>确认</button>
          )}
          {!hideOpen && (d.tool === 'drawing_recheck' && !d.awaiting_confirmation ? (
            <button className="btn btn-secondary" data-testid="view-latest" onClick={() => onOpen(d.task_id)}>查看最新结果</button>
          ) : (
            <button className="btn btn-secondary" data-testid="view-drawing" onClick={() => onOpen(d.task_id)}>查看完整结果</button>
          ))}
        </div>
      )}
    </div>
  )
}
