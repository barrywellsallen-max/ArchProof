// 提问与引用（个人规范库）：检索范围开关、来源层级标签、官方与个人冲突两条并列、条文直查、来源文件已删除
import { expect, test, type APIRequestContext } from '@playwright/test'
import { CONFLICT, LIB_TEXTS, ask, askAndWait, imgLoaded, libExample, login, mockState, newChat, openHistory, reset, seedLib } from '../helpers'

const PERSONAL_LABEL = '你上传的文件 · 未经校对 · 时效未知'
const CONFLICT_Q = '楼梯梯段净宽最小是多少（个人库）'

async function lastAsked(request: APIRequestContext) {
  return (await mockState(request)).chats.at(-1)
}

test.describe('没有可用文件（界面与现在完全一致）', () => {
  test.beforeEach(async ({ page, request }) => { await reset(request); await login(page) })

  test('不显示范围开关，请求不带 scope，回答里没有任何来源层级标记', async ({ page, request }) => {
    await expect(page.getByTestId('scope-switch')).toHaveCount(0)
    await ask(page, '电梯有什么要求')
    await expect(page.getByTestId('qa-answer')).toBeVisible()
    expect((await lastAsked(request)).scope).toBeNull()
    for (const id of ['tier-tag', 'tier-official', 'personal-note', 'scope-note', 'source-deleted']) await expect(page.getByTestId(id)).toHaveCount(0)
    await expect(page.locator('.cite-card.personal, .ref.personal, .pt-personal, .chip.personal')).toHaveCount(0)
  })

  test('有文件但都还没确认：同样不显示开关', async ({ page, request }) => {
    await seedLib(request, [{ name: '待确认.pdf' }])
    await page.reload()
    await expect(page.getByTestId('chat-page')).toBeVisible()
    await expect(page.getByTestId('scope-switch')).toHaveCount(0)
    await expect(page.getByTestId('open-library')).toBeVisible()
  })
})

test.describe('有可用文件', () => {
  test.beforeEach(async ({ page, request }) => {
    await reset(request)
    await seedLib(request, [{ name: '测试建筑设计规范.pdf', confirmed: true }])
    await login(page)
  })

  test('范围开关：三个选项取自接口，默认官方 + 个人；所选范围传给后端，并在会话内记住', async ({ page, request }) => {
    const sw = page.getByTestId('scope-switch')
    await expect(sw).toBeVisible()
    await expect(page.getByTestId('scope-all')).toHaveText(LIB_TEXTS.scope_labels.all)
    await expect(page.getByTestId('scope-official')).toHaveText(LIB_TEXTS.scope_labels.official)
    await expect(page.getByTestId('scope-personal')).toHaveText(LIB_TEXTS.scope_labels.personal)
    await expect(page.getByTestId('scope-all')).toHaveAttribute('aria-checked', 'true')
    await askAndWait(page, '电梯有什么要求')
    expect((await lastAsked(request)).scope).toBe('all')
    await page.getByTestId('scope-official').click()
    await expect(page.getByTestId('scope-official')).toHaveAttribute('aria-checked', 'true')
    await askAndWait(page, '楼梯呢')
    expect((await lastAsked(request)).scope).toBe('official')
    await newChat(page)                                                       // 换个对话，所选范围还在
    await expect(page.getByTestId('scope-official')).toHaveAttribute('aria-checked', 'true')
    await page.getByTestId('scope-personal').click()
    await askAndWait(page, '电梯呢')
    expect((await lastAsked(request)).scope).toBe('personal')
    await page.reload()                                                       // 同一标签页刷新也记得
    await expect(page.getByTestId('scope-personal')).toHaveAttribute('aria-checked', 'true')
  })

  test('官方与个人冲突：两条要点并列，各自引用本来源；个人库内容样式不同并带接口的标签', async ({ page }) => {
    await ask(page, CONFLICT_Q)
    const a = page.getByTestId('assistant-msg').last()
    await expect(a.getByTestId('point')).toHaveCount(2)
    const p1 = a.getByTestId('point').nth(0)
    const p2 = a.getByTestId('point').nth(1)
    await expect(p1).not.toHaveAttribute('data-tier', 'personal')
    await expect(p2).toHaveAttribute('data-tier', 'personal')
    await expect(p1.getByTestId('personal-note')).toHaveCount(0)                // 官方要点没有提示
    await expect(p2.getByTestId('personal-note')).toHaveText(LIB_TEXTS.personal_note)
    await expect(p1.getByTestId('chip-c1')).not.toHaveClass(/personal/)
    await expect(p2.getByTestId('chip-c2')).toHaveClass(/personal/)
    // 规范依据清单：两边都标出来源（有个人库内容时，官方条目标"官方规范库"）
    const r1 = a.getByTestId('ref-c1')
    const r2 = a.getByTestId('ref-c2')
    await expect(r1.getByTestId('tier-official')).toHaveText(LIB_TEXTS.tier_labels.official)
    await expect(r2.getByTestId('tier-tag')).toHaveText(PERSONAL_LABEL)
    await expect(r2.getByTestId('tier-official')).toHaveCount(0)
    await expect(a.locator('.ref.personal')).toHaveCount(1)
    await expect(a.getByTestId('scope-note')).toContainText(LIB_TEXTS.scope_labels.all)
    // 右侧引用原文：个人库卡片样式不同、带标签
    await a.getByTestId('chip-c2').click()
    const c2 = page.getByTestId('cite-card-c2')
    await expect(c2).toHaveAttribute('data-tier', 'personal')
    await expect(c2.getByTestId('tier-tag')).toHaveText(PERSONAL_LABEL)
    await expect(c2.getByTestId('quote')).toContainText(CONFLICT.personal_quote)           // 回答里的 1.00m 对应个人库同一条的原文
    expect(await a.getByTestId('point').nth(1).innerText()).toContain('1.00m')
    const c1 = page.getByTestId('cite-card-c1')
    await expect(c1).toHaveAttribute('data-tier', 'official')
    await expect(c1).toContainText('GB 55038-2025')
    await expect(c1.getByTestId('quote')).toContainText('梯段净宽不应小于1.10m')              // 官方条文与楼梯梯段净宽相关
    await expect(c1.getByTestId('tier-official')).toBeVisible()
    await expect(c1.getByTestId('tier-tag')).toHaveCount(0)
    // 两种卡片的外观确实不同（个人库是虚线边框）
    expect(await c2.evaluate(e => getComputedStyle(e).borderTopStyle)).toBe('dashed')
    expect(await c1.evaluate(e => getComputedStyle(e).borderTopStyle)).toBe('solid')
  })

  test('仅个人：只有个人库要点；仅官方：与没有个人库时的回答一样，没有任何标记', async ({ page, request }) => {
    await page.getByTestId('scope-personal').click()
    await ask(page, CONFLICT_Q)
    let a = page.getByTestId('assistant-msg').last()
    await expect(a.getByTestId('personal-note')).toBeVisible()
    expect((await lastAsked(request)).scope).toBe('personal')
    await expect(a.getByTestId('tier-tag').first()).toHaveText(PERSONAL_LABEL)
    await expect(a.getByTestId('tier-official')).toHaveCount(0)                // 没有官方条目，不标"官方规范库"
    await newChat(page)
    await page.getByTestId('scope-official').click()
    await ask(page, CONFLICT_Q)
    a = page.getByTestId('assistant-msg').last()
    await expect(a.getByTestId('qa-answer')).toBeVisible()
    for (const id of ['tier-tag', 'tier-official', 'personal-note', 'scope-note']) await expect(a.getByTestId(id)).toHaveCount(0)
  })

  test('条文直查：个人库条文带标签、虚线卡片，表格截图用完整地址；仅官方时不查个人库', async ({ page }) => {
    await ask(page, '查一下 GB 59999 第 2.1.2 条')
    const card = page.getByTestId('clause-card')
    await expect(card).toHaveAttribute('data-tier', 'personal')
    await expect(card.getByTestId('tier-tag')).toHaveText(PERSONAL_LABEL)
    await expect(card.getByTestId('quote')).toContainText('表2.1.2测试用房最小使用面积')
    const img = card.locator('img')
    await imgLoaded(img)
    expect(await img.getAttribute('src')).toMatch(/^\/api\/library\/docs\/[^/]+\/figures\/.+\.png$/)
    await newChat(page)
    await page.getByTestId('scope-official').click()
    await ask(page, '查一下 GB 59999 第 2.1.2 条')
    await expect(page.getByTestId('clause-missing')).toBeVisible()
  })

  test('条文列表：个人库条目带标签；来源文件已删除的条目只显示提示', async ({ page }) => {
    // 模拟后端的条文列表回答是官方库的；这里用接口示例的字段拼一份带 tier 的条文列表
    await page.route('**/api/chat/stream', async route => {
      const body = libExample('34_')
      const item = { standard_name: '测试建筑设计规范', standard_code: 'GB 59999-2020', clause_id: '2.1.1', text: '2.1.1测试建筑的层高不应低于3.00m。', standard_status: '时效未知', mandatory: '',
        deprecation: { deprecated: false, scope: '', basis: '', date: '', note: '' }, page: '3', figures: [], tier: 'personal', doc_id: 'x1', tier_labels: [PERSONAL_LABEL, '非官方收录版本'] }
      const gone = { ...item, clause_id: '2.1.2', text: '', tier_labels: [PERSONAL_LABEL], source_deleted: true, source_note: LIB_TEXTS.source_deleted }
      const res = { ...body, session_id: 's-search', turn_id: 900, original_question: '列出', answer: '【相关条文】', answer_mode: 'SEARCH', clause: null, structured: null, citations: [],
        search: { query: '列出', results: [item, gone], filtered: [] }, project_info: {}, project_updates: [], scope: { scope: 'all', personal_docs: 1 } }
      const sse = (e: string, d: unknown) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`
      await route.fulfill({ status: 200, contentType: 'text/event-stream', body: sse('accepted', { session_id: 's-search', daily_limit: 50, used_today: 1, remaining: 49, reset_at: '' }) + sse('result', res) })
    })
    await ask(page, '列出个人库的条文')
    const items = page.getByTestId('search-item')
    await expect(items).toHaveCount(2)
    await expect(items.first().getByTestId('tier-tag')).toHaveText([PERSONAL_LABEL, '非官方收录版本'])
    await expect(items.first()).toHaveAttribute('data-tier', 'personal')
    await expect(items.nth(1).getByTestId('source-deleted')).toHaveText(LIB_TEXTS.source_deleted)
    await expect(items.nth(1).getByTestId('quote')).toHaveCount(0)
  })

  test('来源文件已删除：历史回答里的个人库引用显示"来源文件已删除"，不再有原文与截图；官方引用和回答文字保留', async ({ page, request }) => {
    await ask(page, CONFLICT_Q)
    await expect(page.getByTestId('assistant-msg').last().getByTestId('chip-c2')).toBeVisible()
    const id = (await mockState(request)).library.docs[0].id
    const r = await page.request.delete(`/api/library/docs/${id}`)
    expect(r.ok()).toBe(true)
    await newChat(page)
    await openHistory(page, page.getByTestId('history-item').first())
    const a = page.getByTestId('assistant-msg').last()
    await expect(a.getByTestId('point').nth(1)).toContainText('你上传的《测试建筑设计规范》规定住宅楼梯梯段净宽不应小于1.00m')     // 回答文字保留
    await expect(a.getByTestId('source-deleted')).toHaveText(LIB_TEXTS.source_deleted)
    await a.getByTestId('chip-c2').click()
    const c2 = page.getByTestId('cite-card-c2')
    await expect(c2.getByTestId('source-deleted')).toHaveText(LIB_TEXTS.source_deleted)
    await expect(c2.getByTestId('quote')).toHaveCount(0)
    await expect(c2.locator('img')).toHaveCount(0)
    await expect(page.getByTestId('cite-card-c1').getByTestId('quote')).toBeVisible()
  })
})
