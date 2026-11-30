// G2–G4：规则来自接口、居中布局与长文件名。
import { expect, test } from '@playwright/test'
import { login, reset, openDrawingPage, seedDrawing } from '../helpers'
test('规则弹层、居中表单和超长标题', async ({ page, request }) => {
 await reset(request); await login(page)
 await expect(page.getByTestId('open-drawing-rules')).toHaveCount(0)
 await openDrawingPage(page)
 const data = await (await page.request.get('/api/drawing/rules')).json()
 const entry = page.getByTestId('open-drawing-rules')
 await expect(entry).toContainText(`图纸审查规则 ${data.rules.length} 条`)
 await expect(page.getByTestId('rule-row')).toHaveCount(0)
 await entry.click()
 await expect(page.getByTestId('rule-row')).toHaveCount(data.rules.length)
 for (const r of data.rules) await expect(page.getByTestId('rules-dialog')).toContainText(r.name)
 await page.keyboard.press('Escape')
 const [col, body] = await Promise.all([page.locator('.upload-column').boundingBox(), page.getByTestId('drawing-upload').boundingBox()])
 expect(Math.abs(col!.x + col!.width / 2 - body!.x - body!.width / 2)).toBeLessThan(2)
 const name = '（示例图号~105、201~203、301）平面、立面、剖面1'.repeat(4) + '.dwg'
 const id = await seedDrawing(request, { name })
 await page.goto(`/#/drawing/${id}`)
 const title = page.getByTestId('result-file')
 await expect(title).toHaveAttribute('title', name)
 expect(await title.evaluate(e => { const s = getComputedStyle(e); return s.whiteSpace === 'nowrap' && s.textOverflow === 'ellipsis' && e.scrollWidth > e.clientWidth })).toBe(true)
})
