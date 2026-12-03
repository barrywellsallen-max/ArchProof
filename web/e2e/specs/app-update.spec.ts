import { test, expect } from '@playwright/test'
import { reset, login, MOCK } from '../helpers'

async function adminLogin(page: import('@playwright/test').Page) {
  await page.goto('/admin')
  await page.getByTestId('admin-username').fill('admin')
  await page.getByTestId('admin-password').fill('e2e-admin-pass')
  await page.getByTestId('admin-login-submit').click()
  await expect(page.getByTestId('admin-app')).toBeVisible()
}

test('本地设置页：启动不自动检查；检查更新覆盖有更新、已是最新与检查失败', async ({ page, request }) => {
  await reset(request, { local: true, keysRequired: [] })
  await request.post(`${MOCK}/__mock/update`, { data: { runtime: 'release', checkMode: 'update', latestVersion: '0.1.1' } })

  await page.goto('/#/settings')
  await expect(page.getByTestId('update-section')).toBeVisible()
  await expect(page.getByTestId('update-current-version')).toContainText('v0.1.0')
  // 打开设置页时不会自动发起联网检查
  expect((await (await request.get(`${MOCK}/__mock/update`)).json()).checkCalls).toBe(0)

  // 有更新
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-result')).toContainText('发现新版本：v0.1.1')
  await expect(page.getByTestId('update-release-notes')).toContainText('修复若干问题')
  await expect(page.getByTestId('update-restart-note')).toHaveText('更新期间程序会重启，数据不受影响')
  await expect(page.getByTestId('update-start-btn')).toBeVisible()

  // 已是最新
  await request.post(`${MOCK}/__mock/update`, { data: { checkMode: 'latest' } })
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-result')).toContainText('已是最新版本（v0.1.0）')
  await expect(page.getByTestId('update-start-btn')).toHaveCount(0)

  // 检查失败
  await request.post(`${MOCK}/__mock/update`, { data: { checkMode: 'fail' } })
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-check-error')).toContainText('检查失败，请稍后再试，或到 GitHub Releases 页面查看')
})

test('本地设置页：发布包一键更新显示进度并重启刷新到新版本', async ({ page, request }) => {
  await reset(request, { local: true, keysRequired: [] })
  await request.post(`${MOCK}/__mock/update`, { data: { runtime: 'release', checkMode: 'update', latestVersion: '0.1.1', startMode: 'success' } })

  await page.goto('/#/settings')
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-start-btn')).toBeVisible()
  await page.getByTestId('update-start-btn').click()

  // 看到下载与重启进度，随后 /api/health 返回 v0.1.1 后自动刷新页面
  await expect(page.getByTestId('update-progress')).toBeVisible()
  await expect(page.getByTestId('update-current-version')).toContainText('v0.1.1', { timeout: 15000 })
})

test('本地设置页：Docker 与源码运行方式不显示一键更新按钮，分别显示对应更新说明', async ({ page, request }) => {
  await reset(request, { local: true, keysRequired: [] })
  await request.post(`${MOCK}/__mock/update`, { data: { runtime: 'docker', checkMode: 'update', latestVersion: '0.1.1' } })

  await page.goto('/#/settings')
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-result')).toContainText('发现新版本：v0.1.1')
  await expect(page.getByTestId('update-start-btn')).toHaveCount(0)
  await expect(page.getByTestId('update-steps')).toBeVisible()
  await expect(page.getByTestId('update-command')).toContainText('docker compose -f docker-compose.local.yml pull')
  await expect(page.getByTestId('update-steps')).toContainText('data/')

  // 源码运行方式提示使用根目录更新脚本
  await request.post(`${MOCK}/__mock/update`, { data: { runtime: 'source', checkMode: 'update', latestVersion: '0.1.1' } })
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-start-btn')).toHaveCount(0)
  await expect(page.getByTestId('update-steps')).toContainText('关闭程序后运行根目录的 更新.bat（macOS / Linux：./update.sh）')
})

test('在线后台：主管理员看到版本与更新区块并只显示更新步骤，普通管理员看不到，普通用户个人中心不出现', async ({ page, request }) => {
  await reset(request)
  await request.post(`${MOCK}/__mock/stage6`, { data: { adminRole: 'owner', hasOwner: true } })
  await request.post(`${MOCK}/__mock/update`, { data: { runtime: 'docker', checkMode: 'update', latestVersion: '0.1.1' } })

  await adminLogin(page)
  await page.getByTestId('nav-account').click()
  await expect(page.getByTestId('update-section')).toBeVisible()
  await expect(page.getByTestId('update-current-version')).toContainText('v0.1.0')
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-result')).toContainText('发现新版本：v0.1.1')
  await expect(page.getByTestId('update-start-btn')).toHaveCount(0)
  await expect(page.getByTestId('update-command')).toContainText('docker compose up -d --build')

  // 普通管理员看不到区块
  await request.post(`${MOCK}/__mock/stage6`, { data: { adminRole: 'admin', hasOwner: true } })
  await page.reload()
  await expect(page.getByTestId('admin-app')).toBeVisible()
  await page.getByTestId('nav-account').click()
  await expect(page.getByTestId('admin-account-form')).toBeVisible()
  await expect(page.getByTestId('update-section')).toHaveCount(0)

  // 在线普通用户个人中心不出现更新区块
  await login(page)
  await page.goto('/#/account')
  await expect(page.getByTestId('account-page')).toBeVisible()
  await expect(page.getByTestId('update-section')).toHaveCount(0)
})


test('Docker 本地版：可自动更新时显示按钮、进度并刷新到新版本', async ({ page, request }) => {
  await reset(request, { local: true, keysRequired: [] })
  await request.post(`${MOCK}/__mock/update`, { data: { runtime: 'docker', dockerAuto: true, checkMode: 'update', latestVersion: '0.1.1', startMode: 'success' } })
  await page.goto('/#/settings')
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-start-btn')).toBeVisible()
  await page.getByTestId('update-start-btn').click()
  await expect(page.getByTestId('update-progress')).toBeVisible()
  await expect(page.getByTestId('update-cancel-btn')).not.toBeVisible()
  await expect(page.getByTestId('update-current-version')).toContainText('v0.1.1', { timeout: 15000 })
})

test('Docker 本地版：失败提示在主动检查后消失，重新打开不重复提示', async ({ page, request }) => {
  await reset(request, { local: true, keysRequired: [] })
  await request.post(`${MOCK}/__mock/update`, { data: { runtime: 'docker', dockerAuto: true, status: 'failed', phase: 'failed', target_version: '0.1.1', error: '更新失败，已恢复为 0.1.0', last_result: { ok: false, message: '更新失败，已恢复为 0.1.0' } } })
  await page.goto('/#/settings')
  await expect(page.getByTestId('update-rollback-error')).toBeVisible()
  await expect(page.getByTestId('update-error')).toBeVisible()
  await page.getByTestId('update-check-btn').click()
  await expect(page.getByTestId('update-rollback-error')).toHaveCount(0)
  await expect(page.getByTestId('update-error')).toHaveCount(0)
  await page.reload()
  await expect(page.getByTestId('update-section')).toBeVisible()
  await expect(page.getByTestId('update-rollback-error')).toHaveCount(0)
  await expect(page.getByTestId('update-error')).toHaveCount(0)
})
