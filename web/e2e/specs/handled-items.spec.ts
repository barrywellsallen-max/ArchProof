// ：问题清单“已处理”的条目从图上收起——前端 e2e 验收。
// 覆盖：
// 1. √ / × / 单独备注后条目移入底部“已处理”组（默认收起）、画布该框消失、图例数字减少、顶部结论计数不变、轻提示出现；
// 2. 点已处理条目临时显示灰色虚线框定位，离开后消失；撤销（再点已选图标或清空备注）回到原分组、框恢复；保存失败报错且不移动；
// 3. 合成框部分处理后“共 N 处”变少、剩 1 处退为单框、全部处理后消失，撤销后恢复；
// 4. 我的规则组同样处理（移入“已处理”、保留标签与原档位颜色、画布框消失、临时定位、撤销恢复）；
// 5. 共享项目里成员看到的处理状态与画布一致。
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { MOCK, fastPoll, login, mockConfig, reset, seedDrawing, toIssues } from '../helpers'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const SHOT_DIR = path.resolve(HERE, '../../../eval/results/ui_screens_已处理收起_20261205')
const POP_SHOT_DIR = path.resolve(HERE, '../../../eval/results/ui_screens_浮窗已处理_20261205')
const TAKE_SHOTS = process.env.E2E_HANDLED_SHOTS === '1'
const TAKE_POP_SHOTS = process.env.E2E_POPOVER_SHOTS === '1'

async function maybeShot(page: Page, name: string) {
  if (!TAKE_SHOTS) return
  fs.mkdirSync(SHOT_DIR, { recursive: true })
  await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: false })
}

async function maybePopShot(page: Page, name: string) {
  if (!TAKE_POP_SHOTS) return
  fs.mkdirSync(POP_SHOT_DIR, { recursive: true })
  await page.screenshot({ path: path.join(POP_SHOT_DIR, `${name}.png`), fullPage: false })
}

const post = (request: APIRequestContext, p: string, data: unknown) => request.post(`${MOCK}${p}`, { data })

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

test('√ / × / 单独备注后移入已处理、画布框消失、图例减少、轻提示、临时定位、撤销恢复与保存失败不移动', async ({ page, request }) => {
  const id = await seedDrawing(request, { name: '已处理收起.dwg', status: 'done' })
  await login(page)
  await page.goto(`/#/drawing/${id}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await expect(page.getByTestId('canvas-tile').first()).toBeVisible()
  await toIssues(page)

  // 初始无反馈：没有“已处理”分组
  await expect(page.getByTestId('list-group-handled')).toHaveCount(0)
  await page.getByTestId('list-group-toggle-需核对').click()
  await maybeShot(page, '01_处理前_画布与问题清单')

  // 记录顶部三档结论数与画布图例未处理数
  const headlineBefore = (await page.getByTestId('issue-headline').textContent())!
  const chipCheckBefore = Number((await page.getByTestId('anno-show-需核对').innerText()).match(/\d+/)?.[0] ?? '0')
  expect(chipCheckBefore).toBeGreaterThanOrEqual(3)

  // 挑三条在画布上有批注框的“需核对”单处条目，分别测 √、×、单独备注
  const singleCodes = await page.locator('[data-testid="list-group-需核对"] [data-testid="list-item"][data-count="1"]').evaluateAll(els => els.map(e => e.getAttribute('data-code')!))
  const markCodes = new Set(await page.locator('[data-testid="anno-mark"]').evaluateAll(els => els.map(e => e.getAttribute('data-code')!)))
  const placedCodes = singleCodes.filter(c => markCodes.has(c))
  expect(placedCodes.length).toBeGreaterThanOrEqual(3)
  const [codeResolved, codeDisagree, codeNoted] = placedCodes

  // 1) 点 √ → 轻提示出现、画布框消失、图例数减 1、条目移入“已处理”（默认收起）、顶部结论数不变
  const item1 = page.locator(`[data-testid="list-item"][data-code="${codeResolved}"]`)
  await item1.locator('.il-main').click()
  await page.keyboard.press('Escape')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeResolved}"]`)).toHaveCount(1)
  await item1.getByTestId('fb-resolved').click()

  await expect(page.getByTestId('handled-toast')).toHaveText('已处理，图上不再圈出（可在「已处理」里撤销）')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeResolved}"]`)).toHaveCount(0)
  await expect(page.locator(`[data-testid="list-item"][data-code="${codeResolved}"]`)).toHaveCount(0)
  await expect(page.getByTestId('anno-show-需核对')).toContainText(String(chipCheckBefore - 1))
  await expect(page.getByTestId('issue-headline')).toHaveText(headlineBefore)
  await expect(page.getByTestId('fb-counts')).toContainText('已处理 1/')
  await expect(page.getByTestId('list-group-handled')).toBeVisible()
  await expect(page.getByTestId('list-group-toggle-handled')).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')

  // 2) 点 × → 同样移入“已处理”、画布框消失
  const item2 = page.locator(`[data-testid="list-item"][data-code="${codeDisagree}"]`)
  await item2.locator('.il-main').click()
  await page.keyboard.press('Escape')
  await item2.getByTestId('fb-disagree').click()
  if (await item2.getByTestId('waive-only').isVisible()) await item2.getByTestId('waive-only').click()
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeDisagree}"]`)).toHaveCount(0)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('2 条')
  await expect(page.getByTestId('anno-show-需核对')).toContainText(String(chipCheckBefore - 2))

  // 3) 单独填写备注并保存（不点 √ / ×）→ 存 noted、移入“已处理”、画布框消失、计数 +1
  const item3 = page.locator(`[data-testid="list-item"][data-code="${codeNoted}"]`)
  await item3.locator('.il-main').click()
  await page.keyboard.press('Escape')
  await item3.getByTestId('fb-comment').click()
  await item3.getByTestId('fb-note').fill('现场已核对尺寸')
  const notedReq = page.waitForRequest(r => r.url().includes('/feedback') && r.method() === 'POST')
  await item3.getByTestId('fb-note-save').click()
  expect((await notedReq).postDataJSON()).toMatchObject({ value: 'noted', note: '现场已核对尺寸' })

  await expect(page.getByTestId('handled-toast')).toHaveText('已处理，图上不再圈出（可在「已处理」里撤销）')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeNoted}"]`)).toHaveCount(0)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('3 条')
  await expect(page.getByTestId('fb-counts')).toContainText('已处理 3/')
  await expect(page.getByTestId('anno-show-需核对')).toContainText(String(chipCheckBefore - 3))
  await maybeShot(page, '02_处理后_画布框收起与图例减少')

  // 4) 展开“已处理”一组：三条都保留原档位颜色与 √ / × / 备注标记；点击一条临时显示灰色虚线框定位，离开后消失
  await page.getByTestId('list-group-toggle-handled').click()
  await expect(page.getByTestId('handled-item')).toHaveCount(3)
  const h1 = page.locator(`[data-testid="handled-item"][data-code="${codeResolved}"]`)
  const h2 = page.locator(`[data-testid="handled-item"][data-code="${codeDisagree}"]`)
  const h3 = page.locator(`[data-testid="handled-item"][data-code="${codeNoted}"]`)
  await expect(h1.getByTestId('handled-badge')).toHaveAttribute('data-value', 'resolved')
  await expect(h2.getByTestId('handled-badge')).toHaveAttribute('data-value', 'disagree')
  await expect(h3.getByTestId('handled-badge')).toHaveAttribute('data-value', 'noted')
  await expect(h1.getByTestId('handled-dot')).toHaveClass(/check/)

  // 点击已处理条目 → 临时显示灰色虚线框，不显示普通实线框
  await h3.locator('.il-main').click()
  await expect(page.getByTestId('anno-temp-frame')).toBeVisible()
  await expect(page.getByTestId('anno-temp-frame')).toHaveAttribute('stroke-dasharray', '6 4')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeNoted}"]`)).toHaveCount(0)
  await expect(h3.getByTestId('fb-note-preview')).toContainText('现场已核对尺寸')
  await maybeShot(page, '03_已处理组展开与临时灰色虚线定位')

  // 按 Esc 离开 → 灰色虚线框消失
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)

  // 5) 在“已处理”里撤销 √（再点一次 √）→ 回到原分组、画布框恢复、图例数 +1
  await h1.locator('.il-main').click()
  await page.keyboard.press('Escape')
  await h1.getByTestId('fb-resolved').click()
  await expect(page.locator(`[data-testid="list-item"][data-code="${codeResolved}"]`)).toBeVisible()
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeResolved}"]`)).toHaveCount(1)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('2 条')

  // 6) 在“已处理”里清空备注撤销 noted → 发送 unresolved、回到原分组、画布框恢复
  await h3.getByTestId('fb-comment').click()
  await h3.getByTestId('fb-note').fill('')
  const undoNoteReq = page.waitForRequest(r => r.url().includes('/feedback') && r.method() === 'POST')
  await h3.getByTestId('fb-note-save').click()
  expect((await undoNoteReq).postDataJSON()).toMatchObject({ value: 'unresolved', note: '' })
  await expect(page.locator(`[data-testid="list-item"][data-code="${codeNoted}"]`)).toBeVisible()
  // 先缩回适合窗口，确保不同页上的批注框都在视口内可检查
  await page.getByTestId('canvas-fit').click()
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeNoted}"]`)).toHaveCount(1)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')
  await expect(page.getByTestId('anno-show-需核对')).toContainText(String(chipCheckBefore - 1))

  // 7) 保存失败时报错、条目不移动、画布框仍在
  await mockConfig(request, { feedbackFail: true })
  const back1 = page.locator(`[data-testid="list-item"][data-code="${codeResolved}"]`)
  await back1.getByTestId('fb-resolved').click()
  await expect(back1.getByTestId('fb-error')).toBeVisible()
  await expect(back1).toBeVisible()
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${codeResolved}"]`)).toHaveCount(1)
})

test('合成框部分处理后“共 N 处”变少、剩 1 处退为单框、全部处理后消失，撤销后恢复', async ({ page, request }) => {
  await mockConfig(request, { merge: true })
  const id = await seedDrawing(request, { name: '合成收起.dwg', status: 'done' })
  await login(page)
  await page.goto(`/#/drawing/${id}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)

  const merged = page.locator('[data-testid="anno-mark"][data-count]').first()
  await expect(merged).toBeAttached()
  const pageEl = merged.locator('xpath=ancestor::*[@data-testid="anno-page"]')
  const pageId = (await pageEl.getAttribute('data-page'))!
  const scope = page.locator(`[data-testid="anno-page"][data-page="${pageId}"]`)
  const groupCode = (await merged.getAttribute('data-code'))!
  const total = Number(await merged.getAttribute('data-count'))
  expect(total).toBeGreaterThanOrEqual(2)
  const sameCodeMarksBefore = await scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`).count()

  // 打开合成框浮窗读取所有成员编号
  await merged.locator('[data-testid="anno-frame"]').dispatchEvent('click')
  const pop = page.getByTestId('anno-pop')
  await expect(pop.getByTestId('pop-count')).toHaveText(`共 ${total} 处`)
  const memberCodes = await pop.getByTestId('pop-member').evaluateAll(els => els.map(e => e.getAttribute('data-code')!))
  expect(memberCodes.length).toBe(total)

  // 逐个处理成员，观察合成框“共 N 处”递减直到全部消失
  for (let i = 0; i < memberCodes.length; i++) {
    const c = memberCodes[i]
    const remain = memberCodes.length - i - 1
    if (i === 0) {
      await pop.locator(`[data-testid="pop-member"][data-code="${c}"]`).click()
      await pop.getByTestId('fb-resolved').click()
      await page.keyboard.press('Escape')
    } else {
      // 从画布重新点剩余的合成框（或最后剩 1 处时的单框）
      if (remain >= 1) {
        const curMark = scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`).first()
        await curMark.locator('[data-testid="anno-frame"]').dispatchEvent('click')
        await pop.locator(`[data-testid="pop-member"][data-code="${c}"]`).click()
        await pop.getByTestId('fb-resolved').click()
        await page.keyboard.press('Escape')
      } else {
        const lastSingle = scope.locator(`[data-testid="anno-mark"][data-code="${c}"]`)
        await lastSingle.locator('[data-testid="anno-frame"]').dispatchEvent('click')
        await pop.getByTestId('fb-resolved').click()
        await page.keyboard.press('Escape')
      }
    }

    if (remain >= 2) {
      await expect(scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`).first()).toHaveAttribute('data-count', String(remain))
    } else if (remain === 1) {
      // 剩 1 处：该合成框不再带 data-count，退为剩余那一处的单框
      await expect(scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`)).toHaveCount(sameCodeMarksBefore - 1)
      await expect(scope.locator(`[data-testid="anno-mark"][data-code="${memberCodes[memberCodes.length - 1]}"]`)).toHaveCount(1)
    } else {
      // 全部处理完：原合成框与所有成员单框都不再画
      await expect(scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`)).toHaveCount(sameCodeMarksBefore - 1)
      for (const mc of memberCodes) {
        await expect(scope.locator(`[data-testid="anno-mark"][data-code="${mc}"]`)).toHaveCount(0)
      }
    }
  }

  // 在“已处理”里撤销其中 2 处 → 合成框恢复“共 2 处”
  await page.getByTestId('list-group-toggle-handled').click()
  for (const c of memberCodes.slice(0, 2)) {
    const hi = page.locator(`[data-testid="handled-item"][data-code="${c}"]`)
    await hi.locator('.il-main').click()
    await page.keyboard.press('Escape')
    await hi.getByTestId('fb-resolved').click()
  }
  await expect(scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`)).toHaveCount(sameCodeMarksBefore)
})

test('我的规则组同样支持已处理收起、临时定位与撤销恢复', async ({ page, request }) => {
  const tid = await seedDrawing(request, { name: '我的规则收起.dwg', status: 'done' })
  await post(request, '/__mock/project', {
    projects: [{ id: 'pa', name: '规则测试项目', info: { 建筑类型: '住宅' } }],
    windows: [{ id: 'wd1', kind: 'drawing', title: '我的规则收起.dwg · 第 1 版', project_id: 'pa', drawing_task_id: tid }],
  })
  await post(request, '/__mock/my-rules', {
    rules: [
      {
        rule_id: 'r-tread', name: '楼梯踏步宽度', status: '待验收', global: false,
        object: '楼梯', filter: {}, metric: '踏步宽', op: '>=', value: 260, unit: 'mm', level: '问题',
        source: { type: '自定义要求', text: '楼梯踏步宽度不小于 260 mm' }, source_label: '自定义要求',
        summary: '踏步宽 ≥ 260 mm · 不满足时为「问题」', when: {}, uncovered: [],
      },
    ],
    projectRules: { pa: ['r-tread'] },
    taskMyRules: { [tid]: 'auto' },
  })

  await login(page)
  await page.locator('[data-testid="history-drawing"][data-sid="wd1"] button').click()
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)

  const myGroup = page.getByTestId('list-group-my-rules')
  await expect(myGroup).toBeVisible()
  const countBefore = await myGroup.getByTestId('my-rule-list-item').count()
  expect(countBefore).toBeGreaterThanOrEqual(1)

  const first = myGroup.getByTestId('my-rule-list-item').first()
  const code = (await first.getAttribute('data-code'))!
  await first.locator('.il-main').click()
  await page.keyboard.press('Escape')

  // 单独备注处理我的规则条目
  await first.getByTestId('fb-comment').click()
  await first.getByTestId('fb-note').fill('踏步已按甲方意见复核')
  await first.getByTestId('fb-note-save').click()

  await expect(page.getByTestId('handled-toast')).toHaveText('已处理，图上不再圈出（可在「已处理」里撤销）')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code}"]`)).toHaveCount(0)
  await expect(page.getByTestId('list-group-handled')).toBeVisible()
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')

  // 展开已处理组：保留“我的规则”标签与备注标记，点击临时定位，撤销后回到“我的规则”组
  await page.getByTestId('list-group-toggle-handled').click()
  const hItem = page.locator(`[data-testid="handled-item"][data-kind="my-rule"][data-code="${code}"]`)
  await expect(hItem).toBeVisible()
  await expect(hItem.getByTestId('handled-badge')).toHaveAttribute('data-value', 'noted')
  await hItem.locator('.il-main').click()
  await expect(page.getByTestId('anno-temp-frame')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)

  // 清空备注撤销 → 回到“我的规则”分组且画布框恢复
  await hItem.getByTestId('fb-comment').click()
  await hItem.getByTestId('fb-note').fill('')
  await hItem.getByTestId('fb-note-save').click()
  await expect(page.getByTestId('list-group-handled')).toHaveCount(0)
  await expect(page.getByTestId('list-group-my-rules').getByTestId('my-rule-list-item')).toHaveCount(countBefore)
})

test('共享项目里成员看到的已处理状态与画布一致', async ({ page, request }) => {
  const tid = await seedDrawing(request, { name: '共享收起.dwg', status: 'done' })
  await post(request, '/__mock/project', {
    projects: [{ id: 'pa', name: '滨江共享项目', info: { 建筑类型: '住宅' } }],
    windows: [{ id: 'wd1', kind: 'drawing', title: '共享收起.dwg · 第 1 版', project_id: 'pa', drawing_task_id: tid, uploader: 'lin_arch' }],
  })
  await post(request, '/__mock/stage5', {
    users: ['zhang_s'],
    projects: [{ project_id: 'pa', role: 'owner', members: [{ username: 'lin_arch' }, { username: 'zhang_s' }] }],
  })

  await login(page)
  await page.locator('[data-testid="history-drawing"][data-sid="wd1"] button').click()
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)
  await page.getByTestId('list-group-toggle-需核对').click()

  const item = page.locator('[data-testid="list-group-需核对"] [data-testid="list-item"][data-count="1"]').first()
  const code = (await item.getAttribute('data-code'))!
  await item.locator('.il-main').click()
  await page.keyboard.press('Escape')
  await item.getByTestId('fb-resolved').click()
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code}"]`)).toHaveCount(0)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')

  // 切换到共享项目另一成员查看：看到完全一致的已处理分组与画布隐藏状态
  await post(request, '/__mock/stage5', {
    users: ['zhang_s'],
    projects: [{ project_id: 'pa', role: 'member', members: [{ username: 'zhang_s' }, { username: 'lin_arch' }] }],
  })
  await page.reload()
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code}"]`)).toHaveCount(0)
  await expect(page.getByTestId('list-group-handled')).toBeVisible()
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')
  await page.getByTestId('list-group-toggle-handled').click()
  const hItem = page.locator(`[data-testid="handled-item"][data-code="${code}"]`)
  await expect(hItem.getByTestId('handled-badge')).toHaveAttribute('data-value', 'resolved')
})

test('画布浮窗里点 √ / 保存备注不刷新即时生效，关闭浮窗后框仍不在', async ({ page, request }) => {
  await mockConfig(request, { merge: true })
  const id = await seedDrawing(request, { name: '浮窗即时收起.dwg', status: 'done' })
  await login(page)
  await page.goto(`/#/drawing/${id}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await expect(page.getByTestId('canvas-tile').first()).toBeVisible()
  await toIssues(page)
  await page.getByTestId('list-group-toggle-需核对').click()

  // 挑三条在画布上独立成框的“需核对”单处条目，分别在画布浮窗里测 √、保存备注、×
  const singleCodes = await page.locator('[data-testid="list-group-需核对"] [data-testid="list-item"][data-count="1"]').evaluateAll(els => els.map(e => e.getAttribute('data-code')!))
  const singleMarkCodes = new Set(await page.locator('[data-testid="anno-mark"][data-status="需核对"]:not([data-count])').evaluateAll(els => els.map(e => e.getAttribute('data-code')!)))
  const placedSingleCodes = singleCodes.filter(c => singleMarkCodes.has(c))
  expect(placedSingleCodes.length).toBeGreaterThanOrEqual(3)
  const [code1, code2, code3] = placedSingleCodes
  const chipCheckBefore = Number((await page.getByTestId('anno-show-需核对').innerText()).match(/\d+/)?.[0] ?? '0')

  // 1) 从画布打开第 1 个浮窗，点 √：不刷新即收起框、移入已处理、图例减少、出现轻提示且不闪出临时虚线框
  await page.locator(`[data-testid="anno-mark"][data-code="${code1}"] [data-testid="anno-frame"]`).dispatchEvent('click')
  const pop = page.getByTestId('anno-pop')
  await expect(pop).toHaveAttribute('data-code', code1)
  await maybePopShot(page, '01_浮窗处理前_画布与清单')

  await pop.getByTestId('fb-resolved').click()
  await expect(page.getByTestId('handled-toast')).toHaveText('已处理，图上不再圈出（可在「已处理」里撤销）')
  await expect(pop).toBeVisible()
  await expect(pop.getByTestId('fb-resolved')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code1}"]`)).toHaveCount(0)
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)
  await expect(page.getByTestId('anno-show-需核对')).toContainText(String(chipCheckBefore - 1))
  await expect(page.locator(`[data-testid="list-item"][data-code="${code1}"]`)).toHaveCount(0)
  await expect(page.getByTestId('list-group-handled')).toBeVisible()
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')
  await maybePopShot(page, '02_浮窗点勾后_框收起且浮窗保留')

  // 按 Esc 关闭浮窗后，框仍不在画布上
  await page.keyboard.press('Escape')
  await expect(pop).toHaveCount(0)
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code1}"]`)).toHaveCount(0)
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)
  await maybePopShot(page, '03_关闭浮窗后_框不再显示')

  // 2) 从画布打开第 2 个浮窗，单独保存备注：同样即时生效，点关闭按钮后框仍不在
  await page.locator(`[data-testid="anno-mark"][data-code="${code2}"] [data-testid="anno-frame"]`).dispatchEvent('click')
  await expect(pop).toHaveAttribute('data-code', code2)
  await pop.getByTestId('fb-comment').click()
  await pop.getByTestId('fb-note').fill('浮窗备注即时收起')
  await pop.getByTestId('fb-note-save').click()
  await expect(page.getByTestId('handled-toast')).toHaveText('已处理，图上不再圈出（可在「已处理」里撤销）')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code2}"]`)).toHaveCount(0)
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)
  await expect(page.getByTestId('anno-show-需核对')).toContainText(String(chipCheckBefore - 2))
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('2 条')

  await pop.getByTestId('pop-close').click()
  await expect(pop).toHaveCount(0)
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code2}"]`)).toHaveCount(0)
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)

  // 3) 从画布打开第 3 个浮窗，点 ×：同样即时生效，关闭浮窗后框仍不在
  await page.locator(`[data-testid="anno-mark"][data-code="${code3}"] [data-testid="anno-frame"]`).dispatchEvent('click')
  await expect(pop).toHaveAttribute('data-code', code3)
  await pop.getByTestId('fb-disagree').click()
  if (await pop.getByTestId('waive-only').isVisible()) await pop.getByTestId('waive-only').click()
  await expect(page.getByTestId('handled-toast')).toHaveText('已处理，图上不再圈出（可在「已处理」里撤销）')
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code3}"]`)).toHaveCount(0)
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)
  await expect(page.getByTestId('anno-show-需核对')).toContainText(String(chipCheckBefore - 3))
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('3 条')

  await page.keyboard.press('Escape')
  await expect(pop).toHaveCount(0)
  await expect(page.locator(`[data-testid="anno-mark"][data-code="${code3}"]`)).toHaveCount(0)
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)
})

test('"已处理 x/y"统一按条计且刷新前后一致（共 N 处全部处理才计 1 条）', async ({ page, request }) => {
  await mockConfig(request, { merge: true })
  const id = await seedDrawing(request, { name: '计数按条统一.dwg', status: 'done' })
  await login(page)
  await page.goto(`/#/drawing/${id}`)
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await expect(page.getByTestId('canvas-tile').first()).toBeVisible()
  await toIssues(page)

  // 计算清单各组条数之和，确认分母按条而非按处
  const annoResp = await (await page.request.get(`/api/drawing/check/${id}/annotations`)).json()
  const totalPlaces = annoResp.rows.length
  const groupCounts = await page.locator('[data-testid^="list-group-count-"], [data-testid="issues-new-count"]').evaluateAll(els =>
    els.map(el => Number((el.textContent || '').match(/\d+/)?.[0] ?? '0')),
  )
  const expectedTotal = groupCounts.reduce((a, b) => a + b, 0)
  expect(expectedTotal).toBeGreaterThan(0)
  expect(expectedTotal).toBeLessThan(totalPlaces)
  await expect(page.getByTestId('fb-counts')).toHaveText(`已处理 0/${expectedTotal}`)

  // 找一个全部成员都在同一个合成框“共 N 处”（N >= 2）的条目（若没有则按整组全部处数处理）
  const mergedMeta = await page.locator('[data-testid="anno-mark"][data-count]').evaluateAll(els =>
    els.map(e => ({ code: e.getAttribute('data-code')!, count: Number(e.getAttribute('data-count')) })),
  )
  const rowCountByGroup = new Map<string, number>()
  for (const r of annoResp.rows as { group: string }[]) rowCountByGroup.set(r.group, (rowCountByGroup.get(r.group) ?? 0) + 1)
  const exactMeta = mergedMeta.find(m => m.count >= 2 && rowCountByGroup.get(m.code) === m.count)
  const targetMeta = exactMeta ?? mergedMeta[0]
  expect(targetMeta).toBeTruthy()
  const groupCode = targetMeta.code
  const n = targetMeta.count
  const totalInGroup = rowCountByGroup.get(groupCode) ?? n

  const merged = page.locator(`[data-testid="anno-mark"][data-code="${groupCode}"][data-count="${n}"]`).first()
  await expect(merged).toBeAttached()
  const pageId = (await merged.locator('xpath=ancestor::*[@data-testid="anno-page"]').getAttribute('data-page'))!
  const scope = page.locator(`[data-testid="anno-page"][data-page="${pageId}"]`)
  const sameCodeMarksBefore = await scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`).count()

  await merged.locator('[data-testid="anno-frame"]').dispatchEvent('click')
  const pop = page.getByTestId('anno-pop')
  const memberCodes = await pop.getByTestId('pop-member').evaluateAll(els => els.map(e => e.getAttribute('data-code')!))
  expect(memberCodes.length).toBe(n)

  // 只处理第 1 处：已处理分组出现 1 条，但“已处理 x/y”中的 x 仍为 0
  await pop.locator(`[data-testid="pop-member"][data-code="${memberCodes[0]}"]`).click()
  await pop.getByTestId('fb-resolved').click()
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')
  await expect(page.getByTestId('anno-temp-frame')).toHaveCount(0)
  await expect(page.getByTestId('fb-counts')).toHaveText(`已处理 0/${expectedTotal}`)

  await page.keyboard.press('Escape')
  await page.reload()
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)
  await expect(page.getByTestId('fb-counts')).toHaveText(`已处理 0/${expectedTotal}`)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText('1 条')

  // 把该合成框其余 N-1 处都处理完
  for (let i = 1; i < memberCodes.length; i++) {
    const mc = memberCodes[i]
    const remainAfter = memberCodes.length - i
    if (remainAfter >= 2) {
      await scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`).first().locator('[data-testid="anno-frame"]').dispatchEvent('click')
      await pop.locator(`[data-testid="pop-member"][data-code="${mc}"]`).click()
    } else {
      await scope.locator(`[data-testid="anno-mark"][data-code="${mc}"] [data-testid="anno-frame"]`).dispatchEvent('click')
    }
    await pop.getByTestId('fb-resolved').click()
    await page.keyboard.press('Escape')
  }
  await expect(scope.locator(`[data-testid="anno-mark"][data-code="${groupCode}"]`)).toHaveCount(sameCodeMarksBefore - 1)

  // 若该组在别的图面/位置还有剩余处数，从清单补处理完，确认仅在全部处数处理完后 x 才加 1
  if (totalInGroup > n) {
    const restCodes = (annoResp.rows as { code: string; group: string }[])
      .filter(r => r.group === groupCode && !memberCodes.includes(r.code))
      .map(r => r.code)
    const item = page.locator(`[data-testid="list-item"][data-group="${groupCode}"]`)
    await item.locator('.il-main').click()
    await page.keyboard.press('Escape')
    if (await item.getByTestId('members-toggle').count()) {
      const toggle = item.getByTestId('members-toggle')
      if ((await toggle.getAttribute('aria-expanded')) !== 'true') await toggle.click()
      for (const rc of restCodes) {
        await item.locator(`[data-testid="member"][data-code="${rc}"] [data-testid="fb-resolved"]`).click()
      }
    }
  }

  await expect(page.getByTestId('fb-counts')).toHaveText(`已处理 1/${expectedTotal}`)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText(`${totalInGroup} 条`)

  await page.reload()
  await expect(page.getByTestId('drawing-result')).toBeVisible()
  await toIssues(page)
  await expect(page.getByTestId('fb-counts')).toHaveText(`已处理 1/${expectedTotal}`)
  await expect(page.getByTestId('list-group-count-handled')).toHaveText(`${totalInGroup} 条`)
})
