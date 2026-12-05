// 我的规范库：列表与详情共用的小组件。状态文字、提示、错误一律取接口字段，这里只负责样式与排版。
import { ApiError } from '../../api'
import { pageLabel } from '../../format'
import type { LibClause, LibDoc, LibStatus } from '../../types'
import { Figures, Quote } from '../parts'

/** 错误 → 给用户看的提示：接口的 detail 直接显示；网络异常给统一提示 */
export function errText(e: unknown, fallback = '网络异常，没有成功，请重试。'): string {
  return e instanceof ApiError ? e.message : fallback
}

const STATUS_CLASS: Record<LibStatus, string> = {
  queued: 'tag-grey', processing: 'tag-grey', pending_confirm: 'tag-outline', ready: 'tag-ok', failed: 'tag-fail', in_official: 'tag-neutral',
}

export function StatusTag({ doc }: { doc: Pick<LibDoc, 'status' | 'status_label'> }) {
  return <span className={'tag ' + STATUS_CLASS[doc.status]} data-testid="lib-status" data-status={doc.status}>{doc.status_label}</span>
}

/** 处理进度：已处理页数 / 总页数 + 阶段文字（取自 stage） */
export function ProgressLine({ doc }: { doc: Pick<LibDoc, 'progress' | 'stage' | 'status'> }) {
  const { done, total, percent } = doc.progress ?? { done: 0, total: 0, percent: 0 }
  return (
    <div className="lib-progress" data-testid="lib-progress">
      <div className="lib-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <span style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />
      </div>
      <span className="small muted num" data-testid="lib-progress-text">
        {doc.stage && <span data-testid="lib-stage">{doc.stage}　</span>}{done} / {total} 页
      </span>
    </div>
  )
}

// 编号缺年份的判断移到 format.ts（纯函数，便于测试），这里转出保持原有引用不变
export { codeLacksYear } from '../../format'

/** 条文（预览与浏览共用）：章节标题只显示文字；条文显示编号、页码、原文与截图 */
export function ClauseItem({ c, hideFigures = false }: { c: LibClause; hideFigures?: boolean }) {
  const heading = c.type === '章节标题'
  const page = pageLabel(c.pages)
  if (heading) return <div className="lib-heading" data-testid="lib-clause" data-type={c.type}>{c.text}</div>
  return (
    <div className="lib-clause" data-testid="lib-clause" data-type={c.type} data-clause={c.clause_id ?? ''}>
      <div className="lib-clause-head small muted num">
        {c.clause_id ? `第 ${c.clause_id} 条` : c.type}{page && `　${page}`}{c.layout === '需结合原页' && <span className="tag tag-neutral" style={{ marginLeft: 8 }}>{c.layout}</span>}
      </div>
      <Quote text={c.text} />
      {!hideFigures && <Figures paths={c.figures} caption="原表截图" testId="lib-figures" />}
    </div>
  )
}

/** 删除前的二次确认：说明文字取接口 texts.delete_confirm（含历史回答的显示方式） */
export function DeleteConfirm({ text, busy, error, onCancel, onConfirm }: {
  text: string; busy: boolean; error: string; onCancel: () => void; onConfirm: () => void
}) {
  return (
    <div className="lib-delete" role="alertdialog" aria-label="删除确认" data-testid="lib-delete-confirm">
      <div style={{ lineHeight: 1.8 }} data-testid="lib-delete-text">{text}</div>
      {error && <div className="a-error" role="alert">{error}</div>}
      <div style={{ display: 'flex', gap: 8 }}>
        <button className="btn btn-secondary" disabled={busy} data-testid="lib-delete-cancel" onClick={onCancel}>取消</button>
        <button className="btn btn-primary" disabled={busy} data-testid="lib-delete-ok" onClick={onConfirm}>{busy ? '正在删除……' : '确认删除'}</button>
      </div>
    </div>
  )
}
