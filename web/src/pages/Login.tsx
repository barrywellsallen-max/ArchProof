import { useEffect, useState } from 'react'
import { ApiError, authLogin, authRegister, changePassword, getSecq, resetPassword, setSecq } from '../api'
import type { Me } from '../types'

const PRESET_QUESTIONS = [
  '你第一份工作所在的设计院叫什么？',
  '你本科毕业设计的题目是什么？',
  '你小学班主任的姓氏是什么？',
] as const
const CUSTOM_OPTION = '自定义问题…'

type DialogKind = 'none' | 'newpw' | 'secq' | 'reset'

export function Login({
  pendingMe,
  onAuth,
  onDone,
}: {
  pendingMe?: Me | null
  onAuth?: () => void
  onDone: (me: Me) => void
}) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  // 登录 / 注册两个标签（阶段 5 任务 ①，画板 S5Login）：登录只登录已有账号，新用户到"注册"标签建账号
  const [tab, setTab] = useState<'login' | 'register'>('login')
  const [regUser, setRegUser] = useState('')
  const [regPw, setRegPw] = useState('')
  const [regPw2, setRegPw2] = useState('')
  const [regErr, setRegErr] = useState('')
  const [regTaken, setRegTaken] = useState(false)

  const [currentUser, setCurrentUser] = useState<Me | null>(pendingMe ?? null)
  const [dialog, setDialog] = useState<DialogKind>(() => {
    if (pendingMe?.must_change) return 'newpw'
    if (pendingMe?.need_secq) return 'secq'
    return 'none'
  })

  // 设置新密码（临时密码登录后 must_change=1）
  const [newPw, setNewPw] = useState('')
  const [confirmPw, setConfirmPw] = useState('')
  const [newPwErr, setNewPwErr] = useState('')

  // 设置密保问题
  const [secqSelect, setSecqSelect] = useState<string>(PRESET_QUESTIONS[0])
  const [customSecq, setCustomSecq] = useState('')
  const [secqAnswer, setSecqAnswer] = useState('')
  const [secqErr, setSecqErr] = useState('')

  // 忘记密码重置
  const [resetUser, setResetUser] = useState('')
  const [resetQuestion, setResetQuestion] = useState('')
  const [resetLoadedUser, setResetLoadedUser] = useState('')
  const [resetAnswer, setResetAnswer] = useState('')
  const [resetNewPw, setResetNewPw] = useState('')
  const [resetErr, setResetErr] = useState('')
  const [resetLoadingQ, setResetLoadingQ] = useState(false)

  useEffect(() => {
    if (pendingMe) {
      setCurrentUser(pendingMe)
      if (pendingMe.must_change) setDialog('newpw')
      else if (pendingMe.need_secq) setDialog('secq')
    }
  }, [pendingMe])

  const afterAuth = (r: Awaited<ReturnType<typeof authLogin>>) => {
    onAuth?.()
    const me: Me = {
      uid: r.uid,
      username: r.username,
      must_change: r.must_change,
      need_secq: r.need_secq,
      daily_limit: r.daily_limit,
      used_today: r.used_today,
      remaining: r.remaining,
      reset_at: r.reset_at,
    }
    setCurrentUser(me)
    if (r.must_change) {
      setNewPw('')
      setConfirmPw('')
      setNewPwErr('')
      setDialog('newpw')
    } else if (r.need_secq) {
      setSecqSelect(PRESET_QUESTIONS[0])
      setCustomSecq('')
      setSecqAnswer('')
      setSecqErr('')
      setDialog('secq')
    } else {
      onDone(me)
    }
  }

  const submitLogin = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!username.trim() || !password || busy) return
    setBusy(true)
    setErr('')
    try {
      afterAuth(await authLogin(username.trim(), password))
    } catch (ex) {
      setErr(ex instanceof ApiError ? ex.message : '网络异常，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  const submitRegister = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!regUser.trim() || !regPw || busy) return
    if (regPw !== regPw2) {
      setRegErr('两次输入的密码不一致')
      return
    }
    setBusy(true)
    setRegErr('')
    setRegTaken(false)
    try {
      afterAuth(await authRegister(regUser.trim(), regPw))
    } catch (ex) {
      if (ex instanceof ApiError && ex.code === 'username_taken') setRegTaken(true)
      setRegErr(ex instanceof ApiError ? ex.message : '网络异常，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  const switchTab = (t: 'login' | 'register') => {
    setTab(t)
    setErr('')
    setRegErr('')
    setRegTaken(false)
  }

  const submitNewPw = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!newPw || busy) return
    if (newPw !== confirmPw) {
      setNewPwErr('两次输入的密码不一致')
      return
    }
    setBusy(true)
    setNewPwErr('')
    try {
      const r = await changePassword('', newPw)
      const nextMe: Me = currentUser
        ? { ...currentUser, must_change: r.must_change, need_secq: r.need_secq }
        : { uid: r.uid, username: r.username, must_change: r.must_change, need_secq: r.need_secq, daily_limit: 50, used_today: 0, remaining: 50, reset_at: null }
      setCurrentUser(nextMe)
      if (r.need_secq) {
        setSecqSelect(PRESET_QUESTIONS[0])
        setCustomSecq('')
        setSecqAnswer('')
        setSecqErr('')
        setDialog('secq')
      } else {
        setDialog('none')
        onDone(nextMe)
      }
    } catch (ex) {
      setNewPwErr(ex instanceof ApiError ? ex.message : '网络异常，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  const submitSecq = async (e: React.FormEvent) => {
    e.preventDefault()
    const q = (secqSelect === CUSTOM_OPTION ? customSecq : secqSelect).trim()
    if (!q || !secqAnswer.trim() || busy) return
    setBusy(true)
    setSecqErr('')
    try {
      await setSecq(q, secqAnswer.trim())
      const nextMe: Me = currentUser
        ? { ...currentUser, need_secq: false, must_change: false }
        : { uid: '', username: username.trim(), need_secq: false, must_change: false, daily_limit: 50, used_today: 0, remaining: 50, reset_at: null }
      setDialog('none')
      onDone(nextMe)
    } catch (ex) {
      setSecqErr(ex instanceof ApiError ? ex.message : '网络异常，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  const loadResetQuestion = async (targetUser?: string) => {
    const u = (targetUser ?? resetUser).trim()
    if (!u || resetLoadingQ) return
    setResetLoadingQ(true)
    setResetErr('')
    try {
      const r = await getSecq(u)
      setResetQuestion(r.question)
      setResetLoadedUser(u)
    } catch (ex) {
      setResetErr(ex instanceof ApiError ? ex.message : '网络异常，请稍后重试')
    } finally {
      setResetLoadingQ(false)
    }
  }

  const openForgot = () => {
    const u = username.trim()
    setResetUser(u)
    setResetQuestion('')
    setResetLoadedUser('')
    setResetAnswer('')
    setResetNewPw('')
    setResetErr('')
    setDialog('reset')
    if (u) void loadResetQuestion(u)
  }

  const submitReset = async (e: React.FormEvent) => {
    e.preventDefault()
    const u = resetUser.trim()
    if (!u || busy) return
    if (!resetQuestion || resetLoadedUser !== u) {
      await loadResetQuestion(u)
      if (!resetAnswer.trim() || !resetNewPw) return
    }
    if (!resetAnswer.trim() || !resetNewPw) return
    setBusy(true)
    setResetErr('')
    try {
      const r = await resetPassword(u, resetAnswer.trim(), resetNewPw)
      onAuth?.()
      setDialog('none')
      onDone({
        uid: r.uid,
        username: r.username,
        must_change: r.must_change,
        need_secq: r.need_secq,
        daily_limit: r.daily_limit,
        used_today: r.used_today,
        remaining: r.remaining,
        reset_at: r.reset_at,
      })
    } catch (ex) {
      setResetErr(ex instanceof ApiError ? ex.message : '网络异常，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  const inputCls = err ? 'input input-err' : 'input'

  return (
    <div className="login">
      <div className="login-brand">
        <h1>建筑规范智能检索助手</h1>
        <span className="muted" style={{ fontSize: 14 }}>规范检索 · 图纸自查</span>
      </div>

      <form className="login-card" aria-label={tab === 'login' ? '登录' : '注册'} onSubmit={tab === 'login' ? submitLogin : submitRegister} data-testid="login-form">
        <div className="login-tabs" role="tablist">
          <button type="button" role="tab" aria-selected={tab === 'login'} className={tab === 'login' ? 'login-tab on' : 'login-tab'} onClick={() => switchTab('login')} data-testid="tab-login">登录</button>
          <button type="button" role="tab" aria-selected={tab === 'register'} className={tab === 'register' ? 'login-tab on' : 'login-tab'} onClick={() => switchTab('register')} data-testid="tab-register">注册</button>
        </div>
        {tab === 'register' ? (
          <>
            <label className="login-field">
              <span>用户名</span>
              <input
                className={regTaken ? 'input input-err' : 'input'}
                autoFocus
                autoComplete="username"
                spellCheck={false}
                value={regUser}
                maxLength={40}
                aria-label="用户名"
                data-testid="reg-username"
                onChange={e => { setRegUser(e.target.value); if (regErr) { setRegErr(''); setRegTaken(false) } }}
              />
            </label>
            {regErr && <span className="err" role="alert" data-testid="reg-error" style={{ marginTop: -8 }}>{regErr}</span>}
            <span className="small muted" style={{ marginTop: -8 }} data-testid="reg-hint">请勿使用真实姓名；项目成员会看到你的用户名</span>
            <label className="login-field">
              <span>密码</span>
              <input
                className="input"
                type="password"
                autoComplete="new-password"
                value={regPw}
                maxLength={200}
                aria-label="密码"
                data-testid="reg-password"
                onChange={e => { setRegPw(e.target.value); if (regErr && !regTaken) setRegErr('') }}
              />
            </label>
            <label className="login-field">
              <span>确认密码</span>
              <input
                className="input"
                type="password"
                autoComplete="new-password"
                value={regPw2}
                maxLength={200}
                aria-label="确认密码"
                data-testid="reg-confirm"
                onChange={e => { setRegPw2(e.target.value); if (regErr && !regTaken) setRegErr('') }}
              />
            </label>
            <button className="btn btn-primary" type="submit" disabled={busy || !regUser.trim() || !regPw || !regPw2} data-testid="reg-submit">
              {busy && dialog === 'none' ? '注册中……' : '注册'}
            </button>
            <button type="button" className="login-link" style={{ alignSelf: 'flex-start' }} onClick={() => switchTab('login')} data-testid="to-login">已有账号？登录</button>
            <div className="notice" data-testid="privacy-notice">测试版：提问内容会被记录用于改进产品，请勿输入涉密项目信息。</div>
          </>
        ) : (<>
        <label className="login-field">
          <span>用户名</span>
          <input
            className={inputCls}
            autoFocus
            autoComplete="username"
            spellCheck={false}
            value={username}
            maxLength={40}
            aria-label="用户名"
            data-testid="username-input"
            onChange={e => { setUsername(e.target.value); if (err) setErr('') }}
          />
        </label>
        <label className="login-field">
          <span>密码</span>
          <input
            className={inputCls}
            type="password"
            autoComplete="current-password"
            value={password}
            maxLength={200}
            aria-label="密码"
            data-testid="password-input"
            onChange={e => { setPassword(e.target.value); if (err) setErr('') }}
          />
        </label>
        {err && <span className="err" role="alert" data-testid="login-error">{err}</span>}
        <button className="btn btn-primary" type="submit" disabled={busy || !username.trim() || !password} data-testid="login-submit">
          {busy && dialog === 'none' ? '登录中……' : '登录'}
        </button>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <div className="login-foot">
            <button type="button" className="login-link" onClick={() => switchTab('register')} data-testid="to-register">还没有账号？注册</button>
            <button type="button" className="login-link" onClick={openForgot} data-testid="forgot-password">忘记密码？</button>
          </div>
        </div>
        <div className="notice" data-testid="privacy-notice">测试版：提问内容会被记录用于改进产品，请勿输入涉密项目信息。</div>
        </>)}
      </form>

      {dialog === 'newpw' && (
        <div className="login-overlay">
          <form className="login-card login-dialog" role="dialog" aria-label="设置新密码" onSubmit={submitNewPw} data-testid="newpw-dialog">
            <h2>设置新密码</h2>
            <p className="small muted" style={{ lineHeight: 1.7 }}>临时密码仅限本次登录使用，请先设置新密码，下一步再重新设置密保问题。</p>
            <label className="login-field">
              <span>新密码</span>
              <input
                className="input"
                type="password"
                autoFocus
                autoComplete="new-password"
                value={newPw}
                aria-label="新密码"
                data-testid="newpw-input"
                onChange={e => setNewPw(e.target.value)}
              />
            </label>
            <label className="login-field">
              <span>确认新密码</span>
              <input
                className="input"
                type="password"
                autoComplete="new-password"
                value={confirmPw}
                aria-label="确认新密码"
                data-testid="newpw-confirm"
                onChange={e => setConfirmPw(e.target.value)}
              />
            </label>
            {newPwErr && <span className="err" role="alert" data-testid="newpw-error">{newPwErr}</span>}
            <button className="btn btn-primary" type="submit" disabled={busy || !newPw || !confirmPw} data-testid="newpw-submit">
              下一步
            </button>
          </form>
        </div>
      )}

      {dialog === 'secq' && (
        <div className="login-overlay">
          <form className="login-card login-dialog" role="dialog" aria-label="设置密保问题" onSubmit={submitSecq} data-testid="secq-dialog">
            <h2>账号已创建，设置密保问题</h2>
            <p className="small muted" style={{ lineHeight: 1.7 }}>忘记密码时回答这个问题即可重置。</p>
            <label className="login-field">
              <span>密保问题</span>
              <select
                className="input"
                aria-label="密保问题"
                value={secqSelect}
                data-testid="secq-question"
                onChange={e => setSecqSelect(e.target.value)}
              >
                {PRESET_QUESTIONS.map(q => <option key={q} value={q}>{q}</option>)}
                <option value={CUSTOM_OPTION}>{CUSTOM_OPTION}</option>
              </select>
            </label>
            {secqSelect === CUSTOM_OPTION && (
              <label className="login-field">
                <span>自定义问题</span>
                <input
                  className="input"
                  value={customSecq}
                  maxLength={50}
                  placeholder="请输入自定义密保问题（1–50 字）"
                  aria-label="自定义问题"
                  data-testid="secq-custom-question"
                  onChange={e => setCustomSecq(e.target.value)}
                />
              </label>
            )}
            <label className="login-field">
              <span>答案</span>
              <input
                className="input"
                autoFocus
                value={secqAnswer}
                aria-label="答案"
                data-testid="secq-answer"
                onChange={e => setSecqAnswer(e.target.value)}
              />
            </label>
            {secqErr && <span className="err" role="alert" data-testid="secq-error">{secqErr}</span>}
            <button
              className="btn btn-primary"
              type="submit"
              disabled={busy || !secqAnswer.trim() || (secqSelect === CUSTOM_OPTION && !customSecq.trim())}
              data-testid="secq-submit"
            >
              完成，进入应用
            </button>
          </form>
        </div>
      )}

      {dialog === 'reset' && (
        <div className="login-overlay">
          <form className="login-card login-dialog" role="dialog" aria-label="重置密码" onSubmit={submitReset} data-testid="reset-dialog">
            <h2>重置密码</h2>
            <label className="login-field">
              <span>用户名</span>
              <div style={{ display: 'flex', gap: 8 }}>
                <input
                  className="input"
                  autoFocus
                  value={resetUser}
                  aria-label="用户名"
                  data-testid="reset-username"
                  onChange={e => setResetUser(e.target.value)}
                  onBlur={() => { if (resetUser.trim() && resetLoadedUser !== resetUser.trim()) void loadResetQuestion() }}
                />
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={!resetUser.trim() || resetLoadingQ}
                  onClick={() => void loadResetQuestion()}
                  data-testid="reset-next"
                >
                  下一步
                </button>
              </div>
            </label>
            <div className="login-field">
              <span>密保问题</span>
              <span style={{ fontSize: 15, color: 'var(--color-text)', padding: '4px 0', minHeight: 24 }} data-testid="reset-question">
                {resetQuestion || (resetLoadingQ ? '正在查询……' : '输入用户名后失焦或点击“下一步”查看')}
              </span>
            </div>
            <label className="login-field">
              <span>答案</span>
              <input
                className="input"
                value={resetAnswer}
                aria-label="答案"
                data-testid="reset-answer"
                onChange={e => setResetAnswer(e.target.value)}
              />
            </label>
            <label className="login-field">
              <span>新密码</span>
              <input
                className="input"
                type="password"
                autoComplete="new-password"
                value={resetNewPw}
                aria-label="新密码"
                data-testid="reset-password"
                onChange={e => setResetNewPw(e.target.value)}
              />
            </label>
            {resetErr && <span className="err" role="alert" data-testid="reset-error">{resetErr}</span>}
            <div style={{ display: 'flex', gap: 10 }}>
              <button type="button" className="btn btn-secondary" style={{ flex: 1 }} onClick={() => setDialog('none')} data-testid="reset-cancel">
                取消
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                style={{ flex: 2 }}
                disabled={busy || !resetUser.trim() || !resetAnswer.trim() || !resetNewPw}
                data-testid="reset-submit"
              >
                重置并登录
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}
