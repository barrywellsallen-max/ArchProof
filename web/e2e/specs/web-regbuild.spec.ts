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

test('无规范库 → 选文件夹 → 识别表与进度 → 完成与重启 → 刷新后可问答', async ({ page, request }) => {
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
