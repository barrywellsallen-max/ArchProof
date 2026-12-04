import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { test, expect } from '@playwright/test'
import { reset, askAndWait, MOCK } from '../helpers'

const pdfPayload = (name: string) => ({
  name,
  mimeType: 'application/pdf',
  buffer: Buffer.from('%PDF-1.4\n%mock\n', 'utf-8'),
})

async function setupLocalKeys(request: Parameters<typeof reset>[0], page: import('@playwright/test').Page, missing = true) {
  await reset(request, { local: true })
  if (missing) {
    await request.post(`${MOCK}/__mock/config`, {
      data: {
        regulations: {
          source: '未生成',
          books_total: 0,
          books_ready: 0,
          missing: [],
          missing_names: [],
          grades: {},
        },
      },
    })
  } else {
    await request.post(`${MOCK}/__mock/config`, {
      data: {
        regulations: {
          source: '本地生成',
          books_total: 13,
          books_ready: 11,
          missing: ['GB 55035-2023', 'GB 50340-2016'],
          missing_names: ['城乡历史文化保护利用项目规范', '老年人居住建筑设计规范'],
          grades: {},
        },
      },
    })
  }
  await page.goto('/')
  for (const name of ['DeepSeek', '智谱']) {
    await page.getByLabel(`${name} API Key`, { exact: true }).fill('sk-test-0000')
  }
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('已保存，无需重启')).toBeVisible()
}

test('Docker 无规范库 → 选文件夹 → 识别表与进度 → 重启时断连 → 刷新后可问答', async ({ page, request }) => {
  await setupLocalKeys(request, page, true)
  await page.getByTestId('acc-back').click()
  await expect(page.getByTestId('library-missing-card')).toBeVisible()
  await expect(page.getByTestId('input')).toBeDisabled()

  // 选中真实临时文件夹（两份 PDF：一份任意中文名 + 一份旧版跳过，另加一份非 PDF 检验自动过滤）
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'zhucha-regbuild-e2e-'))
  try {
    fs.writeFileSync(path.join(dir, '随便起的名字 建筑防火.pdf'), '%PDF-1.4\n%mock\n')
    fs.writeFileSync(path.join(dir, '旧版防火规范.pdf'), '%PDF-1.4\n%mock\n')
    fs.writeFileSync(path.join(dir, '说明.txt'), 'ignored')
    await page.getByTestId('regbuild-folder-input').setInputFiles(dir)
    await expect(page.getByTestId('regbuild-selected-list')).toContainText('已选 2 个 PDF')
    await expect(page.getByTestId('regbuild-selected-list')).toContainText('已忽略 1 个非 PDF 文件')
    await expect(page.getByTestId('library-missing-card')).toContainText('会调用智谱接口，产生少量费用')

    await page.getByTestId('regbuild-start').click()

    // 进行中：识别结果表、缺本提示、进度、已用时间、日志
    await expect(page.getByTestId('regbuild-identified-table')).toBeVisible()
    await expect(page.getByTestId('regbuild-identified-table')).toContainText('随便起的名字 建筑防火.pdf')
    await expect(page.getByTestId('regbuild-identified-table')).toContainText('建筑设计防火规范')
    await expect(page.getByTestId('regbuild-identified-table')).toContainText('版次与配方不同')
    await expect(page.getByTestId('regbuild-missing-books')).toContainText('13 本清单中还缺')
    await expect(page.getByTestId('regbuild-logs')).toBeVisible()

    // 完成并自动重启 → /api/health 恢复后自动刷新页面，规范库可用且可正常提问
    await expect(page.getByTestId('library-missing-card')).toHaveCount(0, { timeout: 15000 })
    await expect(page.getByTestId('input')).toBeEnabled({ timeout: 10000 })
    await askAndWait(page, '消防电梯前室')
  } finally {
    fs.rmSync(dir, { recursive: true, force: true })
  }
})

test('首页长识别表只在首页内部滚动', async ({ page, request }) => {
  await setupLocalKeys(request, page)
  await request.post(`${MOCK}/__mock/regbuild`, { data: { mode: 'hold' } })
  await page.getByTestId('acc-back').click()
  await page.getByTestId('regbuild-files-input').setInputFiles(
    Array.from({ length: 18 }, (_, i) => pdfPayload(`规范 ${i + 1}.pdf`)),
  )
  await page.getByTestId('regbuild-start').click()
  await expect(page.getByTestId('regbuild-identified-table').locator('tbody tr')).toHaveCount(18)
  const sizes = await page.locator('.nw').evaluate(el => ({
    inner: el.scrollHeight - el.clientHeight,
    root: document.scrollingElement!.scrollHeight - window.innerHeight,
  }))
  expect(sizes.inner).toBeGreaterThan(0)
  expect(sizes.root).toBeLessThanOrEqual(0)
})

for (const missing of [true, false]) {
  test(`发布包快速重启跳过完成态仍自动刷新（${missing ? '首次生成' : '补充规范'}）`, async ({ page, request }) => {
    await setupLocalKeys(request, page, missing)
    await request.post(`${MOCK}/__mock/regbuild`, { data: { mode: 'hold' } })
    if (missing) await page.getByTestId('acc-back').click()
    else await page.getByTestId('settings-regbuild-toggle').click()
    await page.getByTestId('regbuild-files-input').setInputFiles(pdfPayload('规范.pdf'))
    await page.route('**/api/local/regbuild/status', async route => {
      const response = await route.fetch()
      const body = await response.json()
      // 模拟两次轮询之间完成并重启，新进程已经清空任务状态。
      await route.fulfill({ response, json: { ...body, boot_id: 'new-process', status: 'idle', phase: 'idle' } })
    })
    await page.route('**/api/health', async route => {
      const response = await route.fetch()
      const body = await response.json()
      await route.fulfill({ response, json: { ...body, regulations: { ...body.regulations, source: '本地生成', books_ready: 13 } } })
    })
    const refreshed = page.waitForEvent('framenavigated', { predicate: frame => frame === page.mainFrame(), timeout: 7000 })
    await page.getByTestId('regbuild-start').click()
    await refreshed
    await expect(page.getByTestId('library-missing-card')).toHaveCount(0)
    await expect(page.getByTestId('regbuild-books-table')).toHaveCount(0)
    if (missing) await expect(page.getByTestId('input')).toBeEnabled()
    else await expect(page.getByTestId('regulations-status')).toContainText('已有 13 本')
  })
}

test('发布包重启时先读到断连，恢复后仍自动刷新', async ({ page, request }) => {
  await setupLocalKeys(request, page)
  await page.getByTestId('acc-back').click()
  await page.getByTestId('regbuild-files-input').setInputFiles(pdfPayload('规范.pdf'))
  let disconnected = false
  await page.route('**/api/health', async route => {
    if (!disconnected) {
      disconnected = true
      await route.abort('connectionreset')
    } else {
      await route.continue()
    }
  })
  await page.getByTestId('regbuild-start').click()
  await expect(page.getByTestId('input')).toBeEnabled({ timeout: 15000 })
  expect(disconnected).toBe(true)
  await expect(page.getByTestId('library-missing-card')).toHaveCount(0)
})

test('源码手动重启后自动刷新首页', async ({ page, request }) => {
  await setupLocalKeys(request, page)
  await request.post(`${MOCK}/__mock/regbuild`, { data: { can_auto_restart: false } })
  await page.getByTestId('acc-back').click()
  await page.getByTestId('regbuild-files-input').setInputFiles(pdfPayload('规范.pdf'))
  await page.getByTestId('regbuild-start').click()
  await expect(page.getByTestId('regbuild-manual-restart')).toContainText('请重启程序')
  await expect(page.getByTestId('input')).toBeDisabled()
  // 模拟用户手动重启后，健康接口可用、任务恢复为空闲且 boot_id 已变。
  await request.post(`${MOCK}/__mock/regbuild`, { data: { restarting: true } })
  await expect(page.getByTestId('input')).toBeEnabled({ timeout: 15000 })
  await expect(page.getByTestId('regbuild-done-box')).toHaveCount(0)
})

test('旧进程仍有库时不提前刷新，超时有手动入口且恢复后仍刷新', async ({ page, request }) => {
  await setupLocalKeys(request, page, false)
  await page.clock.install()
  await page.getByTestId('settings-regbuild-toggle').click()
  await page.getByTestId('regbuild-files-input').setInputFiles(pdfPayload('规范.pdf'))
  let hold = true
  const oldHealth = await request.get(`${MOCK}/api/health`)
  const body = await oldHealth.json()
  await page.route('**/api/health', route => hold ? route.fulfill({ json: body }) : route.continue())
  await page.getByTestId('regbuild-start').click()
  await expect(page.getByTestId('regbuild-restart-banner')).toBeVisible()
  await page.clock.fastForward(121_000)
  await expect(page.getByTestId('regbuild-restart-timeout').getByRole('button', { name: '刷新页面' })).toBeVisible()
  const refreshed = page.waitForEvent('framenavigated', { predicate: frame => frame === page.mainFrame(), timeout: 12000 })
  hold = false
  await refreshed
  await expect(page.getByTestId('regulations-status')).toContainText('已有 1 本')
})

test('生成进行中可取消并提示缓存已保留', async ({ page, request }) => {
  await setupLocalKeys(request, page, true)
  await request.post(`${MOCK}/__mock/regbuild`, { data: { mode: 'hold' } })
  await page.getByTestId('acc-back').click()
  await page.getByTestId('regbuild-files-input').setInputFiles([pdfPayload('规范A.pdf')])
  await page.getByTestId('regbuild-start').click()
  await expect(page.getByTestId('regbuild-running-box')).toBeVisible()
  await expect(page.getByTestId('regbuild-progress')).toContainText('第 1 / 1 本')
  await page.getByTestId('regbuild-cancel').click()
  await expect(page.getByTestId('regbuild-cancelled')).toContainText('缓存已保留')
})

test('生成失败后显示原因并可重试续跑完成', async ({ page, request }) => {
  await setupLocalKeys(request, page, true)
  await request.post(`${MOCK}/__mock/regbuild`, { data: { mode: 'fail', can_auto_restart: false } })
  await page.getByTestId('acc-back').click()
  await page.getByTestId('regbuild-files-input').setInputFiles([pdfPayload('规范B.pdf')])
  await page.getByTestId('regbuild-start').click()
  await expect(page.getByTestId('regbuild-error')).toContainText('建索引失败', { timeout: 10000 })
  await expect(page.getByTestId('regbuild-retry')).toBeVisible()

  // 切换为成功（源码直跑模式不自动退出，便于核对四档结果表与手动重启提示）
  await request.post(`${MOCK}/__mock/regbuild`, { data: { mode: 'success', can_auto_restart: false } })
  await page.getByTestId('regbuild-retry').click()
  await expect(page.getByTestId('regbuild-books-table')).toBeVisible({ timeout: 10000 })
  await expect(page.getByTestId('regbuild-books-table')).toContainText('建筑设计防火规范')
  await expect(page.getByTestId('regbuild-manual-restart')).toContainText('请重启程序')
})

test('已有规范库时，设置页提供“补充或更新规范”入口', async ({ page, request }) => {
  await setupLocalKeys(request, page, false)
  await expect(page.getByTestId('regulations-status')).toContainText('本地生成')
  const toggle = page.getByTestId('settings-regbuild-toggle')
  await expect(toggle).toHaveText('补充或更新规范')
  await toggle.click()
  await expect(page.getByTestId('settings-regbuild-panel')).toBeVisible()
  await expect(page.getByTestId('settings-regbuild-panel')).toContainText('重跑会保留此前生成的其他规范')
  await expect(page.getByTestId('regbuild-pick-folder')).toBeVisible()
})

test('手机宽度下无库生成卡片、结果表与设置页均不溢出', async ({ page, request }) => {
  await page.setViewportSize({ width: 375, height: 812 })
  await setupLocalKeys(request, page, true)
  await request.post(`${MOCK}/__mock/regbuild`, { data: { mode: 'success', can_auto_restart: false } })
  await page.getByTestId('settings-regbuild-toggle').click()
  await expect(page.getByTestId('settings-regbuild-panel')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBeTruthy()

  await page.getByTestId('acc-back').click()
  const card = page.getByTestId('library-missing-card')
  await expect(card).toBeVisible()
  await page.getByTestId('regbuild-files-input').setInputFiles([
    pdfPayload('超长文件名测试_建筑设计防火规范_2018年版_终稿副本.pdf'),
    pdfPayload('旧版规范_跳过测试.pdf'),
  ])
  await page.getByTestId('regbuild-start').click()
  await expect(page.getByTestId('regbuild-books-table')).toBeVisible({ timeout: 10000 })
  expect(await card.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBeTruthy()
})
