// 新结果的全部短句来自开发集 D2 的真实规则输出；旧结果回退见 result-card-tidy。
import fs from 'node:fs'
import { expect, test } from '@playwright/test'
import { fastPoll, login, mockConfig, reset, seedDrawing, toIssues } from '../helpers'
const real: { source: string; rows: Record<string, { brief: string; notes: string[]; finding: string }> } = JSON.parse(fs.readFileSync('e2e/fixtures/finding-brief-real.json', 'utf8'))
const shots = '../eval/results/ui_screens_短结论_20261204_0150'
const explanation = '请结合门的用途，核对图中标注尺寸与实际通行净宽是否一致。'
test.beforeEach(async ({ page, request }) => { await reset(request); await fastPoll(page) })
for (const multi of [false, true]) test(`真实短结论、来源与全文，标题无核对前缀：${multi ? '多处' : '单处'}`, async ({ page, request }) => {
  if (multi) await mockConfig(request, { merge: true })
  const id = await seedDrawing(request, { name: real.source, status: 'done' })
  await login(page)
  await page.route(`**/api/drawing/check/${id}`, async route => {
    const response = await route.fetch(); const data = await response.json()
    const add = (node: any) => {
      if (!node || typeof node !== 'object') return
      const value = real.rows[node.anno?.code]
      if (value) { Object.assign(node, { brief: value.brief, notes: value.notes }); Object.assign(node.anno, { brief: value.brief, notes: value.notes }) }
      for (const child of Object.values(node)) if (child && typeof child === 'object') add(child)
    }
    add(data.result); await route.fulfill({ response, json: data })
  })
  let code = '', finding = '', brief = '', notes: string[] = []
  await page.route('**/api/drawing/check/*/annotations*', async route => {
    const response = await route.fetch(); const data = await response.json()
    for (const r of data.rows) {
      const value = real.rows[r.code]
      expect(value, `真实夹具没有 ${r.code}`).toBeTruthy()
      Object.assign(r, { brief: value.brief, notes: value.notes })
      expect(r.brief).not.toMatch(/^(请核对|需核对)/)
    }
    const merged = data.pages.flatMap((p: { marks: any[] }) => p.marks).filter((m: { members?: unknown[] }) => m.members && m.members.length > 1)
    const row = data.rows.find((r: { code: string; rule_id: string; status: string; group: string; page_id: string }) => r.rule_id === 'R4' && r.status === '需核对' && r.page_id && (multi ? merged.some((m: { code: string; members: { code: string }[] }) => m.code === r.group && m.members.some(x => x.code === r.code)) && data.rows.find((x: { group: string }) => x.group === r.group).code === r.code : data.rows.filter((x: { group: string }) => x.group === r.group).length === 1))
    expect(row, '需要可展示的真实单处/合成多处批注').toBeTruthy()
    code = row.code; ({ finding, brief, notes } = real.rows[code])
    for (const r of data.rows.filter((x: { group: string }) => x.group === row.group)) Object.assign(r, { line2: explanation, line2_source: 'AI' })
    await route.fulfill({ response, json: data })
  })
  await page.goto(`/#/drawing/${id}`); await toIssues(page)
  await page.getByTestId('list-group-toggle-需核对').click()
  for (const title of await page.getByTestId('list-conclusion').allTextContents()) expect(title.trim()).not.toMatch(/^(请核对|需核对)/)
  const target = page.locator(`[data-testid="list-item"][data-code="${code}"]`)
  await target.locator('.il-main').click()
  await expect(target.getByTestId('list-conclusion')).toHaveText(brief)
  await expect(target.getByTestId('conclusion-ai')).toHaveText(explanation)
  const pop = page.getByTestId('anno-pop')
  await expect(pop.getByTestId('pop-line2')).toHaveText(brief)
  if (multi) { await expect(pop.getByTestId('pop-count')).toBeVisible(); await expect(pop.getByTestId('pop-members')).toBeVisible() }
  expect((await pop.getByTestId('pop-line2').innerText()).trim()).not.toMatch(/^(请核对|需核对)/)
  for (const tag of notes) {
    await expect(target.getByTestId('conclusion-notes')).toContainText(tag)
    await expect(pop.getByTestId('conclusion-notes')).toContainText(tag)
  }
  fs.mkdirSync(shots, { recursive: true })
  await page.screenshot({ path: `${shots}/浮窗_${multi ? '多处' : '单处'}.png` })
  if (!multi) {
    await target.getByTestId('finding-toggle').click()
    await expect(target.getByTestId('finding-full')).toHaveText(finding)
    await page.screenshot({ path: `${shots}/问题清单展开.png` })
  }
})
