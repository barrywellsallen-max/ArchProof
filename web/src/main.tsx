import { StrictMode, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import AdminApp from './admin/AdminApp'
import App from './App'
import './styles.css'
import { getHealth } from './api'

function AdminGate() {
  const [state, setState] = useState<'loading' | 'online' | 'local' | 'error'>('loading')
  useEffect(() => { getHealth().then(health => setState(health.mode === 'local' ? 'local' : 'online')).catch(() => setState('error')) }, [])
  if (state === 'loading') return <div aria-busy="true" />
  if (state === 'local') return <div className="login"><p>本地模式没有管理后台</p><a href="/">返回首页</a></div>
  if (state === 'error') return <div role="alert">无法连接服务，请刷新重试</div>
  return <AdminApp />
}

// /admin 是管理后台（普通界面没有入口）；其余路径是用户界面
const isAdmin = location.pathname === '/admin' || location.pathname.startsWith('/admin/')
createRoot(document.getElementById('root')!).render(<StrictMode>{isAdmin ? <AdminGate /> : <App />}</StrictMode>)
