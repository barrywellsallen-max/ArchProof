import { test, expect } from '@playwright/test'
import { login, reset, seedDrawing } from '../helpers'

test.beforeEach(async ({ request }) => { await reset(request) })
test('八组外观的图上类别填色与功能分区色块保持宣纸日间值', async ({ page, request }) => {
  const task = await seedDrawing(request, { name: '类别填色.dwg', status: 'done' })
  await login(page)
  const keys = ['bed','liv','din','kit','bath','bal','stair','elev','ante','corr','hall','store','cloak','shaft','yard','other','none']
  let baseline: Record<string, { cat: string; color: string }> = {}
  for (const palette of ['xuanzhi','qingzhuan','tonglv','zitan']) for (const mode of ['light','dark']) {
    await page.request.put('/api/me/appearance', { data: { palette, mode } })
    await page.goto(`/#/drawing/${task}`)
    await page.reload()
    await expect(page.locator('.pc-overlay .pc-room.cat').first()).toBeVisible()
    await expect(page.locator('.cat-sw').first()).toBeVisible()
    const values = await page.evaluate(keys => {
      const overlay = document.querySelector('.pc-overlay')!
      const card = document.querySelector('[data-testid="result-card"]')!
      // 补齐样本没有的类别，同时核对真实房间和真实图例，避免只测到卧室等少数类别。
      for (const key of keys) {
        const room = document.createElementNS('http://www.w3.org/2000/svg', 'polygon')
        room.setAttribute('class', `pc-room cat catc-${key}`)
        overlay.append(room)
        const swatch = document.createElement('span')
        swatch.className = `cat-sw catc-${key}`
        swatch.hidden = true
        card.append(swatch)
      }
      return [...document.querySelectorAll('.pc-overlay [class*="catc-"], .cat-sw')].map(el => {
        const key = [...el.classList].find(c => c.startsWith('catc-'))!.slice(5)
        const style = getComputedStyle(el)
        return { key, area: el.matches('.cat-sw') ? 'legend' : 'drawing', cat: style.getPropertyValue('--cat').trim(), color: el.matches('.cat-sw') ? style.backgroundColor : style.fill }
      })
    }, keys)
    if (palette === 'xuanzhi' && mode === 'light') {
      for (const value of values) baseline[`${value.area}:${value.key}`] = { cat: value.cat, color: value.color }
      // 生产构建可将常量 color-mix 折叠成十六进制；比较浏览器实际值，不能假定源码序列化形式。
      expect(Object.keys(baseline)).toHaveLength(keys.length * 2)
    }
    for (const value of values) expect({ cat: value.cat, color: value.color }, `${palette}/${mode} ${value.area}:${value.key}`).toEqual(baseline[`${value.area}:${value.key}`])
  }
})
test('外观即时切换，刷新与重新登录保持，系统实时跟随', async ({ page }) => {
  await login(page)
  await page.goto('/#/account')
  await page.getByTestId('acc-tab-appearance').click()
  const root = page.locator('html')
  await expect(root).not.toHaveAttribute('data-palette')
  await expect(root).not.toHaveAttribute('data-scheme')
  for (const [name, palette] of [['青砖','qingzhuan'],['铜绿','tonglv'],['紫檀','zitan']]) {
    await page.getByRole('button', { name: new RegExp('^' + name) }).click()
    await expect(root).toHaveAttribute('data-palette', palette)
  }
  await page.getByRole('button', { name: '夜间', exact: true }).click()
  await expect(root).toHaveAttribute('data-scheme', 'dark')
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('jz-appearance')!).mode)).toBe('dark')
  await page.reload()
  await expect(page.getByTestId('account-page')).toBeVisible()
  await expect(root).toHaveAttribute('data-scheme', 'dark')
  await page.getByTestId('logout').click()
  await expect(root).toHaveAttribute('data-scheme', 'dark')
  await login(page)
  await expect(root).toHaveAttribute('data-palette', 'zitan')
  await page.goto('/#/account')
  await page.getByTestId('acc-tab-appearance').click()
  await page.getByRole('button', { name: '跟随系统', exact: true }).click()
  await page.emulateMedia({ colorScheme: 'light' })
  await expect(root).toHaveAttribute('data-scheme', 'light')
  await page.emulateMedia({ colorScheme: 'dark' })
  await expect(root).toHaveAttribute('data-scheme', 'dark')
  await page.getByRole('button', { name: /^宣纸/ }).click()
  await page.getByRole('button', { name: '日间', exact: true }).click()
  await expect(root).not.toHaveAttribute('data-palette')
  await expect(root).not.toHaveAttribute('data-scheme')
  // 先等前面的保存完成，再模拟慢请求；退出后排队的选择不能落到下次登录。
  await expect.poll(async () => (await (await page.request.get('/api/me')).json()).appearance).toEqual({palette:'xuanzhi',mode:'light'})
  let release: (() => void) | undefined
  let calls = 0
  await page.route('**/api/me/appearance', async route => {
    calls++
    await new Promise<void>(resolve => { release = resolve })
    await route.fulfill({status:200,contentType:'application/json',body:'{}'})
  })
  await page.getByRole('button', { name: /^青砖/ }).click()
  await page.getByRole('button', { name: /^铜绿/ }).click()
  await expect.poll(() => calls).toBe(1)
  await page.getByTestId('acc-tab-account').click()
  await page.getByTestId('logout').click()
  await page.getByTestId('username-input').fill('lin_arch')
  await page.getByTestId('password-input').fill('lin-arch-2026')
  await page.getByTestId('login-submit').click()
  await expect(page.getByTestId('chat-page')).toBeVisible()
  release!()
  await page.waitForTimeout(250)
  expect(calls).toBe(1)
})

test('本地设置外观与保存失败提示', async ({ page, request }) => {
  await reset(request, { local: true })
  await page.goto('/')
  await page.getByTestId('acc-tab-appearance').click()
  await page.route('**/api/me/appearance', r => r.fulfill({ status: 500, body: '{}' }))
  await page.getByRole('button', { name: /^铜绿/ }).click()
  await page.getByRole('button', { name: '夜间', exact: true }).click()
  await expect(page.locator('html')).toHaveAttribute('data-palette', 'tonglv')
  await expect(page.getByRole('alert')).toHaveText('外观没有保存成功，下次登录可能恢复原样')
})

test('后台忽略缓存外观', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('jz-appearance', JSON.stringify({palette:'zitan',mode:'dark'})))
  await page.goto('/admin')
  await expect(page.locator('html')).not.toHaveAttribute('data-palette')
  await expect(page.locator('html')).not.toHaveAttribute('data-scheme')
})
