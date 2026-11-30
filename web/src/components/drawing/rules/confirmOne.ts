// 只确认这一处房间（结果页 Ⓔ 不勾选"记为核对口径"时）：走阶段 3 已有的确认路径——
// 读这份图纸当前的完整确认集合（与"回到功能格局修改"打开确认页时同一个 draftFromLayout），加上这一处，用 toBody 整套提交（覆盖语义，见接口说明 12.3）。
import { confirmDrawing, getDrawingLayout } from '../../../api'
import type { DrawingTask } from '../../../types'
import { draftFromLayout, setEntry, toBody } from '../confirm/draft'

/** baseVersion：阶段 5 冲突检查（页面上这份图纸的 latest_version）；不给时请求与原来逐字节相同 */
export async function confirmRoomOnly(taskId: string, objectId: string, category: string, baseVersion?: number): Promise<DrawingTask> {
  const layout = await getDrawingLayout(taskId)
  const draft = setEntry(draftFromLayout(layout), 'room', objectId, { category })
  return confirmDrawing(taskId, toBody(draft), baseVersion)
}
