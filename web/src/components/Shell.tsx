// 工作区外框（阶段 2）：没有表头与模块切换，页面 = 左栏 + 中间区域（+ 现有页面自带的右侧面板）。
// 问答、图纸自查、我的规范库、新窗口共用这个外框，只切换中间区域与右侧面板；个人中心与本地版设置不带左栏。
// 手机（只保证可用，不做新设计）：左栏收进抽屉，页面顶部只留一条放"打开左栏"按钮的窄条。
import type { ReactNode } from 'react'
import { IconMenu } from './Icons'

export function Shell({ testId, sidebar, center, side, overlays, mobileBar }: {
  testId: string; sidebar?: ReactNode; center: ReactNode; side?: ReactNode; overlays?: ReactNode
  /** 手机端顶部窄条里，"打开左栏"按钮右边的内容（问答视图里是项目信息条） */
  mobileBar?: { onOpen: () => void; extra?: ReactNode } | null
}) {
  return (
    <div className="app shell" data-testid={testId}>
      {sidebar}
      <div className="shell-col">
        {mobileBar && (
          <div className="m-bar" data-testid="mobile-bar">
            <button className="btn btn-secondary btn-icon btn-quiet" aria-label="打开左栏" data-testid="open-drawer" onClick={mobileBar.onOpen}><IconMenu /></button>
            <span className="grow" />
            {mobileBar.extra}
          </div>
        )}
        <div className="main">
          {center}
          {side}
        </div>
      </div>
      {overlays}
    </div>
  )
}
