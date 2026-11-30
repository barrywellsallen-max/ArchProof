// 来源层级标记（个人规范库）：个人库内容显示接口给出的标签文字，样式与官方库明显不同；文字一律取接口字段，不自己拼写。
import { createContext, useContext } from 'react'
import { useLibTexts } from '../library/context'
import type { Citation, TierInfo } from '../types'

/** 管理后台的详情页：个人库要点的提示改为第三人称（后台看到的是用户的回答，"你"指的是用户）。只改后台显示，接口返回与用户端不变。 */
export const AdminViewContext = createContext(false)
export const useAdminView = () => useContext(AdminViewContext)
export const personalNoteText = (note: string, admin: boolean) => (admin ? note.replace('依据为你上传的文件', '依据为用户上传的文件') : note)

export const isPersonal = (x: TierInfo | null | undefined) => x?.tier === 'personal'

/** 个人库条目的标签：tier_labels 逐条显示（第一条是主标签，其余是“非官方收录版本”“该规范已整本废止”等提醒）。 */
export function TierTags({ x, testId = 'tier-tags' }: { x: TierInfo; testId?: string }) {
  const texts = useLibTexts()
  if (!isPersonal(x)) return null
  const labels = x.tier_labels?.length ? x.tier_labels : texts ? [texts.tier_labels.personal] : []
  if (!labels.length) return null
  return (
    <span className="tier-tags" data-testid={testId}>
      {labels.map((l, i) => <span key={i} className={'tier-tag ' + (i === 0 ? 'main' : 'warn')} data-testid="tier-tag">{l}</span>)}
    </span>
  )
}

/** 官方与个人库内容同时出现时，官方条目标上“官方规范库”，两边一眼分得清；只有官方时不显示（界面与原来一致）。 */
export function OfficialTag() {
  const texts = useLibTexts()
  if (!texts) return null
  return <span className="tier-tag official" data-testid="tier-official">{texts.tier_labels.official}</span>
}

export const isMixed = (cites: Citation[]) => cites.some(c => isPersonal(c)) && cites.some(c => !isPersonal(c))

/** 管理后台：个人库部分后端已遮住，这里只显示后端给的那句提示（“来自用户上传文件，后台不显示”）。 */
export function HiddenNote({ x }: { x: TierInfo & { text?: string } }) {
  return <div className="source-deleted hidden-note" data-testid="hidden-note">{x.note || x.text || ''}</div>
}

/** 来源文件已删除：显示接口给的提示，不再提供原文与截图。 */
export function SourceDeleted({ x }: { x: TierInfo }) {
  const texts = useLibTexts()
  return <div className="source-deleted" data-testid="source-deleted">{x.source_note || texts?.source_deleted || ''}</div>
}
