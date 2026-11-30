import { expect, test } from '@playwright/test'
import { MOCK, ask, feedbackLog, lastAnswer, login, reset, newChat, openHistory } from '../helpers'

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await login(page)
})

test('等待状态按真实阶段推进，可以停止生成；随后正常提问得到回答', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/config`, { data: { hold: true } })
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('progress')).toBeVisible()
  await expect(page.getByTestId('step-understand')).toHaveAttribute('data-status', 'done')
  await expect(page.getByTestId('step-retrieve')).toHaveAttribute('data-status', 'now')
  await expect(page.getByTestId('step-verify')).toHaveAttribute('data-status', 'todo')   // 后端还没走到的阶段不会提前点亮
  await expect(page.getByTestId('elapsed')).toContainText('已用时')

  await page.getByTestId('stop').click()
  await expect(page.getByTestId('progress')).toHaveCount(0)
  await expect(page.getByTestId('note-info')).toContainText('已停止生成')
  await request.post(`${MOCK}/__mock/release`)

  await request.post(`${MOCK}/__mock/config`, { data: { hold: false } })
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('qa-answer')).toBeVisible()
  await expect(page.getByTestId('lead')).toHaveText('根据你补充的前室类型：')
  await expect(page.getByTestId('point').first()).toContainText('消防电梯')
  await expect(page.getByTestId('progress')).toHaveCount(0)
})

test('排队时显示"当前使用人数较多，请稍候"', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/config`, { data: { queue: true } })
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('queue-note')).toHaveText('当前使用人数较多，请稍候')
  await expect(page.getByTestId('qa-answer')).toBeVisible()
  await expect(page.getByTestId('queue-note')).toHaveCount(0)
})

test('点击回答中的引用编号，右侧面板定位并高亮对应原文', async ({ page }) => {
  await ask(page, '电梯有什么要求')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('prefix')).toHaveText('结合你的项目条件（住宅、18 层）检索')
  const chips = a.locator('[data-testid^="chip-"]')
  expect(await chips.count()).toBeGreaterThan(1)
  const ids = Array.from(new Set(await chips.evaluateAll(els => els.map(e => e.getAttribute('data-testid')!.slice(5)))))
  expect(ids.length).toBeGreaterThanOrEqual(2)
  // 点第二个编号：对应卡片高亮，另一张不高亮
  await a.getByTestId(`chip-${ids[1]}`).first().click()
  await expect(page.getByTestId(`cite-card-${ids[1]}`)).toHaveAttribute('data-active', '1')
  await expect(page.getByTestId(`cite-card-${ids[0]}`)).toHaveAttribute('data-active', '0')
  await expect(a.getByTestId(`chip-${ids[1]}`).first()).toHaveClass(/on/)
  await a.getByTestId(`chip-${ids[0]}`).first().click()
  await expect(page.getByTestId(`cite-card-${ids[0]}`)).toHaveAttribute('data-active', '1')
  // 卡片里是完整原文，并写明被哪几条要点引用
  await expect(page.getByTestId(`cite-card-${ids[0]}`)).toContainText('引用')
  await expect(page.getByTestId(`cite-card-${ids[0]}`).getByTestId('quote')).not.toContainText('……')
  // 面板可以收起、再展开
  await page.getByTestId('collapse-side').click()
  await expect(page.getByTestId('side-panel')).toHaveCount(0)
  await a.getByTestId(`chip-${ids[0]}`).first().click()
  await expect(page.getByTestId('side-panel')).toBeVisible()
})

test('展开 / 收起规范依据原文；折叠要点可展开并追问这一节', async ({ page }) => {
  await ask(page, '数据中心供配电有什么要求')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('point')).toHaveCount(10)             // 最多直接展示 10 条
  const refs = a.getByTestId('refs')
  await expect(refs.getByTestId('toggle-refs')).toHaveCount(0)      // 右侧面板打开时：规范依据只列清单，没有"展开原文"
  await page.getByTestId('collapse-side').click()                   // 面板收起后才保留"展开原文"
  await expect(refs.getByTestId('quote')).toHaveCount(0)            // 默认收起
  await refs.getByTestId('toggle-refs').click()
  const n = await refs.locator('.ref').count()
  await expect(refs.getByTestId('quote')).toHaveCount(n)
  await refs.getByTestId('toggle-refs').click()
  await expect(refs.getByTestId('quote')).toHaveCount(0)

  const fold = a.getByTestId('fold-box')
  await expect(fold).toContainText('另有 11 条相关规定（已折叠，可继续追问）')
  await expect(fold.getByTestId('fold-ask')).toHaveCount(0)
  await fold.getByRole('button', { name: '展开' }).click()
  await expect(fold.getByTestId('fold-ask').first()).toBeVisible()
  await fold.getByTestId('fold-ask').first().click()
  await expect(page.getByTestId('user-msg').last()).toContainText('第 8.1 节')
})

test('目录：点击章节、点击小节都会把"章节号 + 标题"作为下一条消息发送', async ({ page }) => {
  await ask(page, '建筑防火有哪些要求')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('outline')).toBeVisible()
  await expect(a.getByTestId('outline-chapter')).toHaveCount(11)
  await expect(a.getByTestId('outline-section')).toHaveCount(0)    // 小节默认收起
  const ch = a.getByTestId('outline-chapter').filter({ hasText: '安全疏散与避难设施' })
  await ch.locator('xpath=../button[contains(@class,"ch-toggle")]').click()
  await expect(a.getByTestId('outline-section').first()).toBeVisible()
  await a.getByTestId('outline-section').filter({ hasText: '7.3 住宅建筑' }).click()
  await expect(page.getByTestId('user-msg').last()).toHaveText('7.3 住宅建筑')
  await expect(page.getByTestId('qa-answer').last()).toBeVisible()
  // 点章节本身
  await ask(page, '建筑防火有哪些要求')
  const a2 = await lastAnswer(page)
  await a2.getByTestId('outline-chapter').filter({ hasText: '安全疏散与避难设施' }).click()
  await expect(page.getByTestId('user-msg').last()).toHaveText('7 安全疏散与避难设施')
})

test('追问：只显示追问内容，没有快捷回复按钮；输入框占位变为"补充说明"', async ({ page }) => {
  await ask(page, '前室的面积要求是多少')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('clarify')).toContainText('请补充前室类型及所在建筑类型')
  await expect(a.getByRole('button', { name: /消防电梯前室|防烟楼梯间前室|合用前室/ })).toHaveCount(0)
  await expect(a.getByText('快捷回复')).toHaveCount(0)
  await expect(page.getByTestId('input')).toHaveAttribute('placeholder', '补充说明……')
})

test('项目信息：对话中自动记录并提示，可修改、清除、撤销', async ({ page }) => {
  await ask(page, '我在做一个18层住宅')
  const note = page.getByTestId('project-note').first()
  await expect(note).toContainText('已记录项目信息：建筑类型 住宅；层数 18')
  await expect(page.getByTestId('proj-建筑类型')).toContainText('住宅')
  await expect(page.getByTestId('proj-层数')).toContainText('18')
  await expect(page.getByTestId('proj-建筑高度')).toContainText('—')

  // 修改层数
  const cell = page.getByTestId('proj-层数')
  await cell.hover()
  await page.getByTestId('proj-层数').getByRole('button').click()
  await page.getByLabel('层数的值').fill('9')
  await page.locator('.proj-input').press('Enter')
  await expect(page.getByTestId('proj-层数')).toContainText('9')
  // 填写空字段
  await page.getByTestId('proj-所在地区').hover()
  await page.getByTestId('proj-所在地区').getByRole('button').click()
  await page.getByLabel('所在地区的值').fill('上海')
  await page.getByLabel('所在地区的值').press('Enter')
  await expect(page.getByTestId('proj-所在地区')).toContainText('上海')
  // 清除单个字段
  await page.getByTestId('proj-建筑类型').hover()
  await page.getByTestId('proj-建筑类型').getByRole('button').click()
  await page.getByLabel('建筑类型的值').fill('')
  await page.getByLabel('建筑类型的值').press('Enter')
  await expect(page.getByTestId('proj-建筑类型')).toContainText('—')
  // 全部清除
  await page.getByTestId('clear-project').click()
  for (const f of ['建筑类型', '层数', '所在地区']) await expect(page.getByTestId(`proj-${f}`)).toContainText('—')
  await expect(page.getByTestId('clear-project')).toHaveCount(0)
})

test('项目信息变更提示可以撤销；更新时显示"原值 → 新值"', async ({ page }) => {
  await ask(page, '我在做一个18层住宅')
  await page.getByTestId('undo-project').click()
  await expect(page.getByTestId('proj-层数')).toContainText('—')
  await expect(page.getByTestId('assistant-msg').last()).toContainText('已撤销')

  await ask(page, '改成9层')
  await expect(page.getByTestId('project-note').last()).toContainText('已更新项目信息：层数 18 → 9')
  await expect(page.getByTestId('proj-层数')).toContainText('18')   // 同步高亮：划掉旧值，显示新值
  await expect(page.getByTestId('proj-层数')).toContainText('9')
  await expect(page.getByTestId('proj-层数')).toHaveClass(/flash/)
})

test('项目信息提取失败：显示"项目信息暂未记录成功，请再说一次"，不出现"已记录"提示，项目信息仍为空', async ({ page }) => {
  await ask(page, '项目信息失败：我在做一个18层住宅')
  const msg = page.getByTestId('assistant-msg').last()
  await expect(msg.getByTestId('project-notice')).toContainText('项目信息暂未记录成功，请再说一次')
  await expect(msg.getByTestId('project-note')).toHaveCount(0)
  await expect(page.getByTestId('proj-层数')).toContainText('—')
})

test('👎：选原因并补充文字，一起拼进 reason；提交后显示"已收到反馈"', async ({ page, request }) => {
  await ask(page, '电梯有什么要求')
  const a = await lastAnswer(page)
  await a.getByTestId('fb-down').click()
  const pop = a.getByTestId('fb-pop')
  await expect(pop).toBeVisible()
  for (const r of ['引用不准确', '答非所问', '结论有误', '不够完整', '其他']) await expect(pop.getByRole('button', { name: r, exact: true })).toBeVisible()
  await pop.getByRole('button', { name: '引用不准确' }).click()
  await pop.getByLabel('补充说明').fill('引用的是旧版条文')
  await pop.getByTestId('fb-submit').click()
  await expect(a.getByTestId('fb-thanks')).toHaveText('已收到反馈，谢谢')
  await expect(a.getByTestId('fb-down')).toHaveAttribute('aria-pressed', 'true')
  const log = await feedbackLog(request)
  expect(log).toHaveLength(1)
  expect(log[0]).toMatchObject({ turn_id: 101, rating: -1, reason: '引用不准确：引用的是旧版条文' })
  expect(log[0].session_id).toMatch(/^[0-9a-f]{32}$/)                 // 按第 4 步接口要求带上 session_id
  // 改主意点 👍：同一轮以最后一次评价为准
  await a.getByTestId('fb-up').click()
  await expect(a.getByTestId('fb-up')).toHaveAttribute('aria-pressed', 'true')
  expect((await feedbackLog(request)).at(-1)).toMatchObject({ rating: 1, reason: '' })
})

test('不带原因直接提交 👎 也可以', async ({ page, request }) => {
  await ask(page, '电梯有什么要求')
  const a = await lastAnswer(page)
  await a.getByTestId('fb-down').click()
  await a.getByTestId('fb-submit').click()
  await expect(a.getByTestId('fb-thanks')).toBeVisible()
  expect((await feedbackLog(request))[0]).toMatchObject({ rating: -1, reason: '' })
})

test('超出每日限额：服务端拒绝时友好提示，额度用完后输入框不可用', async ({ page, request }) => {
  // 1) 页面上额度显示还有，但服务端已用完（例如在另一台设备上用掉了）
  await request.post(`${MOCK}/__mock/config`, { data: { limit: 0 } })
  await ask(page, '电梯有什么要求')
  const note = page.getByTestId('note-limit')
  await expect(note).toContainText('今天的提问次数已用完')
  await expect(note).toContainText('北京时间明天零点恢复')
  await expect(page.getByTestId('quota-banner')).toBeVisible()
  await expect(page.getByTestId('input')).toBeDisabled()
  await expect(page.getByTestId('send')).toBeDisabled()
})

test('额度用到最后一条时，剩余条数随之减少，用完后禁用输入', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/config`, { data: { limit: 2 } })
  await page.reload()
  await expect(page.getByTestId('quota-left')).toContainText('今日还可提问 2 条')
  await ask(page, '电梯有什么要求')
  await expect(page.getByTestId('quota-left')).toContainText('今日还可提问 1 条')
  await ask(page, '楼梯呢')
  await expect(page.getByTestId('quota-left')).toContainText('今日还可提问 0 条')
  await expect(page.getByTestId('quota-banner')).toContainText('每天最多 2 条')
  await expect(page.getByTestId('input')).toBeDisabled()
})

test('条文直查：现行条文替代关系、不显示没有页码的 PDF 页', async ({ page }) => {
  await ask(page, '帮我查一下GB 50096第6.3.2条')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('clause-card')).toContainText('GB 50096-2011　第 6.3.2 条')
  await expect(a.getByTestId('clause-card')).toContainText('原强制性条文已废止')
  await expect(a.getByTestId('replacement-card')).toContainText('GB 55038-2025')
  await expect(a.getByText('由下列现行条文替代')).toBeVisible()
  await expect(a.getByText(/PDF 第/)).toHaveCount(0)               // GB 50096 没有页码：不显示
  await expect(a.getByRole('button', { name: /打开 PDF/ })).toHaveCount(0)
})

test('已废止且无替代的表格条文：废止提示 + 原表截图 + 仅供参考，截图可放大', async ({ page }) => {
  await ask(page, '汽车库和民用建筑的防火间距是多少')
  const a = await lastAnswer(page)
  const dep = a.getByTestId('dep-box')
  await expect(dep).toContainText('已废止 3 条')   // 这一轮同时有无替代的 2 条和有替代的 1 条
  await expect(dep).toContainText('表中数值仅供参考，不作为现行要求')
  // 原表截图默认是小缩略图，旁边写"查看原表（仅供参考）"
  const thumb = dep.getByTestId('abolished-thumb').first()
  await expect(thumb).toBeVisible()
  expect((await thumb.boundingBox())!.width).toBeLessThanOrEqual(160)
  await expect(dep.getByTestId('view-original-table').first()).toHaveText('查看原表（仅供参考）')
  const img = thumb.locator('img')
  await expect.poll(() => img.evaluate((e: HTMLImageElement) => e.naturalWidth)).toBeGreaterThan(100)   // 图片真的加载出来
  await expect(page.getByTestId('lightbox')).toHaveCount(0)
  // 点缩略图或按钮后放大查看，大图上保留"仅供参考"标注
  await thumb.click()
  await expect(page.getByTestId('lightbox')).toBeVisible()
  await expect(page.getByTestId('lightbox-badge')).toHaveText('仅供参考')
  await expect(page.getByTestId('lightbox-note')).toHaveText('该表所属条文已废止，表中数值仅供参考')
  const big = (await page.getByTestId('lightbox').locator('img').boundingBox())!
  expect(big.width).toBeGreaterThan(400)
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('lightbox')).toHaveCount(0)
  await dep.getByTestId('view-original-table').first().click()
  await expect(page.getByTestId('lightbox-badge')).toBeVisible()
})

test('引用卡片里的附图属于已废止且无替代的条文时同样标注（第 4.2.2 条的附图是第 4.2.1 条的表）', async ({ page }) => {
  await ask(page, '汽车库和民用建筑的防火间距是多少')
  const a = await lastAnswer(page)
  const c2 = page.getByTestId('cite-card-c2')                       // GB 50067 第 4.2.2 条（自己没有废止，附图是第 4.2.1 条的表）
  await expect(c2).toContainText('第 4.2.2 条')
  const fig = c2.getByTestId('abolished-figure')
  await expect(fig).toContainText('该表所属条文已废止，表中数值仅供参考')
  await expect(fig).toContainText('所属第 4.2.1 条')
  await fig.getByTestId('view-original-table').click()
  await expect(page.getByTestId('lightbox-badge')).toHaveText('仅供参考')
  await page.keyboard.press('Escape')
  // 现行条文的附图不标注：数据中心 8.1.7 的表
  await ask(page, '表格条文：供电方式')
  const b = await lastAnswer(page)
  await expect(b).toBeVisible()
  await expect(page.getByTestId('cite-card-c7').getByTestId('abolished-figure')).toHaveCount(0)
  await expect(page.getByTestId('cite-card-c7').getByTestId('figures').locator('img').first()).toBeVisible()
  void a
})

test('含表格条文：要点写"见附图"，引用原文处显示表格截图并可放大', async ({ page }) => {
  await ask(page, '表格条文：供电方式')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('points')).toContainText('具体数值见表8.1.7（见附图）')
  await page.getByTestId('collapse-side').click()
  await a.getByTestId('toggle-refs').click()
  const figs = a.getByTestId('refs').getByTestId('figures')
  await expect(figs).toBeVisible()
  await figs.locator('img').first().click()
  await expect(page.getByTestId('lightbox')).toBeVisible()
  await page.getByTestId('lightbox').locator('img').click()           // 点图片：切换原始大小
  await expect(page.getByTestId('lightbox')).toHaveClass(/full/)
  await page.getByRole('button', { name: '关闭' }).click()
  await expect(page.getByTestId('lightbox')).toHaveCount(0)
})

test('引用附录：显示"相关要求见附录A"，附录截图可展开', async ({ page }) => {
  await ask(page, '数据中心供配电有什么要求')
  const a = await lastAnswer(page)
  await page.getByTestId('collapse-side').click()
  await a.getByTestId('toggle-refs').click()
  const ap = a.getByTestId('appendices').first()
  await expect(ap).toContainText('相关要求见附录A')
  await expect(a.getByTestId('appendix-figures')).toHaveCount(0)
  await ap.getByRole('button', { name: /展开附录A截图/ }).click()
  await expect(a.getByTestId('appendix-figures').first().locator('img').first()).toBeVisible()
})

test('待验证标签：悬停显示说明', async ({ page }) => {
  await ask(page, '待验证的例子')
  const a = await lastAnswer(page)
  const tag = a.getByTestId('pending-tag').first()
  await expect(tag).toContainText('待验证')
  await tag.hover()
  await expect(tag.getByRole('tooltip')).toBeVisible()
  await expect(tag.getByRole('tooltip')).toHaveText('部分依据未通过校对')
})

test('超出收录范围：给出说明和已收录规范清单入口', async ({ page }) => {
  await ask(page, '桥梁抗震设计的要求是什么')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('fallback')).toContainText('未收录相关规范')
  await expect(a.getByTestId('fallback')).toContainText('当前版本仅收录 13 本规范')
  await a.getByRole('button', { name: '查看已收录规范清单' }).click()
  const dlg = page.getByTestId('standards-dialog')
  await expect(dlg).toBeVisible()
  await expect(dlg.getByTestId('std-row')).toHaveCount(13)
  await expect(dlg).toContainText('GB 55037-2022')
  await expect(dlg).toContainText('整本已废止')                       // GB 50340：整本废止，不参与问答
  await expect(dlg).toContainText('不参与问答检索')
  await page.keyboard.press('Escape')
  await expect(dlg).toHaveCount(0)
})

test('顶部"已收录规范 13 本"可打开规范清单；规范未收录的条文直查也给入口', async ({ page }) => {
  await page.getByTestId('open-standards').click()
  await expect(page.getByTestId('standards-dialog').getByTestId('std-row')).toHaveCount(13)
  await page.getByRole('button', { name: '关闭' }).click()
  await ask(page, '查一下未收录规范 GB 99999 第 1.0.1 条')
  await expect(page.getByTestId('clause-missing')).toContainText('GB 99999')
})

test('只要条文列表：逐条列出原文', async ({ page }) => {
  await ask(page, '列出消防电梯前室相关的条文，只要条文列表')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('search-item').first()).toContainText('GB 55037-2022')
  await expect(a.getByTestId('search-item').first().getByTestId('quote')).toContainText('消防电梯的前室应符合下列规定')
})

test('闲聊：简短说明，没有引用区；复制按钮', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await ask(page, '你好，你是谁？')
  const a = await lastAnswer(page)
  await expect(a.getByTestId('chat-text')).toContainText('我是建筑规范智能检索助手')
  await a.getByTestId('fb-copy').click()
  await expect(a.getByTestId('fb-copy')).toContainText('已复制')
})

test('复制回答：带规范依据清单（规范名、编号、条文号），不带原文', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await ask(page, '消防电梯前室')
  const a = await lastAnswer(page)
  await a.getByTestId('fb-copy').click()
  await expect(a.getByTestId('fb-copy')).toContainText('已复制')
  const text = await page.evaluate(() => navigator.clipboard.readText())
  expect(text).toContain('【简要回答】')
  expect(text).toContain('【规范依据】')
  expect(text).toContain('[c1]《建筑防火通用规范》GB 55037-2022 第 2.2.8 条')
  expect(text).not.toContain('原文定位')
  expect(text).not.toContain('消防电梯的前室应符合下列规定')        // 条文原文不进复制内容
})

test('regulation_qa 出错后改用条文列表：顶部固定提示，未作结论', async ({ page }) => {
  await ask(page, '降级的例子')
  const a = await lastAnswer(page)
  const notice = a.getByTestId('fallback-notice')
  await expect(notice).toHaveText('完整回答暂时无法生成，以下是检索到的相关条文原文，未作结论，可稍后重试')
  await expect(a.getByTestId('search-view')).toBeVisible()
  await expect(a.getByTestId('search-item').first()).toBeVisible()
  // 提示在条文列表之前（固定显示在顶部）
  const nb = (await notice.boundingBox())!, lb = (await a.getByTestId('search-item').first().boundingBox())!
  expect(nb.y).toBeLessThan(lb.y)
  await ask(page, '列出消防电梯前室相关的条文，只要条文列表')           // 普通的条文列表没有这条提示
  await expect(page.getByTestId('search-view').last()).toBeVisible()
  await expect(page.getByTestId('fallback-notice')).toHaveCount(1)
})

test('新建对话清空当前会话；打开页面总是空白的新对话，上次的对话只在历史里列出', async ({ page }) => {
  await ask(page, '电梯有什么要求')
  await expect(page.getByTestId('qa-answer')).toBeVisible()
  expect(Object.keys(await page.evaluate(() => ({ ...localStorage })))).toEqual(['jz-appearance']) // 只缓存外观，不存对话或会话 id
  await page.reload()
  await expect(page.getByTestId('empty-hello')).toBeVisible()        // 不自动恢复上次的对话
  await expect(page.getByTestId('user-msg')).toHaveCount(0)
  const prev = page.getByTestId('history-item').filter({ hasText: '电梯有什么要求' })
  await expect(prev).toHaveCount(1)                                  // 上次的内容在历史里
  await openHistory(page, prev.first())
  await expect(page.getByTestId('qa-answer')).toBeVisible()          // 点进去才从服务器读取
  await expect(page.getByTestId('user-msg')).toHaveText('电梯有什么要求')
  await newChat(page)
  await expect(page.getByTestId('empty-hello')).toBeVisible()
  await page.goto('/#/')
  await page.reload()
  await expect(page.getByTestId('empty-hello')).toBeVisible()        // #/ 同样是空白新对话
})

test('服务出错时提示并可重试', async ({ page }) => {
  await ask(page, '__error__')
  await expect(page.getByTestId('note-error')).toContainText('这一轮处理出错')
  await expect(page.getByTestId('retry')).toBeVisible()
})

test('Enter 发送，Shift+Enter 换行', async ({ page }) => {
  const box = page.getByTestId('input')
  await box.fill('第一行')
  await box.press('Shift+Enter')
  await box.type('第二行')
  await expect(box).toHaveValue('第一行\n第二行')
  await box.press('Enter')
  await expect(page.getByTestId('user-msg').last()).toContainText('第二行')
})

test('停止生成后出现重新生成按钮，点击后得到回答且额度不减', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/config`, { data: { hold: true, limit: 50 } })
  await page.reload()
  await expect(page.getByTestId('quota-left')).toContainText('今日还可提问 50 条')
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('progress')).toBeVisible()
  await expect(page.getByTestId('quota-left')).toContainText('今日还可提问 49 条')

  await page.getByTestId('stop').click()
  await expect(page.getByTestId('note-info')).toContainText('已停止生成')
  const regen = page.getByTestId('regenerate')
  await expect(regen).toBeVisible()

  await request.post(`${MOCK}/__mock/config`, { data: { hold: false } })
  await request.post(`${MOCK}/__mock/release`)
  await regen.click()

  await expect(page.getByTestId('qa-answer')).toBeVisible()
  await expect(page.getByTestId('regenerate')).toHaveCount(0)
  await expect(page.getByTestId('user-msg')).toHaveCount(1)
  await expect(page.getByTestId('quota-left')).toContainText('今日还可提问 49 条')
  const st = await (await request.get(`${MOCK}/__mock/state`)).json()
  expect(st.cancels).toHaveLength(1)
  expect(st.chats).toHaveLength(2)
  expect(st.chats[1].regenerate_of).toBe(st.chats[0].request_id)
})

test('停止生成遇 409 already_done 时拉取历史显示回答并提示"回答已生成"', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/config`, { data: { hold: true, finishOnCancel: true } })
  await ask(page, '消防电梯前室')
  await expect(page.getByTestId('progress')).toBeVisible()

  await page.getByTestId('stop').click()
  await expect(page.getByTestId('qa-answer')).toBeVisible()
  await expect(page.getByTestId('note-info')).toContainText('回答已生成')
  await expect(page.getByTestId('regenerate')).toHaveCount(0)
})

test('反向废止提示：现行条文直查与规范问答均按 kind=reverse 渲染废止提示', async ({ page }) => {
  await ask(page, '反向提示直查')
  const a1 = await lastAnswer(page)
  await expect(a1.getByTestId('clause-card')).toContainText('GB 55038-2025　第 4.2.2 条')
  const dep1 = a1.getByTestId('dep-box')
  await expect(dep1).toContainText('已废止 1 条')
  const notice1 = dep1.getByTestId('dep-notice')
  await expect(notice1).toHaveAttribute('data-kind', 'reverse')
  await expect(notice1).toContainText('原《住宅设计规范》GB 50096-2011 第 6.3.1 条已废止（依据 GB 55038-2025，自 2025-05-01 起），现由 GB 55038-2025 第 4.2.2 条替代。')

  await ask(page, '反向提示问答')
  const a2 = await lastAnswer(page)
  const dep2 = a2.getByTestId('dep-box')
  await expect(dep2).toContainText('已废止 1 条')
  const notice2 = dep2.getByTestId('dep-notice')
  await expect(notice2).toHaveAttribute('data-kind', 'reverse')
  await expect(notice2).toContainText('现由 GB 55038-2025 第 4.2.2 条替代。')
})
