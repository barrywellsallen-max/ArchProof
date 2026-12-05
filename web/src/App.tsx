import { useCallback, useEffect, useState } from 'react'
import { ApiError, getHealth, getMe, getStandards, logout } from './api'
import { setStandardsCount } from './standardsCount'
import { clearAuthMark, hasAuthMark, setAuthMark } from './authMark'
import { FigureViewerProvider } from './components/drawing/figures'
import { LightboxProvider } from './components/Lightbox'
import { Login } from './pages/Login'
import { Workspace } from './pages/Workspace'
import { parseHash, subscribeRoute, type Route } from './route'
import type { Health, Me, Quota } from './types'
import { clearChatCache } from './chatCache'
import { clearDrawingCache } from './components/drawing/cache'
import { clearPanelCache } from './panelCache'
import { cancelAppearanceSaves, setAppearance } from './appearance'
import { LocalModeContext } from './localMode'

type View = 'loading' | 'login' | 'app'

/** 在线模式没有设置页、本地模式没有个人中心：访问对方的地址一律回到问答（新窗口） */
function mapRoute(route: Route, local: boolean): Route {
  if (!local && route.kind === 'settings') return { kind: 'chat' }
  if (local && route.kind === 'account') return { kind: 'chat' }
  if (local && route.kind === 'events') return { kind: 'project', id: route.id }       // 阶段 5：本地单用户模式没有操作记录
  return route
}

export default function App() {
  const [view, setView] = useState<View>('loading')
  const [me, setMe] = useState<Me | null>(null)
  const [pendingMe, setPendingMe] = useState<Me | null>(null)
  const [stdCount, setStdCount] = useState(0)
  const [health, setHealth] = useState<Health | null>(null)
  const [bootError, setBootError] = useState(false)
  const refreshHealth = useCallback(async () => { setHealth(await getHealth()) }, [])
  // 路由沿用 hash（#/ 问答，#/drawing 上传页，#/drawing/{task_id} 进度或结果）；前进、后退、刷新都按 hash 恢复
  const [route, setRoute] = useState<Route>(() => parseHash())

  const enter = useCallback(async (m: Me) => {
    // 登录响应保持原接口；进入应用前从 /me 同步账号外观。
    if (!m.appearance) { try { m = await getMe() } catch { /* 沿用原登录结果 */ } }
    setAppearance(m.appearance)
    if (m.mode !== 'local' && (m.must_change || m.need_secq)) {
      setPendingMe(m)
      setView('login')
      return
    }
    setPendingMe(null)
    setMe(m)
    setRoute(parseHash())
    setView('app')
    getStandards().then(d => { setStandardsCount(d.count); setStdCount(d.count) }).catch(() => {})
  }, [])

  useEffect(() => {
    let alive = true
    const boot = async () => {
      // 先问一次 /api/health 判断模式；读不到时按在线模式处理（保持原有的登录流程）
      let status: Health | null = null
      try { status = await getHealth() } catch { /* 按在线模式处理 */ }
      if (!alive) return
      if (status) setHealth(status)
      if (status?.mode === 'local') {
        if (status.keys_required.some(name => !status.keys_ready[name])) location.hash = '#/settings'
        try { const user = await getMe(); if (alive) enter(user) }
        catch { if (alive) setBootError(true) }
        return
      }
      // 新打开页面（没有本标签页的登录标记）：先作废旧凭证，再显示邀请码页面；有标记（同一标签页刷新）才自动进入
      if (!hasAuthMark()) {
        logout().catch(() => { /* 旧凭证作废失败也要求重新输入邀请码 */ }).finally(() => setView('login'))
        return
      }
      getMe().then(enter).catch(e => {
        // 401 = 未登录；其他错误（如服务暂时不可用）也先回到登录页，由用户重试
        if (!(e instanceof ApiError)) console.warn(e)
        setView('login')
      })
    }
    void boot()
    return () => { alive = false }
  }, [enter])

  useEffect(() => {
    const on = () => setRoute(prev => {
      const next = parseHash()
      if (prev.kind === next.kind) {
        if (prev.kind === 'chat' || prev.kind === 'account' || prev.kind === 'settings') return prev
        if (prev.kind === 'drawing' && next.kind === 'drawing' && prev.taskId === next.taskId) return prev
        if (prev.kind === 'library' && next.kind === 'library' && prev.docId === next.docId) return prev
        if (prev.kind === 'rules' && next.kind === 'rules' && prev.ruleId === next.ruleId) return prev
        if ((prev.kind === 'project' || prev.kind === 'events') && prev.kind === next.kind && prev.id === next.id) return prev
      }
      return next
    })
    const off = subscribeRoute(on)
    window.addEventListener('hashchange', on)
    return () => { off(); window.removeEventListener('hashchange', on) }
  }, [])

  const toLogin = useCallback(() => {
    cancelAppearanceSaves()
    clearDrawingCache(); clearChatCache(); clearPanelCache()
    clearAuthMark(); setPendingMe(null); setMe(null); setView('login')
    // 退出（或登录失效）后回到根地址：下一位登录的用户从新窗口开始，不停在个人中心等页面上
    try { history.replaceState(null, '', location.pathname + location.search); setRoute(parseHash()) } catch { /* 忽略 */ }
  }, [])
  const onQuota = useCallback((q: Quota) => setMe(m => (m ? { ...m, ...q } : m)), [])
  const doLogout = useCallback(async () => {
    try { await logout() } catch { /* 退出失败也清掉本地状态 */ }
    toLogin()
  }, [toLogin])

  if (bootError) return <div className="login"><p role="alert">无法连接服务，请检查服务是否启动。</p><button className="btn btn-secondary" onClick={() => location.reload()}>重试</button></div>
  if (view === 'loading') return <div className="login" aria-busy="true" />
  if (view === 'login' || !me) {
    return <Login pendingMe={pendingMe} onAuth={setAuthMark} onDone={m => { setAuthMark(); enter(m) }} />
  }
  return (
    <LocalModeContext.Provider value={{ health, refresh: refreshHealth }}>
    <LightboxProvider>
      <FigureViewerProvider>
        <Workspace me={me} standardsCount={stdCount} route={mapRoute(route, health?.mode === 'local')} onUnauthorized={toLogin} onLogout={doLogout} onQuota={onQuota} />
      </FigureViewerProvider>
    </LightboxProvider>
    </LocalModeContext.Provider>
  )
}
