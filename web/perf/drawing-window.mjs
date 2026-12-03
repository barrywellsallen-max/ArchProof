// 真实后端测量；所有任务编号与原始数据写到仓库外 PERF_DIR。禁止指向生产服务。
import fs from 'node:fs'
import path from 'node:path'
import { chromium, request } from '@playwright/test'

const base = process.env.PERF_URL || 'http://127.0.0.1:18786'
if (!/^http:\/\/127\.0\.0\.1:18786$/.test(base)) throw Error('仅允许隔离测量端口 18786')
const out = process.env.PERF_DIR
if (!out || path.resolve(out).startsWith(path.resolve('..'))) throw Error('PERF_DIR 必须在仓库外')
fs.mkdirSync(out, { recursive: true })
const api = await request.newContext({ baseURL: base })
const checked = async r => { if (!r.ok()) throw Error(`${r.status()} ${await r.text()}`); return r.json() }
const tasksFile = path.join(out, 'tasks.json')
let tasks = fs.existsSync(tasksFile) ? JSON.parse(fs.readFileSync(tasksFile)) : []
if (!tasks.length) {
  for (const file of ['示例图纸 D3', '示例图纸 D4']) {
    const t = await checked(await api.post('/api/drawing/check', { multipart: {
      file: { name: file, mimeType: 'application/octet-stream', buffer: fs.readFileSync(path.resolve('../tests/drawing/开发集原图', file)) },
      stair_type: '公共', project: '新建', urban: '是', building_type: '住宅', plan_ai: '0',
    } }))
    let ready
    for (let n = 0; n < 600; n++) {
      ready = await checked(await api.get(`/api/drawing/check/${t.task_id}`))
      if (!['queued', 'running'].includes(ready.status)) break
      await new Promise(r => setTimeout(r, 1000))
    }
    if (ready.status !== 'done') throw Error(JSON.stringify(ready))
    await checked(await api.post(`/api/drawing/check/${t.task_id}/confirm/skip`))
    await checked(await api.post(`/api/drawing/check/${t.task_id}/confirm`, { data: { rooms: [], doors: [], base_version: ready.latest_version } }))
    tasks.push({ file, id: t.task_id })
    fs.writeFileSync(tasksFile, JSON.stringify(tasks, null, 2))
  }
}
const browser = await chromium.launch({ headless: true })
const rows = []
for (const task of tasks) for (let repeat = 0; repeat < 3; repeat++) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  await page.addInitScript(() => {
    window.__perfLong = []
    new PerformanceObserver(l => window.__perfLong.push(...l.getEntries().map(e => ({ start: e.startTime, duration: e.duration })))).observe({ type: 'longtask', buffered: true })
  })
  await page.goto(base)
  await page.waitForTimeout(1000)
  const ready = async () => {
    await page.getByTestId('plan-canvas').waitFor({ state: 'visible', timeout: 120000 })
    await page.waitForFunction(() => {
      const imgs = [...document.querySelectorAll('[data-testid="canvas-tile"] img')]
      return imgs.length > 0 && imgs.every(i => i.complete)
    }, null, { timeout: 120000 })
    await page.evaluate(() => Promise.all([...document.querySelectorAll('[data-testid="canvas-tile"] img')].filter(i => i.naturalWidth > 0).map(i => i.decode().catch(() => {}))))
    await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))
  }
  const measure = async (scene, act) => {
    await page.evaluate(() => { performance.clearResourceTimings(); window.__perfLong = [] })
    const start = await page.evaluate(() => performance.now())
    await act()
    await ready()
    const firstTiles = await page.evaluate(() => performance.now()) - start
    // 一次真实控件操作与两帧提交作为交互代理，不把固定等待计入耗时。
    await page.getByTestId('canvas-zoom-in').click()
    await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))
    const interactive = await page.evaluate(() => performance.now()) - start
    // 仅补齐资源记录；网络静默等待不计入上面的绘制与交互代理耗时。
    await page.waitForLoadState('networkidle')
    const entries = await page.evaluate(() => ({ resources: performance.getEntriesByType('resource').map(e => ({ url: e.name, ttfb: e.responseStart - e.requestStart, bytes: e.encodedBodySize, duration: e.duration })), long: window.__perfLong }))
    const backend = []
    for (const url of [...new Set(entries.resources.map(x => x.url).filter(x => x.includes('/api/') || x.includes('/figures/')))]) {
      const a = performance.now(); const r = await api.get(url); await r.body()
      backend.push({ url, status: r.status(), duration: performance.now() - a })
    }
    rows.push({ file: task.file, repeat, scene, firstTiles, interactive, ...entries, backend })
    fs.writeFileSync(path.join(out, `${process.env.PERF_LABEL || 'before'}.json`), JSON.stringify(rows, null, 2))
    console.log(task.file, repeat, scene, Math.round(firstTiles), Math.round(interactive))
  }
  await measure('A', () => page.evaluate(id => { location.hash = `/drawing/${id}` }, task.id))
  await page.evaluate(() => { location.hash = '/chat' }); await page.waitForTimeout(300)
  await measure('B', () => page.evaluate(id => { location.hash = `/drawing/${id}` }, task.id))
  await measure('C', async () => {
    await page.getByTestId('version-bar').getByRole('tab').first().click()
    const layout = page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/layout') && new URL(r.url()).searchParams.get('version') === '0')
    await page.getByTestId('version-0').click()
    await layout
  })
  await measure('D', async () => {
    const b = await page.getByTestId('plan-canvas').boundingBox()
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2); await page.mouse.wheel(0, -120)
    await page.mouse.down(); await page.mouse.move(b.x + b.width / 2 + 80, b.y + b.height / 2 + 40, { steps: 8 }); await page.mouse.up()
  })
  await page.close()
}
await browser.close(); await api.dispose()
