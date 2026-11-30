import fs from 'node:fs'
import path from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { PASSWORD, USER, login, logout, reset } from '../helpers'

const SCREEN_DIR = process.env.STAGE2_SCREEN_DIR || ''
async function shot(page: Page, name: string) {
  if (!SCREEN_DIR) return
  fs.mkdirSync(SCREEN_DIR, { recursive: true })
  await page.screenshot({ path: path.join(SCREEN_DIR, `${name}.png`) })
}

test.beforeEach(async ({ request }) => { await reset(request) })

test('登录页：画板文案、已有账号密码错误提示、登录、刷新保持登录、退出', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '建筑规范智能检索助手' })).toBeVisible()
  await expect(page.getByText('规范检索 · 图纸自查')).toBeVisible()
  await expect(page.getByTestId('tab-login')).toHaveAttribute('aria-selected', 'true')       // 阶段 5：登录 / 注册两个标签，登录只登录已有账号
  await expect(page.getByTestId('tab-register')).toBeVisible()
  await expect(page.getByText('首次登录自动注册账号')).toHaveCount(0)
  await expect(page.getByTestId('privacy-notice')).toContainText('测试版：提问内容会被记录用于改进产品，请勿输入涉密项目信息')
  await expect(page.getByTestId('login-submit')).toBeDisabled()

  // 已有账号输错密码：两个输入框标红，显示画板文案
  await page.getByTestId('username-input').fill(USER)
  await page.getByTestId('password-input').fill('wrong-password')
  await page.getByTestId('login-submit').click()
  await expect(page.getByTestId('login-error')).toHaveText('用户名或密码不正确')
  await expect(page.getByTestId('username-input')).toHaveClass(/input-err/)
  await expect(page.getByTestId('password-input')).toHaveClass(/input-err/)
  await shot(page, '03_密码错')

  // 正确密码登录（用户名不区分大小写）
  await page.getByTestId('username-input').fill(USER.toUpperCase())
  await page.getByTestId('password-input').fill(PASSWORD)
  await page.getByTestId('login-submit').click()
  await expect(page.getByTestId('chat-page')).toBeVisible()
  await expect(page.getByTestId('empty-hello')).toBeVisible()

  await page.reload()                                                     // 同一标签页刷新：直接进入主界面
  await expect(page.getByTestId('chat-page')).toBeVisible()

  await logout(page)
  await expect(page.getByTestId('login-form')).toBeVisible()
  await page.reload()
  await expect(page.getByTestId('login-form')).toBeVisible()               // 退出后刷新仍是登录页
})

test('登录页：用户名不存在与密码错误同一提示，不会自动注册', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('username-input').fill('never_registered')
  await page.getByTestId('password-input').fill('arch-pass-2026')
  await page.getByTestId('login-submit').click()
  await expect(page.getByTestId('login-error')).toHaveText('用户名或密码不正确')
  await expect(page.getByTestId('secq-dialog')).toHaveCount(0)
  await expect(page.getByTestId('chat-page')).toHaveCount(0)
})

test('注册标签：提示文案、两次密码不一致、用户名已被使用提示换一个', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('tab-register').click()
  await expect(page.getByTestId('reg-hint')).toHaveText('请勿使用真实姓名；项目成员会看到你的用户名')
  await expect(page.getByTestId('reg-submit')).toBeDisabled()
  await page.getByTestId('reg-username').fill('fresh_arch_1')
  await page.getByTestId('reg-password').fill('arch-pass-2026')
  await page.getByTestId('reg-confirm').fill('mismatch-2026')
  await page.getByTestId('reg-submit').click()
  await expect(page.getByTestId('reg-error')).toHaveText('两次输入的密码不一致')
  await shot(page, '05_注册密码不一致')
  // 用户名已被使用：提示换一个，用户名框标红
  await page.getByTestId('reg-username').fill(USER)
  await page.getByTestId('reg-confirm').fill('arch-pass-2026')
  await page.getByTestId('reg-submit').click()
  await expect(page.getByTestId('reg-error')).toHaveText(`用户名「${USER}」已被使用，请换一个`)
  await expect(page.getByTestId('reg-username')).toHaveClass(/input-err/)
  await shot(page, '06_用户名已被使用')
  await page.getByTestId('to-login').click()
  await expect(page.getByTestId('username-input')).toBeVisible()
})

test('注册 → 弹出设置密保问题（含自定义问题与刷新恢复）→ 进入应用', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('tab-register').click()
  await page.getByTestId('reg-username').fill('new_arch_01')
  await page.getByTestId('reg-password').fill('arch-pass-2026')
  await page.getByTestId('reg-confirm').fill('arch-pass-2026')
  await shot(page, '01_注册')
  await page.getByTestId('reg-submit').click()

  // 注册后未设密保：不进应用，弹出设置密保问题
  const dlg = page.getByTestId('secq-dialog')
  await expect(dlg).toBeVisible()
  await expect(dlg).toContainText('账号已创建，设置密保问题')
  await expect(dlg).toContainText('忘记密码时回答这个问题即可重置。')
  await expect(page.getByTestId('chat-page')).toHaveCount(0)
  await shot(page, '02_设密保')

  // 未完成设置时刷新页面：按 GET /api/me 的 need_secq 再次弹出密保弹窗
  await page.reload()
  await expect(page.getByTestId('secq-dialog')).toBeVisible()
  await expect(page.getByTestId('chat-page')).toHaveCount(0)

  // 选择"自定义问题…"时出现自定义输入框
  await page.getByTestId('secq-question').selectOption('自定义问题…')
  await expect(page.getByTestId('secq-custom-question')).toBeVisible()
  // 切回预设问题并填写答案
  await page.getByTestId('secq-question').selectOption('你本科毕业设计的题目是什么？')
  await page.getByTestId('secq-answer').fill('城市文化中心设计')
  await page.getByTestId('secq-submit').click()

  await expect(page.getByTestId('secq-dialog')).toHaveCount(0)
  await expect(page.getByTestId('chat-page')).toBeVisible()
})

test('忘记密码：查询密保问题 → 答错提示 → 答对重置并直接登录', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('forgot-password').click()
  const dlg = page.getByTestId('reset-dialog')
  await expect(dlg).toBeVisible()

  // 输入用户名失焦后自动拉取密保问题
  await page.getByTestId('reset-username').fill(USER)
  await page.getByTestId('reset-answer').focus()
  await expect(page.getByTestId('reset-question')).toHaveText('你第一份工作所在的设计院叫什么？')
  await shot(page, '04_重置密码')

  // 答错
  await page.getByTestId('reset-answer').fill('错误的院')
  await page.getByTestId('reset-password').fill('reset-pass-2026')
  await page.getByTestId('reset-submit').click()
  await expect(page.getByTestId('reset-error')).toHaveText('用户名或答案不正确。')

  // 答对 → 重置并直接登录进入应用
  await page.getByTestId('reset-answer').fill('华东院')
  await page.getByTestId('reset-submit').click()
  await expect(page.getByTestId('reset-dialog')).toHaveCount(0)
  await expect(page.getByTestId('chat-page')).toBeVisible()
})

test('临时密码登录 → 先设置新密码 → 再设置密保问题 → 进入应用', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('username-input').fill('temp_arch')
  await page.getByTestId('password-input').fill('TEMP23456789')
  await page.getByTestId('login-submit').click()

  // 先弹出设置新密码
  const pwDlg = page.getByTestId('newpw-dialog')
  await expect(pwDlg).toBeVisible()
  await expect(page.getByTestId('chat-page')).toHaveCount(0)

  // 两次密码不一致提示
  await page.getByTestId('newpw-input').fill('new-arch-2026')
  await page.getByTestId('newpw-confirm').fill('mismatch-2026')
  await page.getByTestId('newpw-submit').click()
  await expect(page.getByTestId('newpw-error')).toContainText('两次输入的密码不一致')

  // 一致后提交 → 进入设置密保问题弹窗
  await page.getByTestId('newpw-confirm').fill('new-arch-2026')
  await page.getByTestId('newpw-submit').click()
  await expect(page.getByTestId('newpw-dialog')).toHaveCount(0)
  await expect(page.getByTestId('secq-dialog')).toBeVisible()

  // 完成密保设置后进入应用
  await page.getByTestId('secq-answer').fill('张老师')
  await page.getByTestId('secq-submit').click()
  await expect(page.getByTestId('secq-dialog')).toHaveCount(0)
  await expect(page.getByTestId('chat-page')).toBeVisible()
})

test('登录失效（401）时回到登录页', async ({ page, request }) => {
  await login(page)
  await request.post('http://127.0.0.1:8765/__mock/reset')
  await page.getByTestId('input').fill('电梯有什么要求')
  await page.getByTestId('send').click()
  await expect(page.getByTestId('login-form')).toBeVisible()
})
