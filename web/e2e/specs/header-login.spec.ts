// 阶段 2：左栏取代表头与模块切换；以及“新标签页需要重新登录”
import { expect, test } from '@playwright/test'
import { PASSWORD, USER, ask, askAndWait, login, logout, newChat, reset } from '../helpers'

test.beforeEach(async ({ request }) => { await reset(request) })

test.describe('左栏（阶段 2 起没有表头与模块切换）', () => {
  test('左栏：品牌、新建窗口 / 新建项目 / 我的规范库、项目与未放入项目分组、左下角账号；没有表头与模块切换', async ({ page }) => {
    await login(page)
    const sb = page.getByTestId('sidebar')
    await expect(sb).toBeVisible()
    await expect(sb).toContainText('筑查')
    await expect(sb.locator('.brand-en')).toHaveText('ArchProof')
    await expect(page.getByTestId('topbar')).toHaveCount(0)
    for (const id of ['open-qa', 'open-drawing', 'open-standards-top']) await expect(page.getByTestId(id)).toHaveCount(0)
    await expect(page.getByTestId('new-chat')).toContainText('新建窗口')
    await expect(page.getByTestId('sb-new-project')).toContainText('新建项目')
    await expect(page.getByTestId('open-library')).toContainText('我的规范库')
    await expect(page.getByTestId('sb-projects-label')).toHaveText('项目')
    await expect(page.getByTestId('sb-loose-label')).toHaveText('未放入项目')
    await expect(page.getByTestId('open-account')).toContainText(USER)
    await expect(page.getByTestId('open-account')).toContainText('个人中心')
    await expect(page.getByTestId('new-chat')).toHaveAttribute('aria-current', 'page')      // 新窗口时高亮
    // 左栏在最左，中间区域在它右边
    const x = async (id: string) => (await page.getByTestId(id).boundingBox())!.x
    expect(await x('sidebar')).toBeLessThan(await x('new-window'))

    // 390 宽度：抽屉里的品牌行单行显示，收起按钮不换行、不挤出抽屉
    await page.setViewportSize({ width: 390, height: 844 })
    await page.getByTestId('open-drawer').click()
    const drawer = page.getByTestId('history-drawer')
    await expect(drawer).toBeVisible()
    const brand = drawer.locator('.sb-brand')
    await expect(brand).toContainText('筑查')
    await expect(brand.locator('.brand-en')).toHaveText('ArchProof')
    const brandBox = (await brand.boundingBox())!
    const closeBox = (await drawer.getByTestId('drawer-close').boundingBox())!
    const lineHeight = await brand.evaluate(el => parseFloat(getComputedStyle(el).lineHeight))
    expect(brandBox.height).toBeLessThanOrEqual(lineHeight + 1)
    expect(brandBox.x + brandBox.width).toBeLessThanOrEqual(closeBox.x + 0.5)
    expect(await drawer.locator('.sb-head').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
  })

  test('点“新建窗口”回到 #/（空白新窗口）', async ({ page }) => {
    await login(page)
    await askAndWait(page, '电梯有什么要求')
    await page.evaluate(() => { location.hash = '#/drawing' })
    await expect(page.getByTestId('drawing-upload')).toBeVisible()
    await page.getByTestId('new-chat').click()
    await expect(page.getByTestId('empty-hello')).toBeVisible()
    expect(await page.evaluate(() => location.hash)).toBe('#/')
    await askAndWait(page, '楼梯呢')
    await expect(page.getByTestId('user-msg')).toHaveText('楼梯呢')
  })

  test('左栏收起后，窄条里仍有新建窗口，可再展开；收起状态刷新后保持', async ({ page }) => {
    await login(page)
    await askAndWait(page, '电梯有什么要求')
    await page.getByTestId('collapse-sidebar').click()
    await expect(page.getByTestId('sidebar-rail')).toBeVisible()
    await expect(page.getByTestId('sidebar')).toHaveCount(0)
    await page.getByTestId('new-chat-rail').click()
    await expect(page.getByTestId('empty-hello')).toBeVisible()
    await page.reload()
    await expect(page.getByTestId('sidebar-rail')).toBeVisible()
    await page.getByTestId('expand-sidebar').click()
    await expect(page.getByTestId('sidebar')).toBeVisible()
  })

  test('新建窗口：左栏的按钮仍可用（helper 走这个按钮）', async ({ page }) => {
    await login(page)
    await ask(page, '电梯有什么要求')
    await expect(page.getByTestId('qa-answer')).toBeVisible()
    await newChat(page)
  })
})

test.describe('每次进入都要输入邀请码', () => {
  test('新打开的标签页先显示邀请码页面（旧凭证作废）；同一标签页内刷新、再次访问不用重输', async ({ page, context }) => {
    await login(page)
    await expect(page.getByTestId('chat-page')).toBeVisible()
    await page.reload()                                                             // 同一标签页刷新：直接进入
    await expect(page.getByTestId('chat-page')).toBeVisible()
    await expect(page.getByTestId('login-form')).toHaveCount(0)
    await page.goto('/')                                                            // 同一标签页再次访问：同样直接进入
    await expect(page.getByTestId('chat-page')).toBeVisible()

    const tab2 = await context.newPage()                                            // 新标签页（Cookie 还在，但没有本标签页的登录标记）
    await tab2.goto('/')
    await expect(tab2.getByTestId('login-form')).toBeVisible()
    await expect(tab2.getByTestId('login-form')).not.toContainText('ArchProof')     // 登录 / 注册页不加英文名
    await expect(tab2.getByTestId('chat-page')).toHaveCount(0)
    expect((await tab2.request.get('/api/me')).status()).toBe(401)                  // 旧凭证已作废
    await tab2.getByTestId('username-input').fill(USER)
    await tab2.getByTestId('password-input').fill(PASSWORD)
    await tab2.getByTestId('login-submit').click()
    await expect(tab2.getByTestId('chat-page')).toBeVisible()
    await tab2.reload()
    await expect(tab2.getByTestId('chat-page')).toBeVisible()                       // 登录后本标签页刷新不用重输
  })

  test('新的浏览器上下文（关闭重开 / 重启浏览器）一律先登录', async ({ browser, baseURL }) => {
    const ctx = await browser.newContext({ baseURL })
    const p = await ctx.newPage()
    await p.goto('/')
    await expect(p.getByTestId('login-form')).toBeVisible()
    await p.getByTestId('username-input').fill(USER)
    await p.getByTestId('password-input').fill(PASSWORD)
    await p.getByTestId('login-submit').click()
    await expect(p.getByTestId('chat-page')).toBeVisible()
    await ctx.close()
    const ctx2 = await browser.newContext({ baseURL })                              // 重开
    const p2 = await ctx2.newPage()
    await p2.goto('/')
    await expect(p2.getByTestId('login-form')).toBeVisible()
    await ctx2.close()
  })

  test('退出后刷新仍是登录页；sessionStorage 读写失败时按“没有标记”处理（刷新后需要重输）', async ({ page }) => {
    await login(page)
    await logout(page)
    await expect(page.getByTestId('login-form')).toBeVisible()
    await page.reload()
    await expect(page.getByTestId('login-form')).toBeVisible()

    await page.addInitScript(() => {
      Object.defineProperty(window, 'sessionStorage', { get() { throw new Error('blocked') } })
    })
    await page.reload()
    await page.getByTestId('username-input').fill(USER)
    await page.getByTestId('password-input').fill(PASSWORD)
    await page.getByTestId('login-submit').click()
    await expect(page.getByTestId('chat-page')).toBeVisible()                       // 登录本身不受影响
    await page.reload()
    await expect(page.getByTestId('login-form')).toBeVisible()                      // 没有标记：刷新后需要重输
  })
})
