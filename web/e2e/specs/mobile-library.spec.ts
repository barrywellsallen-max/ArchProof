// 手机端（390）：我的规范库入口在历史抽屉里；上传、列表、待确认、范围开关、来源标签都不横向溢出
import { expect, test } from '@playwright/test'
import { LIB_TEXTS, ask, fastPoll, imgLoaded, login, noHScroll, pdf, reset, seedLib } from '../helpers'

const CONFLICT_Q = '楼梯梯段净宽最小是多少（个人库）'

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

async function openLibraryFromDrawer(page: import('@playwright/test').Page) {
  await page.getByTestId('open-drawer').tap()
  const drawer = page.getByTestId('history-drawer')
  await expect(drawer.getByTestId('open-library')).toBeVisible()
  await drawer.getByTestId('open-library').tap()
  await expect(page.getByTestId('library-page')).toBeVisible()
  await expect(page.getByTestId('history-drawer')).toHaveCount(0)             // 抽屉自动收起
}

test('入口放进历史抽屉（没有文件也显示）；表头没有新增按钮；页面不横向溢出，上传校验同桌面端', async ({ page, request }) => {
  await login(page)
  await expect(page.getByTestId('topbar').locator('[data-testid*="library"]')).toHaveCount(0)
  await openLibraryFromDrawer(page)
  await expect(page.getByTestId('lib-empty')).toBeVisible()
  await noHScroll(page)
  await page.getByTestId('lib-file-input').setInputFiles({ name: '说明.docx', mimeType: 'application/octet-stream', buffer: Buffer.from('x') })
  await expect(page.getByTestId('lib-file-error')).toHaveText('只接受 PDF 文件')
  await page.getByTestId('lib-file-input').setInputFiles(pdf('手机上传.pdf'))
  await expect(page.getByTestId('lib-upload-btn')).toBeDisabled()
  await page.getByTestId('lib-agree').check()
  expect((await page.getByTestId('lib-upload-btn').boundingBox())!.height).toBeGreaterThanOrEqual(36)
  await page.getByTestId('lib-upload-btn').tap()
  await expect(page.getByTestId('lib-doc')).toHaveCount(1)
  const meta = page.getByTestId('lib-doc').locator('.lib-doc-meta')
  await expect(meta).toHaveCSS('font-size', '14px')
  expect(await meta.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await noHScroll(page)
  void request
})

test('手机端：列表 → 待确认详情（编号未识别时醒目提示）→ 填写编号 → 确认；整页不横向溢出', async ({ page, request }) => {
  await seedLib(request, [{ name: '无编号.pdf' }])
  await login(page)
  await openLibraryFromDrawer(page)
  const row = page.getByTestId('lib-doc').first()
  await expect(row.getByTestId('lib-need-code')).toHaveText(LIB_TEXTS.code_required)
  await row.getByTestId('lib-doc-view').tap()
  await expect(page.getByTestId('lib-code-required')).toBeVisible()
  await expect(page.getByTestId('lib-confirm')).toBeDisabled()
  await noHScroll(page)
  await page.getByTestId('lib-toc-toggle').tap()
  await expect(page.getByTestId('lib-toc')).toBeVisible()
  await noHScroll(page)
  await page.getByTestId('lib-code').fill('GB 59999-2020')
  await page.getByTestId('lib-save').tap()
  await expect(page.getByTestId('lib-status')).toHaveText('待确认')
  await page.getByTestId('lib-confirm').tap()
  await expect(page.getByTestId('lib-status')).toHaveText('可用')
  await page.getByTestId('lib-delete').tap()
  await expect(page.getByTestId('lib-delete-text')).toHaveText(LIB_TEXTS.delete_confirm)
  await noHScroll(page)
})

test('手机端：范围开关在输入框上方；冲突回答里个人库要点与引用弹层带标签、不溢出', async ({ page, request }) => {
  await seedLib(request, [{ name: '测试建筑设计规范.pdf', confirmed: true }])
  await login(page)
  const sw = page.getByTestId('scope-switch')
  await expect(sw).toBeVisible()
  const box = (await sw.boundingBox())!
  expect(box.x).toBeGreaterThanOrEqual(0)
  expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  await page.getByTestId('scope-personal').tap()
  await page.getByTestId('scope-all').tap()
  await ask(page, CONFLICT_Q)
  const a = page.getByTestId('assistant-msg').last()
  await expect(a.getByTestId('point')).toHaveCount(2)
  await expect(a.getByTestId('personal-note')).toHaveText(LIB_TEXTS.personal_note)
  await expect(a.getByTestId('ref-c1').getByTestId('tier-official')).toBeVisible()
  await expect(a.getByTestId('ref-c2').getByTestId('tier-tag')).toBeVisible()
  await noHScroll(page)
  await a.getByTestId('chip-c2').tap()
  const sheet = page.getByTestId('cite-sheet')
  await expect(sheet).toBeVisible()
  await expect(sheet.getByTestId('cite-card-c2')).toHaveAttribute('data-tier', 'personal')
  await expect(sheet.getByTestId('tier-tag')).toBeVisible()
  await noHScroll(page)
  await page.getByTestId('sheet-close').tap()
  // 条文直查的截图在手机上也能显示
  await ask(page, '查一下 GB 59999 第 2.1.2 条')
  await imgLoaded(page.getByTestId('clause-card').last().locator('img'))
  await noHScroll(page)
})

test('手机端：规范依据里的"PDF 第 N 页"不换行，放在条文编号下方，不被挤成一字一行', async ({ page, request }) => {
  await seedLib(request, [{ name: '测试建筑设计规范.pdf', confirmed: true }])
  await login(page)
  await ask(page, CONFLICT_Q)
  const a = page.getByTestId('assistant-msg').last()
  await expect(a.getByTestId('ref-c1')).toBeVisible()
  for (const id of ['ref-c1', 'ref-c2']) {
    const row = a.getByTestId(id)
    const pg = row.locator(':scope > .small')
    await expect(pg).toHaveText(/^PDF 第 [\d、]+ 页$/)
    const b = (await pg.boundingBox())!
    expect(b.height).toBeLessThan(24)                                        // 一行高度，没有被挤成竖排
    expect(b.width).toBeGreaterThan(50)
    const meta = (await row.locator('.meta').boundingBox())!
    expect(b.y).toBeGreaterThanOrEqual(meta.y + meta.height - 2)             // 在条文编号下方
  }
  await noHScroll(page)
})
