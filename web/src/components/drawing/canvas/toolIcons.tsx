// 画布底部工具栏的图标（取自画板 Ⓑ S3Confirm，线条图标，随文字颜色）
import type { ReactNode } from 'react'

const S = { width: 20, height: 20, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.6, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const, 'aria-hidden': true }
const svg = (children: ReactNode) => <svg {...S}>{children}</svg>

export const ToolSelect = () => svg(<path d="M5 3l14 7.5-6.2 1.6L10 18.5z" />)
export const ToolPan = () => svg(<><path d="M8 13V5.5a1.5 1.5 0 0 1 3 0V12" /><path d="M11 11.5V4a1.5 1.5 0 0 1 3 0v7.5" /><path d="M14 11.5V5.5a1.5 1.5 0 0 1 3 0V13" /><path d="M17 9.5a1.5 1.5 0 0 1 3 0V15a6 6 0 0 1-6 6h-1.5a6 6 0 0 1-4.6-2.2L4.4 15.6a1.5 1.5 0 0 1 2.3-1.9L8 15.2" /></>)
export const ToolEdit = () => svg(<><path d="M5 5h10l4 6v8H5z" /><rect x="3.5" y="3.5" width="3" height="3" fill="currentColor" /><rect x="13.5" y="3.5" width="3" height="3" fill="currentColor" /><rect x="17.5" y="9.5" width="3" height="3" fill="currentColor" /><rect x="17.5" y="17.5" width="3" height="3" fill="currentColor" /><rect x="3.5" y="17.5" width="3" height="3" fill="currentColor" /></>)
export const ToolSplit = () => svg(<><rect x="3" y="5" width="18" height="14" rx="1" /><path d="M12 2.5v19" strokeDasharray="2.5 2" /></>)
export const ToolMerge = () => svg(<><rect x="3" y="6" width="8" height="12" rx="1" /><rect x="13" y="6" width="8" height="12" rx="1" /><path d="M8.5 12h7M13.5 10l2 2-2 2M10.5 10l-2 2 2 2" strokeWidth={1.3} /></>)
export const ToolAddRoom = () => svg(<path d="M4 4h10l6 6v10H4zM9 12h6m-3-3v6" />)
export const ToolDoor = () => svg(<><path d="M3 20h18" /><path d="M6 20V6" /><path d="M6 6a14 14 0 0 1 14 14" strokeDasharray="2.5 2" /><path d="M6 6l9.9 9.9" strokeWidth={2} /></>)
export const ToolComment = () => svg(<><path d="M4 5h16v11H10l-4 4v-4H4z" /><path d="M8 9.5h8M8 12.5h5" /></>)
export const ToolPen = () => svg(<><path d="M12 3l6 7-6 11-6-11z" /><circle cx="12" cy="12" r="1.6" /><path d="M12 3v7.4" /></>)
export const ToolZoomOut = () => svg(<><circle cx="10.5" cy="10.5" r="6.5" /><path d="M20 20l-4.8-4.8M7.5 10.5h6" /></>)
export const ToolZoomIn = () => svg(<><circle cx="10.5" cy="10.5" r="6.5" /><path d="M20 20l-4.8-4.8M10.5 7.5v6M7.5 10.5h6" /></>)
export const ToolFit = () => svg(<><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" /><rect x="8" y="8" width="8" height="8" rx="1" /></>)
export const ToolUndo = () => svg(<><path d="M9 14L4 9l5-5" /><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11" /></>)
export const ToolRedo = () => svg(<><path d="M15 14l5-5-5-5" /><path d="M20 9H9.5a5.5 5.5 0 0 0 0 11H13" /></>)
