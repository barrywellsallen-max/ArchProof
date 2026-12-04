import type { ReactNode } from 'react'

function Svg({ size = 16, children, sw = 1.5 }: { size?: number; children: ReactNode; sw?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={sw}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{children}</svg>
  )
}

type P = { size?: number }
export const IconPlus = (p: P) => <Svg {...p}><path d="M5 12h14" /><path d="M12 5v14" /></Svg>
export const IconSend = (p: P) => <Svg {...p}><path d="m5 12 7-7 7 7" /><path d="M12 19V5" /></Svg>
export const IconFile = (p: P) => <Svg {...p}><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z" /><path d="M14 2v4a2 2 0 0 0 2 2h4" /></Svg>
export const IconUp = (p: P) => <Svg {...p}><path d="M7 10v12" /><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z" /></Svg>
export const IconDown = (p: P) => <Svg {...p}><path d="M17 14V2" /><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" /></Svg>
export const IconCopy = (p: P) => <Svg {...p}><rect width="14" height="14" x="8" y="8" rx="2" /><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" /></Svg>
export const IconCollapse = (p: P) => <Svg {...p}><rect width="18" height="18" x="3" y="3" rx="2" /><path d="M15 3v18" /><path d="m8 9 3 3-3 3" /></Svg>
export const IconExpand = (p: P) => <Svg {...p}><rect width="18" height="18" x="3" y="3" rx="2" /><path d="M15 3v18" /><path d="m10 15-3-3 3-3" /></Svg>
export const IconChevron = (p: P) => <Svg {...p}><path d="m6 9 6 6 6-6" /></Svg>
export const IconPencil = (p: P) => <Svg {...p} size={p.size ?? 13}><path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z" /></Svg>
export const IconX = (p: P) => <Svg {...p} size={p.size ?? 13}><path d="M18 6 6 18" /><path d="m6 6 12 12" /></Svg>
export const IconCheck = (p: P) => <Svg {...p} size={p.size ?? 14}><path d="M20 6 9 17l-5-5" /></Svg>
export const IconRefresh = (p: P) => <Svg {...p} size={p.size ?? 14}><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" /><path d="M3 3v5h5" /><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16" /><path d="M16 16h5v5" /></Svg>
export const IconWarn = (p: P) => <Svg {...p} size={p.size ?? 18}><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3" /><path d="M12 9v4" /><path d="M12 17h.01" /></Svg>
export const IconUpload = (p: P) => <Svg {...p} size={p.size ?? 36} sw={1.2}><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="m17 8-5-5-5 5" /><path d="M12 3v12" /></Svg>
export const IconLock = (p: P) => <Svg {...p}><rect width="18" height="11" x="3" y="11" rx="2" /><path d="M7 11V7a5 5 0 0 1 10 0v4" /></Svg>
export const IconBook = (p: P) => <Svg {...p}><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20" /></Svg>
export const IconRules = (p: P) => <Svg {...p} size={p.size ?? 18}><rect x="4" y="3" width="16" height="18" rx="2" /><path d="M8 8l1.5 1.5L12 7M8 14l1.5 1.5L12 13M14 8.5h3M14 14.5h3" /></Svg>
export const IconSearch = (p: P) => <Svg {...p}><circle cx="11" cy="11" r="7" /><path d="m21 21-4.3-4.3" /></Svg>
/* 阶段 2 左栏与对话框图标（线条取自画板 Sidebar.dc.html） */
export const IconPlusCircle = (p: P) => <Svg {...p} size={p.size ?? 18} sw={1.8}><circle cx="12" cy="12" r="9" /><path d="M12 8v8M8 12h8" /></Svg>
export const IconFolder = (p: P) => <Svg {...p}><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /></Svg>
export const IconFolderPlus = (p: P) => <Svg {...p} size={p.size ?? 18}><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /><path d="M12 11v5M9.5 13.5h5" /></Svg>
export const IconWinQa = (p: P) => <Svg {...p} size={p.size ?? 14} sw={1.6}><circle cx="11" cy="11" r="6" /><path d="M20 20l-4.5-4.5" /></Svg>
export const IconWinDrawing = (p: P) => <Svg {...p} size={p.size ?? 14} sw={1.6}><rect x="3" y="3" width="18" height="18" rx="1" /><path d="M3 10h8v11M11 10V3M15 14h6" /></Svg>
export const IconTrash = (p: P) => <Svg {...p} size={p.size ?? 14} sw={1.6}><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" /></Svg>
export const IconEdit = (p: P) => <Svg {...p} size={p.size ?? 14} sw={1.6}><path d="M4 20h4L19 9l-4-4L4 16z" /></Svg>
export const IconSidebar = (p: P) => <Svg {...p} size={p.size ?? 18}><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16" /></Svg>
export const IconBack = (p: P) => <Svg {...p} size={p.size ?? 14} sw={1.8}><path d="M15 6l-6 6 6 6" /></Svg>
export const IconMenu = (p: P) => <Svg {...p} size={p.size ?? 20}><path d="M4 7h16M4 12h16M4 17h16" /></Svg>
