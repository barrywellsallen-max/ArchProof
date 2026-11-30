import type { Me } from '../../../types'
import { fmtMDHM } from '../../../format'
import type { Thread } from './useComments'

/** 与图上图钉共用串顺序，不计 Agent 回答为用户回复。 */
export function CommentsTab({ threads, shared, me, hidden, onHidden, onPick, loading, error }: {
  threads: Thread[]; shared: boolean; me: Me; hidden: boolean; onHidden: (v: boolean) => void
  onPick: (t: Thread) => void; loading: boolean; error: string
}) {
  const author = (m: Thread['msgs'][number] | undefined) => shared && m?.role === 'user' ? m.author?.username || me.username || '你' : me.username || '你'
  const names = [...new Set(threads.flatMap(t => t.msgs.filter(m => m.role === 'user').map(author)))]
  return <div className="rs-comments" data-testid="comments-list">
    <div className="rs-comments-head"><span data-testid="comment-participants">参与评论：{names.join('、') || '暂无'}</span>
      <button type="button" className="btn btn-secondary btn-sm" data-testid="comments-visibility" aria-pressed={!hidden} onClick={() => onHidden(!hidden)}>{hidden ? '显示评论' : '隐藏评论'}</button></div>
    {loading ? <p role="status">正在读取评论……</p> : error ? <p role="alert">{error}</p> : !threads.length ? <p>还没有评论。选中下方工具栏的评论或画笔工具，在图上点一处写评论。</p> : threads.map((t, i) => {
      const users = t.msgs.filter(m => m.role === 'user')
      const first = users[0]
      const busy = t.msgs.some(m => m.role === 'pending')
      return <button type="button" className="rs-comment-row" data-testid="comment-row" key={t.key} onClick={() => onPick(t)}>
        <span className="cm-pin-mini">{i + 1}</span><span>{author(first)}</span>
        {first?.at && <time>{fmtMDHM(first.at)}</time>}
        <span className="rs-comment-text" title={first?.role === 'user' ? first.text : ''}>{first?.role === 'user' ? first.text : ''}</span>
        {users.length > 1 && <span>{users.length - 1} 条回复</span>}{busy && <span className="rs-comment-busy" aria-label="等待回复">●</span>}
      </button>
    })}
  </div>
}
