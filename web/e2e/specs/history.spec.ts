// 左栏里的窗口列表（原历史对话，验收整改 8；阶段 2 起在左栏）：列表、切换、恢复、删除、早期记录、他人会话
import { expect, test } from '@playwright/test'
import { MOCK, ask, askAndWait, login, reset, newChat, openHistory } from '../helpers'

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await login(page)
})

const items = (page: import('@playwright/test').Page) => page.getByTestId('history-item')

test('新建窗口后，原窗口出现在左栏中；切回旧对话，引用与废止提示、反馈状态都正常恢复', async ({ page }) => {
  await expect(page.getByTestId('sidebar')).toBeVisible()      // 桌面端默认展开
  await expect(page.getByTestId('history-empty')).toBeVisible()
  await ask(page, '汽车库和民用建筑的防火间距是多少')
  await expect(page.getByTestId('dep-box')).toBeVisible()
  await page.getByTestId('assistant-msg').last().getByTestId('fb-up').click()
  await expect(items(page)).toHaveCount(1)
  await expect(items(page).first()).toContainText('汽车库和民用建筑的防火间距是多少')
  await expect(items(page).first()).toHaveAttribute('aria-current', 'true')            // 当前对话高亮

  await newChat(page)
  await expect(page.getByTestId('empty-hello')).toBeVisible()
  await expect(items(page)).toHaveCount(1)                           // 新建后原对话仍在列表里，并且不再是当前
  await expect(items(page).first()).not.toHaveAttribute('aria-current', 'true')
  await ask(page, '我在做一个18层住宅')
  await expect(items(page)).toHaveCount(2)
  await expect(items(page).first()).toContainText('我在做一个18层住宅')         // 最近更新的在最前
  await expect(page.getByTestId('proj-层数')).toContainText('18')

  // 切回旧对话
  await openHistory(page, items(page).nth(1))
  await expect(page.getByTestId('user-msg')).toHaveText('汽车库和民用建筑的防火间距是多少')
  await expect(items(page).nth(1)).toHaveAttribute('aria-current', 'true')
  const a = page.getByTestId('assistant-msg').last()
  await expect(a.getByTestId('dep-box')).toContainText('已废止 3 条')
  await expect(a.getByTestId('abolished-thumb').first()).toBeVisible()
  await expect(a.getByTestId('fb-up')).toHaveAttribute('aria-pressed', 'true')         // 反馈状态也恢复
  await expect(page.getByTestId('proj-层数')).toContainText('—')                         // 项目信息跟着会话走
  // 点引用编号：右侧面板定位原文
  await a.getByTestId('chip-c2').click()
  await expect(page.getByTestId('cite-card-c2')).toHaveAttribute('data-active', '1')
  await expect(page.getByTestId('cite-card-c2').getByTestId('quote')).toContainText('防火间距可适当减少')
  await expect(page.getByTestId('cite-card-c2').getByTestId('abolished-figure')).toBeVisible()
  // 在旧对话里继续提问，回答接在后面
  await ask(page, '楼梯呢')
  await expect(page.getByTestId('user-msg')).toHaveCount(2)
  await expect(items(page).first()).toContainText('汽车库和民用建筑的防火间距是多少')
})

test('刷新页面：进入空白新对话，上次的对话在历史里，点进去才从服务器读取', async ({ page }) => {
  await askAndWait(page, '电梯有什么要求')
  await askAndWait(page, '楼梯呢')
  await page.reload()
  await expect(page.getByTestId('empty-hello')).toBeVisible()
  await expect(page.getByTestId('user-msg')).toHaveCount(0)
  await expect(items(page)).toHaveCount(1)
  await expect(items(page).first()).not.toHaveAttribute('aria-current', 'true')
  await openHistory(page, items(page).first())
  await expect(page.getByTestId('user-msg')).toHaveCount(2)
  await expect(page.getByTestId('qa-answer')).toHaveCount(2)
  expect(Object.keys(await page.evaluate(() => ({ ...localStorage })))).toEqual(['jz-appearance']) // 只允许外观缓存
})

test('删除窗口：右键 → 删除窗口，需要确认；删除当前窗口后回到空白新窗口', async ({ page }) => {
  await askAndWait(page, '电梯有什么要求')
  await newChat(page)
  await askAndWait(page, '我在做一个18层住宅')
  await expect(items(page)).toHaveCount(2)
  const old = items(page).nth(1)
  await old.click({ button: 'right' })
  await expect(page.getByTestId('ctx-menu')).toBeVisible()
  await page.getByTestId('ctx-delete-window').click()
  await expect(page.getByTestId('delete-window-dialog')).toContainText('删除窗口')
  await expect(page.getByTestId('dw-text')).toContainText('窗口里的对话将被删除')
  await page.getByTestId('dw-cancel').click()                       // 取消：什么都不发生
  await expect(items(page)).toHaveCount(2)
  await old.click({ button: 'right' })
  await page.getByTestId('ctx-delete-window').click()
  await page.getByTestId('dw-confirm').click()
  await expect(items(page)).toHaveCount(1)
  await expect(page.getByTestId('user-msg')).toHaveText('我在做一个18层住宅')       // 删的不是当前窗口：当前窗口不受影响
  // 删除当前窗口
  const cur = items(page).first()
  await cur.click({ button: 'right' })
  await page.getByTestId('ctx-delete-window').click()
  await page.getByTestId('dw-confirm').click()
  await expect(items(page)).toHaveCount(0)
  await expect(page.getByTestId('empty-hello')).toBeVisible()
  await expect(page.getByTestId('history-empty')).toBeVisible()
  await page.reload()
  await expect(items(page)).toHaveCount(0)                          // 刷新后仍是空的
})

test('他人会话返回 403；刷新后总是空白的新对话', async ({ page }) => {
  const r = await page.request.get('/api/session/others-session/turns')
  expect(r.status()).toBe(403)
  expect((await r.json()).code).toBe('forbidden_session')
  expect((await page.request.delete('/api/session/others-session')).status()).toBe(403)
  await page.reload()
  await expect(page.getByTestId('empty-hello')).toBeVisible()
  expect((await page.request.get('/api/session/never-existed/turns')).status()).toBe(404)
})

test('早期记录（没有完整结果）按纯文本显示，并标注"早期记录，仅显示文字"', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/seed`, { data: { sessions: [{ id: 'legacy-1', turns: [{
    turn_id: 5, turn_index: 0, created_at: 1760000000, user_message: '旧版本里问的问题', answer: '【简要回答】\n\n1. 早期回答的文字。 [c1]',
    answer_mode: 'FULL', result: null, legacy: true, feedback: null }] }] } })
  await page.reload()
  await expect(items(page)).toHaveCount(1)
  await openHistory(page, items(page).first())
  const legacy = page.getByTestId('legacy-msg')
  await expect(legacy).toContainText('早期记录，仅显示文字')
  await expect(legacy).toContainText('早期回答的文字')
  await expect(page.getByTestId('qa-answer')).toHaveCount(0)
})

test('左栏可以收起和展开；窗口较窄时默认收起', async ({ page }) => {
  await page.getByTestId('collapse-sidebar').click()
  await expect(page.getByTestId('sidebar')).toHaveCount(0)
  await expect(page.getByTestId('sidebar-rail')).toBeVisible()
  await page.getByTestId('expand-sidebar').click()
  await expect(page.getByTestId('sidebar')).toBeVisible()
  expect((await page.getByTestId('sidebar').boundingBox())!.width).toBeGreaterThanOrEqual(255)
  expect((await page.getByTestId('sidebar').boundingBox())!.width).toBeLessThanOrEqual(275)
  // 前端打磨 11/08：收起状态记在本机，刷新后保持（窄窗口也保持用户的选择）
  await page.setViewportSize({ width: 1100, height: 800 })
  await page.reload()
  await expect(page.getByTestId('sidebar')).toBeVisible()
  // 没记过时：窗口较窄默认收起
  await page.evaluate(() => localStorage.removeItem('jz.sbOpen'))
  await page.reload()
  await expect(page.getByTestId('sidebar-rail')).toBeVisible()
  await expect(page.getByTestId('sidebar')).toHaveCount(0)
})

test('每次提问后的窗口标题取第一条用户消息的前 30 字', async ({ page }) => {
  const long = '这是一个很长很长的问题用来测试标题只取前三十个字的规则是否生效并且不会把整句话都放进去'
  await ask(page, long)
  await expect(items(page).first().getByTestId('win-title')).toHaveText(long.slice(0, 30))
})
