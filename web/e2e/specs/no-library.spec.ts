import { test, expect } from '@playwright/test'
import { reset, seedLib, login, MOCK } from '../helpers'

const command = '.venv/bin/python -m retrieval.regbuild --pdf "<你的规范PDF文件夹>" --out data/regulations'

test.beforeEach(async ({ request, page }) => {
  await reset(request, { local: true })
  await request.post(`${MOCK}/__mock/config`, { data: { regulations: {
    source: '未生成', books_total: 0, books_ready: 0, missing: [], missing_names: [], grades: {},
  } } })
  await page.route('**/api/health', async route => {
    const response = await route.fetch()
    const data = await response.json()
    if (data.regulations?.source === '未生成') data.library_build_command = command
    await route.fulfill({ response, json: data })
  })
})

test('有库且有可用个人文件时，项目首页不增加检索范围', async ({ page, request }) => {
  await reset(request)
  await seedLib(request, [{ name: '测试建筑设计规范.pdf', confirmed: true }])
  await request.post(`${MOCK}/__mock/project`, { data: { projects: [{ id: 'pa', name: '测试项目' }] } })
  await login(page)
  await expect(page.getByTestId('scope-switch')).toBeVisible()
  await page.getByTestId('sb-project').getByTestId('sb-project-title').click()
  await expect(page.getByTestId('project-col')).toBeVisible()
  await expect(page.getByTestId('scope-switch')).toHaveCount(0)
})

test('无库但个人文件可用时允许输入，切仅官方后禁用', async ({ page, request }) => {
  await seedLib(request, [{ name: '测试建筑设计规范.pdf', confirmed: true }])
  await page.goto('/')
  for (const name of ['DeepSeek', '智谱']) await page.getByLabel(`${name} API Key`, { exact: true }).fill('sk-test-0000')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await page.getByTestId('acc-back').click()
  await expect(page.getByTestId('scope-all')).toBeVisible()
  await page.getByTestId('scope-all').click()
  await expect(page.getByTestId('input')).toBeEnabled()
  await page.getByTestId('input').fill('个人规范问题')
  await expect(page.getByTestId('send')).toBeEnabled()
  await page.getByTestId('scope-official').click()
  await expect(page.getByTestId('input')).toBeDisabled()
  await page.getByTestId('scope-personal').click()
  await expect(page.getByTestId('input')).toBeEnabled()
})

test('无库设置显示未生成，新窗口禁用问答，保留图纸上传', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('regulations-status')).toContainText('未生成')
  await page.getByTestId('acc-back').click()
  await expect(page.getByTestId('library-missing-card')).toBeVisible()
  await expect(page.getByTestId('input')).toBeDisabled()
  await expect(page.getByTestId('send')).toBeDisabled()
  await expect(page.getByTestId('nw-attach')).toBeEnabled()
  await expect(page.getByTestId('regbuild-pick-folder')).toBeVisible()
  await page.getByTestId('regbuild-cli').locator('summary').click()
  await expect(page.getByRole('button', { name: '复制生成命令' })).toBeVisible()
  await expect(page.getByTestId('library-missing-card').locator('pre')).toHaveText(command)
  await expect(page.getByTestId('library-missing-card')).toContainText('把下面的目录换成你自己的 PDF 文件夹')
})

test('Docker 无库时只指向说明文档，不显示主机生成命令', async ({ page }) => {
  await page.route('**/api/health', async route => {
    const response = await route.fetch()
    const data = await response.json()
    data.library_build_command = ''
    await route.fulfill({ response, json: data })
  })
  await page.goto('/')
  await page.getByTestId('acc-back').click()
  await page.getByTestId('regbuild-cli').locator('summary').click()
  await expect(page.getByTestId('library-missing-card')).toContainText('详见 regulations/README.md')
  await expect(page.getByTestId('library-missing-card').locator('pre')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '复制生成命令' })).toHaveCount(0)
})

for (const palette of ['xuanzhi', 'qingzhuan', 'tonglv', 'zitan']) {
  test(`无库说明在${palette}明暗下可读且无溢出`, async ({ page }) => {
    await page.goto('/')
    await page.getByTestId('acc-back').click()
    for (const mode of ['light', 'dark']) {
      await page.evaluate(({ palette, mode }) => {
        document.documentElement.dataset.palette = palette
        document.documentElement.dataset.scheme = mode
      }, { palette, mode })
      const card = page.getByTestId('library-missing-card')
      await expect(card).toBeVisible()
      expect(await card.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy()
    }
  })
}
