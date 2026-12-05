// 我的规范库项目共享：文件行共享按钮与状态、共享弹窗（新增需确认 / 只取消不需确认 / 错误码）、项目共享给我的、只读详情、本地模式隔离、问答引用上传人完整显示
import fs from 'node:fs'
import path from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { MOCK, LIB_TEXTS, ask, fastPoll, login, mockConfig, mockState, openLibrary, reset, seedLib } from '../helpers'

const ONLINE_SUBTITLE = '上传规范 PDF，确认后与官方规范库一起检索；可共享给你所在项目的成员使用。'
const LOCAL_SUBTITLE = '上传规范 PDF，确认后与官方规范库一起检索。文件只有你本人可见。'
const ONLINE_AGREEMENT = '文件仅供你本人及你共享的项目成员检索使用；请确认你有权使用该文件；系统自动识别，可能存在识别错误，引用前请核对原文。'
const LOCAL_AGREEMENT = '文件仅供你本人检索使用；请确认你有权使用该文件；系统自动识别，可能存在识别错误，引用前请核对原文。'

const SHOT_DIR = process.env.SAVE_SHARE_SCREENS_DIR || ''
async function shot(page: Page, name: string) {
  if (!SHOT_DIR) return
  fs.mkdirSync(SHOT_DIR, { recursive: true })
  await page.waitForTimeout(150)
  await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`) })
}

test.beforeEach(async ({ page, request }) => {
  await reset(request)
  await fastPoll(page)
})

test('共享按钮只在在线版可用文件上出现；有共享时显示"共享到"', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/project`, { data: {
    projects: [{ id: 'pa', name: '住宅一期' }, { id: 'pb', name: '商业综合体' }],
  } })
  await seedLib(request, [
    { name: '可用已共享.pdf', confirmed: true, info: { name: '住宅建筑设计规范', code: 'GB 50096-2011' }, shared_projects: ['pa', 'pb'] },
    { name: '可用未共享.pdf', confirmed: true, info: { name: '无障碍设计规范', code: 'GB 50763-2012' } },
    { name: '待确认规范.pdf', info: { name: '测试待确认规范', code: 'GB 59999-2020' } },
    { name: '失败规范.pdf' },
  ])
  await login(page)
  await openLibrary(page)

  await expect(page.getByTestId('lib-subtitle')).toHaveText(ONLINE_SUBTITLE)
  await expect(page.getByTestId('lib-agreement')).toHaveText(ONLINE_AGREEMENT)

  const rows = page.getByTestId('lib-doc')
  await expect(rows).toHaveCount(4)

  const sharedRow = rows.filter({ hasText: '住宅建筑设计规范' })
  await expect(sharedRow.getByTestId('lib-share-btn')).toBeVisible()
  await expect(sharedRow.getByTestId('lib-doc-shared')).toHaveText('共享到：住宅一期、商业综合体')

  const unsharedRow = rows.filter({ hasText: '无障碍设计规范' })
  await expect(unsharedRow.getByTestId('lib-share-btn')).toBeVisible()
  await expect(unsharedRow.getByTestId('lib-doc-shared')).toHaveCount(0)

  const pendingRow = rows.filter({ hasText: '测试待确认规范' })
  await expect(pendingRow.getByTestId('lib-share-btn')).toHaveCount(0)

  const failedRow = rows.filter({ hasText: '失败规范.pdf' })
  await expect(failedRow.getByTestId('lib-share-btn')).toHaveCount(0)

  await shot(page, '01_文件行_有共享与无共享')
})

test('共享弹窗：无项目提示；勾选新项目须勾确认、只取消不需确认，保存后"共享到"即时更新', async ({ page, request }) => {
  const [docId] = await seedLib(request, [
    { name: '测试规范.pdf', confirmed: true, info: { name: '民用建筑设计统一标准', code: 'GB 50352-2019' } },
  ])
  await login(page)
  await openLibrary(page)

  // 无项目时提示
  await page.getByTestId('lib-share-btn').click()
  const dlg = page.getByTestId('lib-share-dialog')
  await expect(dlg).toBeVisible()
  await expect(dlg.getByTestId('lib-share-title')).toHaveText('共享《民用建筑设计统一标准》')
  await expect(dlg.getByTestId('lib-share-desc')).toContainText('勾选的项目里，成员可以在项目窗口中检索、引用这本规范；只有你能删除、改编号或取消共享。')
  await expect(dlg.getByTestId('lib-share-empty')).toHaveText('你还没有加入任何项目')
  await expect(dlg.getByTestId('lib-share-confirm')).toHaveCount(0)
  await expect(dlg.getByTestId('lib-share-save')).toBeDisabled()
  await dlg.getByTestId('lib-share-cancel').click()
  await expect(dlg).toHaveCount(0)

  // 加入两个项目（一个所有者、一个成员）
  await request.post(`${MOCK}/__mock/project`, { data: {
    projects: [{ id: 'pa', name: '项目A' }, { id: 'pb', name: '项目B' }],
  } })
  await request.post(`${MOCK}/__mock/stage5`, { data: {
    projects: [
      { project_id: 'pa', role: 'owner', members: [{ username: 'lin_arch', role: 'owner' }] },
      { project_id: 'pb', role: 'member', members: [{ username: 'boss', role: 'owner' }, { username: 'lin_arch', role: 'member' }] },
    ],
  } })

  await page.getByTestId('lib-share-btn').click()
  await expect(dlg.getByTestId('lib-share-item-pa')).toContainText('项目A')
  await expect(dlg.getByTestId('lib-share-item-pa')).toContainText('你是所有者')
  await expect(dlg.getByTestId('lib-share-item-pb')).toContainText('项目B')
  await expect(dlg.getByTestId('lib-share-item-pb')).toContainText('你是成员')
  await expect(dlg.getByTestId('lib-share-confirm')).toHaveCount(0)
  await expect(dlg.getByTestId('lib-share-save')).toBeDisabled()

  // 新增勾选项目A与项目B：底部出现确认框，不勾不能保存
  await dlg.getByTestId('lib-share-proj-pa').check()
  await dlg.getByTestId('lib-share-proj-pb').check()
  await expect(dlg.getByTestId('lib-share-confirm')).toBeVisible()
  await expect(dlg.getByTestId('lib-share-save')).toBeDisabled()
  await dlg.getByTestId('lib-share-confirm').check()
  await expect(dlg.getByTestId('lib-share-save')).toBeEnabled()
  await shot(page, '02_共享弹窗_新增需确认')

  await dlg.getByTestId('lib-share-save').click()
  await expect(dlg).toHaveCount(0)
  await expect(page.getByTestId('lib-doc-shared')).toHaveText('共享到：项目A、项目B')

  const saves = (await mockState(request)).library.shareSaves
  expect(saves).toHaveLength(1)
  expect(saves[0]).toEqual({ doc_id: docId, project_ids: ['pa', 'pb'], confirm: true })

  // 再次打开，只取消勾选项目B：确认框不出现，直接可保存
  await page.getByTestId('lib-share-btn').click()
  await expect(dlg.getByTestId('lib-share-proj-pa')).toBeChecked()
  await expect(dlg.getByTestId('lib-share-proj-pb')).toBeChecked()
  await dlg.getByTestId('lib-share-proj-pb').uncheck()
  await expect(dlg.getByTestId('lib-share-confirm')).toHaveCount(0)
  await expect(dlg.getByTestId('lib-share-save')).toBeEnabled()
  await shot(page, '03_共享弹窗_只取消不需确认')

  await dlg.getByTestId('lib-share-save').click()
  await expect(dlg).toHaveCount(0)
  await expect(page.getByTestId('lib-doc-shared')).toHaveText('共享到：项目A')

  // 全部取消：不要求确认，保存后列表行不再显示"共享到"
  await page.getByTestId('lib-share-btn').click()
  await dlg.getByTestId('lib-share-proj-pa').uncheck()
  await expect(dlg.getByTestId('lib-share-confirm')).toHaveCount(0)
  await dlg.getByTestId('lib-share-save').click()
  await expect(dlg).toHaveCount(0)
  await expect(page.getByTestId('lib-doc-shared')).toHaveCount(0)
})

test('共享弹窗错误码中文提示：not_member / doc_not_ready / doc_not_found / confirm_required', async ({ page, request }) => {
  await request.post(`${MOCK}/__mock/project`, { data: { projects: [{ id: 'pa', name: '项目A' }] } })
  await seedLib(request, [
    { name: '测试规范.pdf', confirmed: true, info: { name: '测试规范', code: 'GB 50001-2020' } },
  ])
  await login(page)
  await openLibrary(page)

  await page.getByTestId('lib-share-btn').click()
  const dlg = page.getByTestId('lib-share-dialog')
  await dlg.getByTestId('lib-share-proj-pa').check()
  await dlg.getByTestId('lib-share-confirm').check()

  const cases: [string, string][] = [
    ['not_member', '有项目你已不在其中，请刷新后重试'],
    ['doc_not_ready', '文件还不能检索，确认后再共享'],
    ['doc_not_found', '没有这个文件，或文件已删除'],
    ['confirm_required', '新增共享项目时，请先勾选确认框'],
  ]
  for (const [code, msg] of cases) {
    await mockConfig(request, { libShareError: code })
    await dlg.getByTestId('lib-share-save').click()
    await expect(dlg.getByTestId('lib-share-error')).toHaveText(msg)
  }
})

test('"项目共享给我的"按项目分组显示，空时不显示；点名称进入只读详情并隐藏全部操作入口', async ({ page, request }) => {
  await seedLib(request, [
    { name: '我的规范.pdf', confirmed: true, info: { name: '我自己的规范', code: 'GB 50001-2020' } },
  ])
  await login(page)
  await openLibrary(page)

  // 没有共享给我的文件时，整节不显示
  await expect(page.getByTestId('lib-shared-section')).toHaveCount(0)

  // 注入共享给我的文件（两个项目）
  const now = Math.floor(Date.now() / 1000)
  await request.post(`${MOCK}/__mock/library-share`, { data: {
    shared_to_me: [
      {
        project_id: 'pa',
        name: '西湖住宅项目',
        docs: [
          { doc_id: 'shdoc001', title: '浙江省居住建筑节能设计标准', code: 'DB33/ 1015-2021', uploader: { uid: 'U002', username: 'zhangsan' }, shared_at: now - 3600 },
        ],
      },
      {
        project_id: 'pb',
        name: '钱塘商业项目',
        docs: [
          { doc_id: 'shdoc002', title: '建筑防火封堵应用技术标准', code: 'CECS 154-2023', uploader: { uid: 'U003', username: 'lisi' }, shared_at: now - 1800 },
        ],
      },
    ],
  } })

  await page.reload()
  await expect(page.getByTestId('lib-shared-section')).toBeVisible()
  await expect(page.getByTestId('lib-shared-count')).toHaveText('2 本')

  const groups = page.getByTestId('lib-shared-group')
  await expect(groups).toHaveCount(2)
  await expect(groups.nth(0).getByTestId('lib-shared-project-name')).toHaveText('西湖住宅项目')
  await expect(groups.nth(0).getByTestId('lib-shared-doc-open')).toHaveText('浙江省居住建筑节能设计标准')
  await expect(groups.nth(0).getByTestId('lib-shared-doc-code')).toHaveText('DB33/ 1015-2021')
  await expect(groups.nth(0).getByTestId('lib-shared-doc-uploader')).toHaveText('zhangsan 上传')
  await expect(groups.nth(0).getByTestId('lib-shared-doc-project')).toHaveText('西湖住宅项目')
  await shot(page, '04_项目共享给我的')

  // 点名称进入只读详情，确认不会发附图 404 请求
  const figRequests: string[] = []
  page.on('request', req => { if (/\/api\/library\/docs\/shdoc001\/figures\//.test(req.url())) figRequests.push(req.url()) })
  await groups.nth(0).getByTestId('lib-shared-doc-open').click()
  await expect(page).toHaveURL(/#\/library\/shdoc001$/)

  const detail = page.getByTestId('lib-detail')
  await expect(detail).toHaveAttribute('data-readonly', '1')
  await expect(detail.getByTestId('lib-detail-title')).toHaveText('浙江省居住建筑节能设计标准')
  await expect(detail.getByTestId('lib-shared-badge')).toHaveText('zhangsan 上传 · 共享到本项目')
  await expect(detail.getByTestId('lib-detail-code')).toHaveText('DB33/ 1015-2021')

  // 隐藏全部编辑、确认、校对、重新识别、删除、共享入口
  for (const tid of ['lib-info', 'lib-name', 'lib-code', 'lib-date', 'lib-save', 'lib-review', 'lib-confirm-box', 'lib-confirm', 'lib-reocr', 'lib-delete', 'lib-retry', 'lib-share-btn']) {
    await expect(detail.getByTestId(tid)).toHaveCount(0)
  }

  // 直接展示已识别条文（只读）且可按条文号查看
  await expect(detail.getByTestId('lib-shared-clauses')).toBeVisible()
  await expect(detail.getByTestId('lib-clauses').getByTestId('lib-clause').first()).toBeVisible()
  await shot(page, '05_只读详情')

  await detail.getByTestId('lib-find-input').fill('2.1.2')
  await detail.getByTestId('lib-find-btn').click()
  await expect(detail.getByTestId('lib-found').getByTestId('lib-clause')).toHaveCount(1)
  expect(figRequests).toHaveLength(0)

  await detail.getByTestId('lib-back').click()
  await expect(page.getByTestId('lib-shared-section')).toBeVisible()
})

test('本地模式：没有共享按钮、没有"项目共享给我的"、确认文字与页面说明保持原文字', async ({ page, request }) => {
  await reset(request, { local: true })
  await seedLib(request, [
    { name: '本地可用规范.pdf', confirmed: true, info: { name: '本地可用规范', code: 'GB 50096-2011' } },
  ])
  await request.post(`${MOCK}/__mock/library-share`, { data: {
    shared_to_me: [{ project_id: 'pa', name: '不应显示的项目', docs: [{ doc_id: 'sh1', title: '不应显示的共享规范', code: 'X', uploader: { uid: 'U2', username: 'other' }, shared_at: 1700000000 }] }],
  } })

  let sharedApiCalled = false
  page.on('request', req => { if (req.url().includes('/api/library/shared')) sharedApiCalled = true })

  await page.goto('/')
  await expect(page.getByTestId('settings-page')).toBeVisible()
  await page.getByTestId('acc-back').click()
  await openLibrary(page)
  await expect(page.getByTestId('lib-subtitle')).toHaveText(LOCAL_SUBTITLE)
  await expect(page.getByTestId('lib-agreement')).toHaveText(LOCAL_AGREEMENT)
  await expect(page.getByTestId('lib-doc')).toHaveCount(1)
  await expect(page.getByTestId('lib-share-btn')).toHaveCount(0)
  await expect(page.getByTestId('lib-doc-shared')).toHaveCount(0)
  await expect(page.getByTestId('lib-shared-section')).toHaveCount(0)
  expect(sharedApiCalled).toBe(false)
  await shot(page, '06_本地模式规范库页')
})

test('问答引用处：长上传人用户名标签与 personal_note 照后端文字完整显示且不截断', async ({ page, request }) => {
  await seedLib(request, [{ name: '测试建筑设计规范.pdf', confirmed: true }])
  await login(page)

  const longUser = '建筑设计院_一分院_建筑专业负责人_王工'
  const sharedLabel = `${longUser} 上传的文件 · 未经校对 · 时效未知`
  const sharedNote = `依据为 ${longUser} 上传的文件，未经校对，请核对原文`

  await page.route('**/api/chat/stream', async route => {
    const res = {
      session_id: 's-share-cite',
      turn_id: 901,
      turn_index: 1,
      original_question: '门宽',
      rewritten_question: '门宽',
      answer: '【简要回答】\n1. 测试要点 [c1]',
      answer_mode: 'FULL',
      route: 'REGULATION_QA',
      lead: '',
      structured: {
        kind: 'qa',
        points: [{ no: 1, text: '住宅户门净宽不应小于 0.90m', cites: ['c1'], abolished_cites: [], pending: [], personal_note: sharedNote }],
      },
      citations: [{
        citation_id: 'c1',
        standard_code: 'DB33/ 1015-2021',
        standard_name: '浙江省居住建筑节能设计标准',
        clause_id: '4.1.2',
        quote: '4.1.2 住宅户门净宽不应小于 0.90m。',
        status: '时效未知',
        mandatory: '',
        deprecation: { deprecated: false, scope: '', basis: '', date: '', note: '' },
        figures: [],
        figure_urls: [],
        related_appendices: [],
        page: '12',
        audit: 'pass',
        audit_reason: '',
        audit_note: '',
        used: true,
        tier: 'personal',
        doc_id: 'shdoc001',
        tier_labels: [sharedLabel],
      }],
      deprecation_notices: [{
        standard_code: 'GB 50096-2003',
        standard_name: '住宅设计规范',
        clause_ids: ['3.1.1'],
        scope: '整本废止',
        basis: 'GB 50096-2011',
        date: '2012-08-01',
        replacements: [],
        no_direct_match: true,
        figures: [],
        text: '该规范已整本废止',
        tier: 'personal',
        doc_id: 'shdoc001',
        tier_labels: [`${longUser} 上传的文件`],
      }],
      outline: [],
      folded_groups: [],
      folded_items: [],
      clause: null,
      search: null,
      project_info: {},
      project_updates: [],
      degraded: [],
      scope: { scope: 'all', personal_docs: 1 },
    }
    const sse = (e: string, d: unknown) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: sse('accepted', { session_id: 's-share-cite', daily_limit: 50, used_today: 1, remaining: 49, reset_at: '' }) + sse('result', res),
    })
  })

  await ask(page, '住宅户门净宽是多少')
  const a = page.getByTestId('assistant-msg').last()
  await expect(a.getByTestId('personal-note')).toHaveText(sharedNote)
  await expect(a.getByTestId('ref-c1').getByTestId('tier-tag')).toHaveText(sharedLabel)
  await expect(a.getByTestId('dep-notice').getByTestId('tier-tag')).toHaveText(`${longUser} 上传的文件`)

  await a.getByTestId('chip-c1').click()
  const card = page.getByTestId('cite-card-c1')
  const tag = card.getByTestId('tier-tag')
  await expect(tag).toHaveText(sharedLabel)
  // 确认文字不被水平截断
  const overflow = await tag.evaluate(el => el.scrollWidth > el.clientWidth + 1)
  expect(overflow).toBe(false)
})

test('废止提示标签：本人文件保持"你上传的文件"，他人共享文件显示"X 上传的文件 …"', async ({ page, request }) => {
  await seedLib(request, [{ name: '测试建筑设计规范.pdf', confirmed: true }])
  await login(page)

  await page.route('**/api/chat/stream', async route => {
    const res = {
      session_id: 's-dep-tier',
      turn_id: 902,
      turn_index: 1,
      original_question: '废止条文',
      rewritten_question: '废止条文',
      answer: '【简要回答】\n1. 测试废止条文',
      answer_mode: 'FULL',
      route: 'REGULATION_QA',
      lead: '',
      structured: {
        kind: 'qa',
        points: [{ no: 1, text: '测试废止条文', cites: [], abolished_cites: [], pending: [] }],
      },
      citations: [],
      deprecation_notices: [
        {
          standard_code: 'GB 50096-2003',
          standard_name: '住宅设计规范',
          clause_ids: ['3.1.1'],
          scope: '整本废止',
          basis: 'GB 50096-2011',
          date: '2012-08-01',
          replacements: [],
          no_direct_match: true,
          figures: [],
          text: '本人文件废止提示',
          tier: 'personal',
          doc_id: 'own001',
          tier_labels: ['你上传的文件 · 未经校对 · 时效未知'],
        },
        {
          standard_code: 'GB 50352-2005',
          standard_name: '民用建筑设计通则',
          clause_ids: ['4.1.1'],
          scope: '整本废止',
          basis: 'GB 50352-2019',
          date: '2019-10-01',
          replacements: [],
          no_direct_match: true,
          figures: [],
          text: '他人共享文件废止提示',
          tier: 'personal',
          doc_id: 'sh001',
          tier_labels: ['zhangsan 上传的文件 · 未经校对 · 时效未知'],
        },
      ],
      outline: [],
      folded_groups: [],
      folded_items: [],
      clause: null,
      search: null,
      project_info: {},
      project_updates: [],
      degraded: [],
      scope: { scope: 'all', personal_docs: 2 },
    }
    const sse = (e: string, d: unknown) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`
    await route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: sse('accepted', { session_id: 's-dep-tier', daily_limit: 50, used_today: 1, remaining: 49, reset_at: '' }) + sse('result', res),
    })
  })

  await ask(page, '查询废止条文')
  const a = page.getByTestId('assistant-msg').last()
  const notices = a.getByTestId('dep-notice')
  await expect(notices).toHaveCount(2)
  await expect(notices.nth(0).getByTestId('tier-tag')).toHaveText(LIB_TEXTS.tier_labels.personal)
  await expect(notices.nth(1).getByTestId('tier-tag')).toHaveText('zhangsan 上传的文件 · 未经校对 · 时效未知')
})
