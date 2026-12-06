// 左栏（阶段 2，画板 Sidebar.dc.html、方案第 7 节）：品牌 + 新建窗口 / 新建项目 / 我的规范库 + 项目分组（点 ▾/▸ 折叠，点标题文字进项目首页）+ 未放入项目 + 左下角账号。
// 右键：项目标题 → 项目编辑 / 删除项目…；未放入项目的窗口 → 移入项目 › / 删除窗口；项目里的窗口 → 删除窗口。
// 数据来自 GET /api/sidebar（由 Workspace 读取并在增删移动后刷新）；本组件只负责显示与菜单，所有动作交给外层。
import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../api'
import type { SidebarData, SidebarProject, SidebarWindow } from '../types'
import { IconBook, IconEdit, IconFolder, IconFolderPlus, IconPlusCircle, IconRefresh, IconRules, IconSidebar, IconTrash, IconWinDrawing, IconWinQa, IconX } from './Icons'

export type NavKey = 'new' | 'library' | 'rules' | 'account' | 'none'

export interface SidebarProps {
  data: SidebarData | null
  /** 当前打开的窗口（高亮）；不在左栏里的页面（我的规范库、新建窗口）时为 null */
  currentWin: string | null
  /** 当前打开的项目首页（高亮项目标题） */
  currentProject?: string | null
  active: NavKey
  username: string | null
  local: boolean
  libraryCount?: number | null
  /** 手机：左栏放在抽屉里，不显示收起按钮，改为关闭按钮 */
  drawer?: boolean
  onToggle: () => void
  onNewWindow: () => void
  onNewProject: () => void
  onLibrary: () => void
  onRules: () => void
  onAccount: () => void
  onSettings: () => void
  onOpenWindow: (w: SidebarWindow) => void
  onOpenProject: (p: SidebarProject) => void
  onEditProject: (p: SidebarProject) => void
  onResetDemo: (p: SidebarProject) => void
  onDeleteProject: (p: SidebarProject) => void
  onMove: (w: SidebarWindow, p: SidebarProject) => void
  onNewProjectAndMove: (w: SidebarWindow) => void
  onRenameWindow: (w: SidebarWindow, title: string) => Promise<void>
  onDeleteWindow: (w: SidebarWindow) => void
}

/** 共享项目的悬停提示：成员数与自己的身份（后端只在项目有其他成员时才带 shared / role / member_count） */
const sharedTip = (p: SidebarProject) => `共享项目 · ${p.member_count ?? ''} 位成员${p.role === 'member' ? '，你是成员' : '，你是所有者'}`

type Menu =
  | { kind: 'project'; id: string; x: number; y: number }
  | { kind: 'window'; id: string; x: number; y: number; sub: boolean }

/** 收起后的窄条：展开、新建窗口、我的规范库、我的规则、账号 */
export function SidebarRail({ active, username, local, onToggle, onNewWindow, onLibrary, onRules, onAccount, onSettings }: Pick<SidebarProps, 'active' | 'username' | 'local' | 'onToggle' | 'onNewWindow' | 'onLibrary' | 'onRules' | 'onAccount' | 'onSettings'>) {
  return (
    <aside className="sb-rail" data-testid="sidebar-rail">
      <button className="btn btn-secondary btn-icon btn-quiet" style={{ width: 32, height: 32 }} title="展开左栏" aria-label="展开左栏" data-testid="expand-sidebar" onClick={onToggle}><IconSidebar /></button>
      <button className="btn btn-secondary btn-icon btn-quiet" style={{ width: 32, height: 32 }} title="新建窗口" aria-label="新建窗口" data-testid="new-chat-rail" onClick={onNewWindow}><IconPlusCircle size={16} /></button>
      <button className={'btn btn-secondary btn-icon btn-quiet' + (active === 'library' ? ' btn-on' : '')} style={{ width: 32, height: 32 }} title="我的规范库" aria-label="我的规范库" data-testid="open-library-rail" onClick={onLibrary}><IconBook size={16} /></button>
      <button className={'btn btn-secondary btn-icon btn-quiet' + (active === 'rules' ? ' btn-on' : '')} style={{ width: 32, height: 32 }} title="我的规则" aria-label="我的规则" data-testid="open-rules-rail" onClick={onRules}><IconRules size={16} /></button>
      <span className="grow" />
      <button className="sb-avatar sb-avatar-btn" title={local ? '本地版 · 设置' : '个人中心'} aria-label={local ? '本地版 · 设置' : '个人中心'} data-testid="open-account-rail" onClick={local ? onSettings : onAccount}>
        {local ? '本' : (username || '?').slice(0, 1).toUpperCase()}
      </button>
    </aside>
  )
}

type Renaming = { id: string; original: string; draft: string; busy: boolean; error: string }

export function Sidebar(p: SidebarProps) {
  const [openMap, setOpenMap] = useState<Record<string, boolean>>({})
  const [menu, setMenu] = useState<Menu | null>(null)
  const [renaming, setRenaming] = useState<Renaming | null>(null)
  const renameInputRef = useRef<HTMLInputElement>(null)
  const renameLock = useRef(false)
  const renameCancelled = useRef(false)
  const projects = p.data?.projects ?? []
  const loose = p.data?.windows ?? []
  const allWindows = [...loose, ...projects.flatMap(pr => pr.windows)]

  // 当前窗口所在的项目自动展开
  useEffect(() => {
    if (!p.currentWin) return
    const owner = projects.find(pr => pr.windows.some(w => w.id === p.currentWin))
    if (owner) setOpenMap(m => (m[owner.id] === undefined ? { ...m, [owner.id]: true } : m))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [p.currentWin, p.data])

  useEffect(() => {
    if (!menu) return
    const close = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenu(null) }
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [menu])

  useEffect(() => {
    if (!renaming?.id) return
    const el = renameInputRef.current
    if (el) { el.focus(); el.select() }
  }, [renaming?.id])

  useEffect(() => {
    if (!renaming) return
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.isComposing) {
        e.preventDefault()
        renameCancelled.current = true
        setRenaming(null)
      }
    }
    window.addEventListener('keydown', onEsc)
    return () => window.removeEventListener('keydown', onEsc)
  }, [!!renaming])

  const isOpen = (pr: SidebarProject, i: number) => openMap[pr.id] ?? i === 0
  const toggle = (pr: SidebarProject, i: number) => setOpenMap(m => ({ ...m, [pr.id]: !isOpen(pr, i) }))
  const ctx = (e: React.MouseEvent, m: Menu | null) => { e.preventDefault(); e.stopPropagation(); setMenu(m) }
  const run = (f: () => void) => { setMenu(null); f() }

  const startRename = (w: SidebarWindow) => {
    renameCancelled.current = false
    renameLock.current = false
    setRenaming({ id: w.id, original: w.title || '', draft: w.title || '', busy: false, error: '' })
  }

  const commitRename = async () => {
    if (!renaming || renameCancelled.current || renameLock.current) return
    const trimmed = renaming.draft.trim()
    if (trimmed.length > 40) {
      setRenaming(r => (r ? { ...r, error: '窗口名称不能超过 40 个字' } : null))
      return
    }
    if (trimmed !== '' && trimmed === renaming.original) {
      setRenaming(null)
      return
    }
    const target = allWindows.find(w => w.id === renaming.id)
    if (!target) { setRenaming(null); return }
    renameLock.current = true
    setRenaming(r => (r ? { ...r, busy: true, error: '' } : null))
    try {
      await p.onRenameWindow(target, trimmed)
      setRenaming(null)
    } catch (e) {
      const msg = e instanceof ApiError && e.status === 403 && e.code === 'owner_only'
        ? '只有项目所有者或第 1 版上传人可以重命名这个图纸窗口'
        : e instanceof Error ? e.message : '重命名失败，请重试'
      setRenaming(r => (r ? { ...r, busy: false, error: msg } : null))
    } finally {
      renameLock.current = false
    }
  }

  const navCls = (k: NavKey) => 'sb-nav' + (p.active === k ? ' on' : '')
  const winRow = (w: SidebarWindow, inProject: boolean) => {
    const current = p.currentWin === w.id
    const drawing = w.kind === 'drawing'
    if (renaming?.id === w.id) {
      return (
        <li key={w.id} className={'sb-win is-renaming' + (current ? ' current' : '')}
          data-testid={drawing ? 'history-drawing' : 'history-item'} data-sid={w.id} data-kind={w.kind} aria-current={current ? 'true' : undefined}>
          <div className="sb-win-rename">
            <div className="sb-win-rename-row">
              <span className={'sb-win-ic ' + (drawing ? 'is-drawing' : 'is-qa')} role="img" aria-label={drawing ? '图纸自查窗口' : '规范检索窗口'} data-testid="win-kind">{drawing ? <IconWinDrawing /> : <IconWinQa />}</span>
              <input
                ref={renameInputRef}
                className={'input sb-win-rename-input' + (renaming.error ? ' err' : '')}
                value={renaming.draft}
                disabled={renaming.busy}
                aria-label="窗口名称"
                placeholder="留空恢复自动标题"
                data-testid="win-rename-input"
                onFocus={e => e.currentTarget.select()}
                onChange={e => {
                  const v = e.target.value
                  setRenaming(r => (r ? { ...r, draft: v, error: v.trim().length > 40 ? '窗口名称不能超过 40 个字' : '' } : null))
                }}
                onBlur={() => { if (!renaming.error) void commitRename() }}
                onKeyDown={e => {
                  if (e.nativeEvent.isComposing) return
                  if (e.key === 'Enter') { e.preventDefault(); void commitRename() }
                  else if (e.key === 'Escape') { e.preventDefault(); renameCancelled.current = true; setRenaming(null) }
                }}
              />
            </div>
            <div className="sb-win-rename-hint small muted" data-testid="win-rename-hint">留空恢复自动标题 · Enter 或失焦保存 · Esc 取消</div>
            {renaming.error && (
              <div className="sb-win-rename-err" role="alert" data-testid="win-rename-error">
                <span>{renaming.error}</span>
                <button type="button" className="btn btn-ghost small sb-win-rename-cancel" data-testid="win-rename-cancel"
                  onMouseDown={e => { e.preventDefault(); renameCancelled.current = true }}
                  onClick={() => { renameCancelled.current = true; setRenaming(null) }}>取消</button>
              </div>
            )}
          </div>
        </li>
      )
    }
    return (
      <li key={w.id} className={'sb-win' + (current ? ' current' : '') + (menu && menu.kind === 'window' && menu.id === w.id ? ' ringed' : '')}
        data-testid={drawing ? 'history-drawing' : 'history-item'} data-sid={w.id} data-kind={w.kind} aria-current={current ? 'true' : undefined}
        onContextMenu={e => ctx(e, { kind: 'window', id: w.id, x: e.clientX, y: e.clientY, sub: false })}>
        <button className="sb-win-main" title={inProject ? `${w.title}（右键：重命名 / 删除窗口）` : `${w.title}（右键：移入项目 / 重命名 / 删除窗口）`} onClick={() => p.onOpenWindow(w)}>
          <span className={'sb-win-ic ' + (drawing ? 'is-drawing' : 'is-qa')} role="img" aria-label={drawing ? '图纸自查窗口' : '规范检索窗口'} data-testid="win-kind">{drawing ? <IconWinDrawing /> : <IconWinQa />}</span>
          <span className="sb-win-title" data-testid="win-title">{w.title || '（空）'}</span>
          {w.pending_confirm && <span className="sb-mismatch" data-testid="pending-confirm-tag" title="图纸已识别完成，等你确认功能格局">待确认功能格局</span>}
          {w.info_mismatch && <span className="sb-mismatch" data-testid="info-mismatch-tag" title="这个窗口的项目信息与项目里的不一致">项目信息不一致</span>}
        </button>
      </li>
    )
  }

  const menuWin = menu?.kind === 'window'
    ? allWindows.find(w => w.id === menu.id) ?? null
    : null
  const menuInProject = menu?.kind === 'window' && projects.some(pr => pr.windows.some(w => w.id === menu.id))
  const menuProject = menu?.kind === 'project' ? projects.find(pr => pr.id === menu.id) ?? null : null
  const menuProjectDemo = !p.local && !!menuProject?.demo
  const menuProjectHeight = menuProject ? (1 + (menuProjectDemo ? 1 : 0) + (menuProject.role !== 'member' ? 1 : 0)) * 38 + 8 : 80
  // 菜单贴着鼠标，靠近窗口右 / 下边缘时往回收
  const pos = (m: Menu, w: number, h: number) => ({ left: Math.max(4, Math.min(m.x, window.innerWidth - w - 8)), top: Math.max(4, Math.min(m.y, window.innerHeight - h - 8)) })

  return (
    <nav className={'sb' + (p.drawer ? ' sb-in-drawer' : '')} aria-label="主导航" data-testid="sidebar">
      <div className="sb-head">
        <span className="sb-brand">筑查 <span className="brand-en">ArchProof</span></span>
        <button className="btn btn-quiet sb-collapse" aria-label={p.drawer ? '关闭' : '收起左栏'} title={p.drawer ? '关闭' : '收起左栏'} data-testid={p.drawer ? 'drawer-close' : 'collapse-sidebar'} onClick={p.onToggle}>
          {p.drawer ? <IconX size={16} /> : <IconSidebar />}
        </button>
      </div>

      <button className={navCls('new')} data-testid="new-chat" aria-current={p.active === 'new' ? 'page' : undefined} onClick={p.onNewWindow}><IconPlusCircle /><span>新建窗口</span></button>
      <button className="sb-nav" data-testid="sb-new-project" onClick={p.onNewProject}><IconFolderPlus /><span>新建项目</span></button>
      <button className={navCls('library')} data-testid="open-library" aria-current={p.active === 'library' ? 'page' : undefined} onClick={p.onLibrary}>
        <IconBook size={18} /><span>我的规范库</span>{p.libraryCount ? <span className="lib-entry-n num" data-testid="library-count">{p.libraryCount}</span> : null}
      </button>
      <button className={navCls('rules')} data-testid="open-rules" aria-current={p.active === 'rules' ? 'page' : undefined} onClick={p.onRules}>
        <IconRules size={18} /><span>我的规则</span>
      </button>

      {menu && <div className="sb-menu-cover" data-testid="menu-cover" onClick={() => setMenu(null)} onContextMenu={e => ctx(e, null)} />}

      <div className="sb-group" data-testid="sb-projects-label">项目</div>
      {projects.length === 0 && <div className="sb-empty small muted" data-testid="sb-projects-empty">还没有项目。新建项目后，相关窗口可以放在一起。</div>}
      {projects.map((pr, i) => {
        const open = isOpen(pr, i)
        return (
          <div className="sb-proj" key={pr.id} data-testid="sb-project" data-pid={pr.id}>
            <div className={'sb-proj-row' + (p.currentProject === pr.id ? ' current' : '') + (menu && menu.kind === 'project' && menu.id === pr.id ? ' ringed' : '')}>
              <button className="sb-chev" aria-label={open ? '收起项目' : '展开项目'} aria-expanded={open} data-testid="sb-project-toggle" onClick={() => toggle(pr, i)}>{open ? '▾' : '▸'}</button>
              <button className="sb-proj-main" title={!p.local && pr.demo ? '打开项目首页（右键：项目编辑 / 重置示例 / 删除项目）' : '打开项目首页（右键：项目编辑 / 删除项目）'} data-testid="sb-project-title" aria-current={p.currentProject === pr.id ? 'page' : undefined} onClick={() => p.onOpenProject(pr)}
                onContextMenu={e => ctx(e, { kind: 'project', id: pr.id, x: e.clientX, y: e.clientY })}>
                <IconFolder />
                <span className="sb-proj-name">{pr.name}</span>
                {!p.local && pr.demo && <span className="sb-demo" data-testid="sb-demo">示例</span>}
                {pr.shared && <span className="sb-shared" data-testid="sb-shared" title={sharedTip(pr)}>共享</span>}
                {!open && <span className="sb-proj-count num" data-testid="sb-project-count">{pr.windows.length}</span>}
              </button>
            </div>
            {open && <ul className="sb-wins sb-wins-in" data-testid="sb-project-windows">{pr.windows.map(w => winRow(w, true))}</ul>}
          </div>
        )
      })}

      <div className="sb-group" data-testid="sb-loose-label">未放入项目</div>
      {loose.length === 0 && <div className="sb-empty small muted" data-testid="history-empty">{projects.some(pr => pr.windows.length > 0) ? '没有未放入项目的窗口。' : '还没有窗口。提问或上传图纸后，窗口会出现在这里。'}</div>}
      <ul className="sb-wins" data-testid="history-list">{loose.map(w => winRow(w, false))}</ul>

      {p.local ? (
        <button className={'sb-account' + (p.active === 'account' ? ' on' : '')} data-testid="open-settings" title="本地版设置" onClick={p.onSettings}>
          <span className="sb-avatar" aria-hidden="true">本</span>
          <span className="sb-account-t"><span>本地版 · 设置</span><span className="small muted">API Key 与项目管理</span></span>
          <span className="muted" aria-hidden="true">›</span>
        </button>
      ) : (
        <button className={'sb-account' + (p.active === 'account' ? ' on' : '')} data-testid="open-account" title="个人中心" onClick={p.onAccount}>
          <span className="sb-avatar" aria-hidden="true">{(p.username || '?').slice(0, 1).toUpperCase()}</span>
          <span className="sb-account-t"><span data-testid="account-name">{p.username}</span><span className="small muted">个人中心</span></span>
          <span className="muted" aria-hidden="true">›</span>
        </button>
      )}

      {menu?.kind === 'project' && menuProject && (
        <div className="sb-menu" role="menu" aria-label="项目菜单" data-testid="ctx-menu" style={pos(menu, 168, menuProjectHeight)}>
          <button role="menuitem" data-testid="ctx-project-edit" onClick={() => run(() => p.onEditProject(menuProject))}><IconEdit />项目编辑</button>
          {menuProjectDemo && <button role="menuitem" data-testid="ctx-project-reset" onClick={() => run(() => p.onResetDemo(menuProject))}><IconRefresh />重置示例</button>}
          {menuProject.role !== 'member' && <button role="menuitem" className="danger" data-testid="ctx-project-delete" onClick={() => run(() => p.onDeleteProject(menuProject))}><IconTrash />删除项目…</button>}
        </div>
      )}
      {menu?.kind === 'window' && menuWin && (
        <>
          <div className="sb-menu" role="menu" aria-label="窗口菜单" data-testid="ctx-menu" style={pos(menu, 168, menuInProject ? 80 : 116)}>
            {!menuInProject && (
              <button role="menuitem" aria-haspopup="menu" aria-expanded={menu.sub} className={menu.sub ? 'on' : ''} data-testid="ctx-move"
                onClick={() => setMenu({ ...menu, sub: true })}><IconFolder /><span className="grow">移入项目</span><span aria-hidden="true">›</span></button>
            )}
            <button role="menuitem" data-testid="ctx-rename-window" onClick={() => run(() => startRename(menuWin))}><IconEdit />重命名</button>
            <button role="menuitem" className="danger" data-testid="ctx-delete-window" onClick={() => run(() => p.onDeleteWindow(menuWin))}><IconTrash />删除窗口</button>
          </div>
          {menu.sub && !menuInProject && (
            <div className="sb-menu sb-submenu" role="menu" aria-label="选择项目" data-testid="ctx-submenu"
              style={{ ...pos(menu, 168, 80), left: Math.min(pos(menu, 168, 80).left + 172, window.innerWidth - 244), width: 236 }}>
              {projects.map(pr => (
                <button key={pr.id} role="menuitem" data-testid="ctx-target" data-pid={pr.id} onClick={() => run(() => p.onMove(menuWin, pr))}>{pr.name}</button>
              ))}
              <button role="menuitem" className="accent" data-testid="ctx-new-project-move" onClick={() => run(() => p.onNewProjectAndMove(menuWin))}>＋ 新建项目并移入</button>
            </div>
          )}
        </>
      )}
    </nav>
  )
}
