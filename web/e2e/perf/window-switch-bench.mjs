// 左栏切换窗口性能测量脚本（真实后端 + 临时 SQLite 库 + vite preview，不碰 8080 与正式库）。
// 使用 preview 前必须先 npm run build；PERF_DIST_DIR 指向外部构建时，也必须先构建该目录并记录源提交。
// 用法（在 web/ 目录下）：
//   npm run build
//   node e2e/perf/window-switch-bench.mjs [--runs 3] [--api-port 8097] [--web-port 4310]
// 环境变量：
//   E2E_PYTHON     Python 可执行文件路径（缺省时自动查工作区 .venv）
//   LIBREDWG_DIR   LibreDWG 二进制目录（缺省时查工作区 tools/libredwg；缺失时只测 A、B）
//   PERF_DWG_PATH  指定用于窗口 C 的 DWG 文件（缺省时取 tests/drawing/开发集原图/ 首个 .dwg）
import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from '@playwright/test'

const here = path.dirname(fileURLToPath(import.meta.url))
const webDir = path.resolve(here, '../..')
const root = path.resolve(webDir, '..')

function parseArgs(argv) {
  const out = { runs: 3, apiPort: 8097, webPort: 4310, dwg: process.env.PERF_DWG_PATH || '', trace: false }
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i]
    const v = argv[i + 1]
    if (k === '--runs' && v) { out.runs = Math.max(1, Number(v) || 3); i++ }
    else if (k === '--api-port' && v) { out.apiPort = Number(v) || 8097; i++ }
    else if (k === '--web-port' && v) { out.webPort = Number(v) || 4310; i++ }
    else if (k === '--dwg' && v) { out.dwg = v; i++ }
    else if (k === '--trace') { out.trace = true }
  }
  return out
}

const args = parseArgs(process.argv.slice(2))
const py = process.env.E2E_PYTHON
  || [path.join(root, '.venv/Scripts/python.exe'), path.join(root, '.venv/bin/python')].find(p => fs.existsSync(p))
  || 'python3'

const libredwgDir = process.env.LIBREDWG_DIR
  || [path.join(root, 'tools/libredwg')].find(p => fs.existsSync(p))
  || ''

function findSampleDwg() {
  if (args.dwg && fs.existsSync(args.dwg)) return path.resolve(args.dwg)
  const dir = path.join(root, 'tests/drawing/开发集原图')
  if (!fs.existsSync(dir)) return ''
  const files = fs.readdirSync(dir).filter(f => /\.dwg$/i.test(f)).sort()
  if (!files.length) return ''
  return path.join(dir, files[0])
}

function hasLibreDwg(dir) {
  if (!dir || !fs.existsSync(dir)) return false
  return fs.existsSync(path.join(dir, 'dwgread.exe')) || fs.existsSync(path.join(dir, 'dwgread'))
}

async function waitHttp(url, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs
  let lastErr = ''
  while (Date.now() < deadline) {
    try {
      const r = await fetch(url)
      if (r.ok) return
      lastErr = `HTTP ${r.status}`
    } catch (e) {
      lastErr = e instanceof Error ? e.message : String(e)
    }
    await new Promise(r => setTimeout(r, 250))
  }
  throw new Error(`等待服务就绪超时 (${url}): ${lastErr}`)
}

function killProc(p) {
  if (!p || p.exitCode !== null) return
  try {
    if (process.platform === 'win32') {
      spawnSync('taskkill', ['/pid', String(p.pid), '/T', '/F'], { stdio: 'ignore' })
    } else {
      p.kill('SIGTERM')
    }
  } catch { /* 忽略 */ }
}

const USER = 'perf_arch'
const PASS = 'PerfPass2026!'
const SID_A = 'perf-qa-session-a'
const SID_B = 'perf-qa-session-b'
const SID_C = 'perf-drawing-session-c'
const TITLE_A = '窗口A：住宅楼梯与防火间距'
const TITLE_B = '窗口B：消防电梯与高层疏散'
const PROJ_NAME = '性能测试住宅项目'

function seedTempDb(dbPath, env) {
  const pyCode = `
import json, os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
db_path = Path(sys.argv[2])
sys.path.insert(0, str(root))
os.environ["AGENT_DB"] = str(db_path)
from agent import auth, store, drawing_api
store.DB_PATH = db_path
auth.init()
drawing_api.init()
auth.create_user("perf_member", "PerfPass2026!", secq="你第一份工作所在的设计院叫什么？", secq_answer="测试院")
u = auth.create_user(${JSON.stringify(USER)}, ${JSON.stringify(PASS)}, secq="你第一份工作所在的设计院叫什么？", secq_answer="测试院")
fixtures = [d["response"] for d in json.loads((root / "web/e2e/fixtures/smoke.json").read_text(encoding="utf-8"))]

def seed_qa(sid, title, tag, proj_info, base_t):
    store.get_session(sid, owner=u["uid"])
    idxs = [1, 5, 6, 8, 9, 12]
    for i, fidx in enumerate(idxs):
        resp = json.loads(json.dumps(fixtures[fidx % len(fixtures)]))
        q = f"[{tag}-{i+1}] {title} 第{i+1}轮问题"
        tid, ti = store.add_turn(sid, {
            "user_message": q,
            "rewritten": resp.get("rewritten_question", q),
            "route": resp.get("route", "DIRECT_RETRIEVAL"),
            "answer_mode": resp.get("answer_mode", "FULL"),
            "answer": resp.get("answer", ""),
            "tools": resp.get("tools", []),
            "citations": resp.get("citations", []),
            "stages": {"total_ms": 1200},
            "tokens": 2000,
            "project": proj_info,
            "result": {"degraded": []},
            "invite_code": u["uid"],
        })
        resp.update(session_id=sid, turn_id=tid, turn_index=ti, original_question=q, project_info=proj_info)
        store.save_full_result(tid, resp)
    with store._lock, store._conn() as c:
        c.execute("UPDATE sessions SET title=?, project_json=?, updated_at=? WHERE id=?",
                  (title, json.dumps(proj_info, ensure_ascii=False), base_t, sid))

now = time.time()
seed_qa(${JSON.stringify(SID_A)}, ${JSON.stringify(TITLE_A)}, "窗口A", {"建筑类型": "住宅", "层数": 18, "建筑高度": 54}, now - 120)
seed_qa(${JSON.stringify(SID_B)}, ${JSON.stringify(TITLE_B)}, "窗口B", {"建筑类型": "高层住宅", "层数": 27, "建筑高度": 80}, now - 60)
print(json.dumps({"uid": u["uid"]}))
`
  const r = spawnSync(py, ['-c', pyCode, root, dbPath], { cwd: root, env, encoding: 'utf8' })
  if (r.status !== 0) {
    throw new Error(`初始化临时库失败:\n${r.stderr || r.stdout}`)
  }
}

async function prepareProjectAndDrawing(apiBase, dwgPath, canDraw) {
  const loginRes = await fetch(`${apiBase}/api/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: USER, password: PASS }),
  })
  if (!loginRes.ok) throw new Error(`登录失败: ${loginRes.status} ${await loginRes.text()}`)
  const setCookie = loginRes.headers.get('set-cookie') || ''
  const cookie = setCookie.split(';')[0]
  if (!cookie) throw new Error('登录未返回 session_token Cookie')

  // 建立性能测试项目并写入 3 条项目记忆，用于测项目编辑弹窗「项目记忆」标签二次打开耗时
  const projRes = await fetch(`${apiBase}/api/projects`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Cookie: cookie },
    body: JSON.stringify({ name: PROJ_NAME, info: { 建筑类型: '住宅', 层数: 18, 建筑高度: 54 } }),
  })
  if (!projRes.ok) throw new Error(`创建测试项目失败: ${projRes.status} ${await projRes.text()}`)
  const proj = await projRes.json()
  const projectId = proj.id

  const sampleMems = [
    { category: '项目事实', text: '户门均按防盗门考虑，净宽不小于 950mm' },
    { category: '检查范围', text: '本市阳台按半面积计入建筑面积' },
    { category: '回答偏好', text: '无名暗间优先核对为管井或储藏室' },
  ]
  for (const m of sampleMems) {
    const mr = await fetch(`${apiBase}/api/projects/${encodeURIComponent(projectId)}/memories`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Cookie: cookie },
      body: JSON.stringify(m),
    })
    if (!mr.ok) throw new Error(`写入项目记忆失败: ${mr.status} ${await mr.text()}`)
  }

  if (!canDraw) {
    return { projectId, cookie, drawing: null }
  }

  // 建立空会话后再上传，与前端 ensureDrawingSession 流程一致
  const initRes = await fetch(`${apiBase}/api/session/${SID_C}/project`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', Cookie: cookie },
    body: JSON.stringify({}),
  })
  if (!initRes.ok) throw new Error(`初始化图纸会话失败: ${initRes.status} ${await initRes.text()}`)

  const form = new FormData()
  const buf = fs.readFileSync(dwgPath)
  form.append('file', new Blob([buf]), path.basename(dwgPath))
  form.append('session_id', SID_C)
  form.append('stair_type', '公共')
  form.append('project', '新建')
  form.append('urban', '是')
  form.append('building_type', '住宅')
  form.append('building_height_m', '54')
  form.append('plan_ai', '0')

  const upRes = await fetch(`${apiBase}/api/drawing/check`, {
    method: 'POST',
    headers: { Cookie: cookie },
    body: form,
  })
  if (!upRes.ok) throw new Error(`上传测试图纸失败: ${upRes.status} ${await upRes.text()}`)
  const up = await upRes.json()
  const taskId = up.task_id

  const deadline = Date.now() + 180_000
  let task = null
  while (Date.now() < deadline) {
    const r = await fetch(`${apiBase}/api/drawing/check/${encodeURIComponent(taskId)}`, { headers: { Cookie: cookie } })
    if (!r.ok) throw new Error(`轮询图纸任务失败: ${r.status}`)
    task = await r.json()
    if (task.status === 'done') break
    if (task.status === 'failed' || task.status === 'timeout') {
      throw new Error(`图纸任务失败: ${task.status} ${task.error || ''}`)
    }
    await new Promise(res => setTimeout(res, 500))
  }
  if (!task || task.status !== 'done') throw new Error('等待图纸任务完成超时')

  if (task.confirm?.status === 'pending') {
    const skipRes = await fetch(`${apiBase}/api/drawing/check/${encodeURIComponent(taskId)}/confirm/skip`, {
      method: 'POST',
      headers: { Cookie: cookie },
    })
    if (!skipRes.ok) throw new Error(`跳过确认失败: ${skipRes.status} ${await skipRes.text()}`)
  }

  const memberRes = await fetch(`${apiBase}/api/projects/${projectId}/members`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Cookie: cookie }, body: JSON.stringify({ username: 'perf_member' }),
  })
  if (!memberRes.ok) throw new Error('添加成员失败: ' + await memberRes.text())
  const moveRes = await fetch(`${apiBase}/api/session/${SID_C}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', Cookie: cookie }, body: JSON.stringify({ project_id: projectId, info_choice: 'keep' }),
  })
  if (!moveRes.ok) throw new Error('移动图纸失败: ' + await moveRes.text())
  for (let v = 0; v < 5; v++) {
    const r = await fetch(`${apiBase}/api/drawing/check/${taskId}/recheck`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Cookie: cookie }, body: JSON.stringify({ building: { building_height_m: 50 + v } }),
    })
    if (!r.ok) throw new Error('重新判定失败: ' + await r.text())
    task = await r.json()
  }
  console.log('[perf] 共享项目两名成员，判定版本=' + task.version)
  // 给图纸 C 写入一条核对口径，使结果页右上卡片出现「查看口径」标签
  let hasCheckRule = false
  const layoutRes = await fetch(`${apiBase}/api/drawing/check/${encodeURIComponent(taskId)}/layout`, { headers: { Cookie: cookie } })
  if (layoutRes.ok) {
    const layout = await layoutRes.json()
    const rooms = Array.isArray(layout?.rooms) ? layout.rooms : []
    const candidate = rooms.find(r => r.category === '未识别' || !r.name) || rooms[0]
    if (candidate?.object_id) {
      const targetCat = candidate.category === '设备/管井' ? '储藏室' : '设备/管井'
      const ruleRes = await fetch(`${apiBase}/api/drawing/check/${encodeURIComponent(taskId)}/check-rules`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Cookie: cookie },
        body: JSON.stringify({
          object_id: candidate.object_id,
          category: targetCat,
          scope: 'series',
          confirm_fail: true,
        }),
      })
      if (ruleRes.ok) hasCheckRule = true
      else console.log(`[perf] 写入核对口径未成功: ${ruleRes.status} ${await ruleRes.text()}`)
    }
  }

  return { projectId, cookie, drawing: { taskId, cookie, fileName: path.basename(dwgPath), hasCheckRule } }
}

async function runOne(browser, webBase, hasDrawing, projectId, hasCheckRule) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' })
  const page = await ctx.newPage()
  const reqs = []
  let tracking = false
  page.on('request', req => {
    if (!tracking) return
    const u = new URL(req.url())
    if (u.pathname.startsWith('/api/')) {
      reqs.push({ method: req.method(), path: u.pathname + u.search, start: performance.now(), status: 0, ms: 0 })
    }
  })
  page.on('requestfinished', async req => {
    if (!tracking) return
    const u = new URL(req.url())
    const key = u.pathname + u.search
    const item = [...reqs].reverse().find(x => x.path === key && x.status === 0)
    if (item) {
      const resp = await req.response().catch(() => null)
      item.status = resp?.status() ?? -1
      item.ms = Math.round(performance.now() - item.start)
    }
  })

  await page.goto(webBase)
  await page.getByTestId('username-input').fill(USER)
  await page.getByTestId('password-input').fill(PASS)
  await page.getByTestId('login-submit').click()
  await page.getByTestId('chat-page').waitFor({ state: 'visible' })
  await page.locator(`[data-sid="${SID_A}"]`).waitFor({ state: 'visible' })
  await page.locator(`[data-sid="${SID_B}"]`).waitFor({ state: 'visible' })
  if (hasDrawing) {
    await page.locator(`[data-sid="${SID_C}"]`).waitFor({ state: 'visible' })
  }
  // 等首屏附带请求稳定
  await page.waitForTimeout(300)

  const steps = hasDrawing
    ? [
        { label: '3. 首次 C(图纸)', kind: 'drawing', sid: SID_C },
        { label: '1. 首次 A', kind: 'qa', sid: SID_A, marker: '[窗口A-1]' },
        { label: '2. 首次 B', kind: 'qa', sid: SID_B, marker: '[窗口B-1]' },
        { label: '7. 切回 C(图纸)', kind: 'drawing', sid: SID_C },
        { label: '4. 切回 A', kind: 'qa', sid: SID_A, marker: '[窗口A-1]' },
        { label: '5. 切回 B', kind: 'qa', sid: SID_B, marker: '[窗口B-1]' },
        { label: '6. 新建窗口', kind: 'new' },
        { label: '8. 切回 A', kind: 'qa', sid: SID_A, marker: '[窗口A-1]' },
      ]
    : [
        { label: '1. 首次 A', kind: 'qa', sid: SID_A, marker: '[窗口A-1]' },
        { label: '2. 首次 B', kind: 'qa', sid: SID_B, marker: '[窗口B-1]' },
        { label: '3. 切回 A', kind: 'qa', sid: SID_A, marker: '[窗口A-1]' },
        { label: '4. 切回 B', kind: 'qa', sid: SID_B, marker: '[窗口B-1]' },
        { label: '5. 新建窗口', kind: 'new' },
        { label: '6. 切回 A', kind: 'qa', sid: SID_A, marker: '[窗口A-1]' },
      ]
  if (projectId) {
    steps.push(
      { label: '9. 首次 项目编辑记忆', kind: 'pf-memory', projectId },
      { label: '10. 二次 项目编辑记忆', kind: 'pf-memory', projectId },
    )
  }
  if (hasDrawing && hasCheckRule) {
    steps.push(
      { label: '11. 首次 查看口径', kind: 'rules-tab', sid: SID_C, first: true },
      { label: '12. 二次 查看口径', kind: 'rules-tab', sid: SID_C, first: false },
    )
  }

  const results = []
  for (const step of steps) {
    reqs.length = 0
    await page.evaluate((marker) => {
      window.__perfSawLoading = !!document.querySelector('[data-testid="window-loading"]')
      window.__perfClickT0 = 0
      window.__perfMutAt = 0
      window.__perfEvents = []
      window.__perfObs?.disconnect()
      window.__perfObs = new MutationObserver(() => {
        if (document.querySelector('[data-testid="window-loading"], [data-testid="pf-loading"], [data-testid="mem-loading"]')) {
          window.__perfSawLoading = true
        }
        if (marker && !window.__perfMutAt) {
          const nodes = document.querySelectorAll('[data-testid="user-msg"]')
          if (nodes.length >= 6 && (nodes[0].textContent || '').includes(marker)) {
            window.__perfMutAt = performance.now()
          }
        }
      })
      window.__perfObs.observe(document.body, { childList: true, subtree: true })
      if (!window.__perfClickHooked) {
        window.__perfClickHooked = true
        document.addEventListener('click', () => { window.__perfClickT0 = performance.now(); window.__perfEvents.push(['click', 0]) }, true)
        window.addEventListener('hashchange', () => {
          if (window.__perfClickT0) window.__perfEvents.push(['hashchange', Math.round(performance.now() - window.__perfClickT0)])
        })
        try {
          new PerformanceObserver(list => {
            if (!window.__perfClickT0) return
            for (const e of list.getEntries()) {
              window.__perfEvents.push(['longtask', Math.round(e.startTime - window.__perfClickT0), Math.round(e.duration)])
            }
          }).observe({ entryTypes: ['longtask'] })
        } catch { /* 忽略 */ }
      }
    }, step.marker || '')

    tracking = true
    const t0 = performance.now()
    let clickDoneMs = 0
    let interactiveMs = null
    let contentMs = null

    if (step.kind === 'qa') {
      await page.locator(`[data-sid="${step.sid}"] button`).click()
      clickDoneMs = Math.round(performance.now() - t0)
      await page.waitForFunction(
        (marker) => {
          const nodes = document.querySelectorAll('[data-testid="user-msg"]')
          return nodes.length >= 6 && (nodes[0].textContent || '').includes(marker)
        },
        step.marker,
        { timeout: 15_000 },
      )
      contentMs = Math.round(performance.now() - t0)
      await page.getByTestId('input').fill('交互检查')
      interactiveMs = Math.round(performance.now() - t0)
      await page.getByTestId('input').fill('')
    } else if (step.kind === 'drawing') {
      await page.locator(`[data-sid="${step.sid}"] button`).click()
      clickDoneMs = Math.round(performance.now() - t0)
      await page.waitForFunction(
        () => {
          const stage = document.querySelector('[data-testid="canvas-stage"]')
          if (!stage) return false
          const r = stage.getBoundingClientRect()
          return r.width > 0 && r.height > 0
        },
        null,
        { timeout: 20_000 },
      )
      const visibleMs = performance.now() - t0
      const inPageMs = await page.evaluate(() => window.__perfClickT0 ? Math.round(performance.now() - window.__perfClickT0) : -1)
      await page.waitForFunction(
        () => {
          const split = document.querySelector('[data-testid="drawing-split"]')
          return !!split && !split.hasAttribute('inert')
        },
        null,
        { timeout: 20_000 },
      )
      await page.getByTestId('revision-1').click()
      await page.getByTestId('version-switch').waitFor({ state: 'visible' })
      interactiveMs = Math.round(performance.now() - t0)
      await page.getByTestId('revision-1').click()
      // 给图块和后台校验一点落盘时间，让首次 C 完整就绪
      await page.waitForTimeout(300)
      const sawLoading = await page.evaluate(() => {
        window.__perfObs?.disconnect()
        return !!window.__perfSawLoading
      })
      tracking = false
      results.push({
        label: step.label,
        ms: Math.round(visibleMs),
        clickDoneMs,
        inPageMs,
        interactiveMs,
        sawLoading,
        reqCount: reqs.length,
        reqs: reqs.map(x => `${x.method} ${x.path} (${x.status}, ${x.ms}ms)`),
      })
      continue
    } else if (step.kind === 'new') {
      await page.getByTestId('new-chat').click()
      clickDoneMs = Math.round(performance.now() - t0)
      await page.getByTestId('empty-hello').waitFor({ state: 'visible', timeout: 15_000 })
    } else if (step.kind === 'pf-memory') {
      // 先右键左栏项目标题打开菜单，再从点击「项目编辑」开始计时
      tracking = false
      const projTitle = page.locator(`[data-pid="${step.projectId}"] [data-testid="sb-project-title"]`)
      await projTitle.click({ button: 'right' })
      await page.getByTestId('ctx-project-edit').waitFor({ state: 'visible', timeout: 5_000 })
      reqs.length = 0
      await page.evaluate(() => { window.__perfSawLoading = false; window.__perfClickT0 = 0 })
      tracking = true
      const pt0 = performance.now()
      await page.getByTestId('ctx-project-edit').click()
      await page.getByTestId('pf-tab-memory').waitFor({ state: 'visible', timeout: 10_000 })
      await page.getByTestId('pf-tab-memory').click()
      clickDoneMs = Math.round(performance.now() - pt0)
      await page.getByTestId('mem-item').first().waitFor({ state: 'visible', timeout: 10_000 })
      const visibleMs = Math.round(performance.now() - pt0)
      await page.waitForTimeout(300)
      const sawLoading = await page.evaluate(() => {
        window.__perfObs?.disconnect()
        return !!window.__perfSawLoading
      })
      tracking = false
      // 关闭弹窗准备下一步
      await page.keyboard.press('Escape')
      await page.getByTestId('project-form-dialog').waitFor({ state: 'hidden', timeout: 5_000 })
      results.push({
        label: step.label,
        ms: visibleMs,
        clickDoneMs,
        inPageMs: visibleMs,
        mutMs: null,
        events: [],
        interactiveMs: null,
        sawLoading,
        reqCount: reqs.length,
        reqs: reqs.map(x => `${x.method} ${x.path} (${x.status}, ${x.ms}ms)`),
      })
      continue
    } else if (step.kind === 'rules-tab') {
      // 确保停在图纸窗口 C 的问题清单标签，再测点开「查看口径」标签到规则条目出现
      tracking = false
      if (step.first) {
        await page.locator(`[data-sid="${step.sid}"] button`).click()
        await page.getByTestId('tab-rules').waitFor({ state: 'visible', timeout: 15_000 })
      } else {
        await page.getByTestId('tab-issues').click()
        await page.waitForTimeout(100)
      }
      reqs.length = 0
      await page.evaluate(() => { window.__perfSawLoading = false; window.__perfClickT0 = 0 })
      tracking = true
      const rt0 = performance.now()
      await page.getByTestId('tab-rules').click()
      clickDoneMs = Math.round(performance.now() - rt0)
      await page.getByTestId('rule-bar-rule').first().waitFor({ state: 'visible', timeout: 10_000 })
      const visibleMs = Math.round(performance.now() - rt0)
      await page.waitForTimeout(200)
      const sawLoading = await page.evaluate(() => {
        window.__perfObs?.disconnect()
        return !!window.__perfSawLoading
      })
      tracking = false
      results.push({
        label: step.label,
        ms: visibleMs,
        clickDoneMs,
        inPageMs: visibleMs,
        mutMs: null,
        events: [],
        interactiveMs: null,
        sawLoading,
        reqCount: reqs.length,
        reqs: reqs.map(x => `${x.method} ${x.path} (${x.status}, ${x.ms}ms)`),
      })
      continue
    }

    const visibleMs = contentMs ?? Math.round(performance.now() - t0)
    const { inPageMs, mutMs, events } = await page.evaluate(() => ({
      inPageMs: window.__perfClickT0 ? Math.round(performance.now() - window.__perfClickT0) : -1,
      mutMs: window.__perfClickT0 && window.__perfMutAt ? Math.round(window.__perfMutAt - window.__perfClickT0) : -1,
      events: window.__perfEvents || [],
    }))
    // 等待可能异步发生的后台校验或晚到的 loading 闪现（450ms 足够观察 300ms 延迟提示）
    await page.waitForTimeout(450)
    const sawLoading = await page.evaluate(() => {
      window.__perfObs?.disconnect()
      return !!window.__perfSawLoading
    })
    tracking = false
    results.push({
      label: step.label,
      ms: visibleMs,
      clickDoneMs,
      inPageMs,
      mutMs,
      events,
      interactiveMs,
      sawLoading,
      reqCount: reqs.length,
      reqs: reqs.map(x => `${x.method} ${x.path} (${x.status}, ${x.ms}ms)`),
    })
  }


  // 用户工作跨窗口：图纸修改用真实 recheck 接口，检索只替换浏览器 SSE 传输，不调用模型。
  if (hasDrawing) {
    const mark = async (label, action, ready) => {
      const t = performance.now()
      await action()
      await ready()
      const ms = Math.round(performance.now() - t)
      results.push({ label, ms, interactiveMs: ms, clickDoneMs: ms, inPageMs: ms, sawLoading: await page.getByTestId('window-loading').count() > 0, reqCount: 0, reqs: [] })
    }
    await page.locator(`[data-sid="${SID_C}"] button`).click()
    const taskPath = new URL(page.url()).hash.replace('#/drawing/', '')
    const oldVersion = Number(await page.getByTestId('revision-1').textContent().then(t => t.match(/修正(\d+)/)?.[1] || '0'))
    let updateDone = false
    const update = page.request.post(`${webBase}/api/drawing/check/${taskPath}/recheck`, { data: { building: { building_height_m: 56 } } }).then(async r => {
      if (!r.ok()) throw new Error('后台重新判定失败: ' + await r.text())
      updateDone = true
      return r.json()
    })
    let streamAborted = false
    page.on('requestfailed', r => { if (r.url().includes('/chat/stream')) streamAborted = true })
    await page.route('**/api/chat/stream', async r => {
      const body = r.request().postDataJSON()
      const fixtures = JSON.parse(fs.readFileSync(path.join(root, 'web/e2e/fixtures/smoke.json'), 'utf8'))
      const res = structuredClone(fixtures[1].response)
      res.session_id = body.session_id
      res.turn_id = 99001
      res.turn_index = 7
      res.original_question = body.message
      await new Promise(resolve => setTimeout(resolve, 1800))
      await r.fulfill({ contentType: 'text/event-stream', body: 'event: stage\ndata: {"stage":"retrieve","status":"start"}\n\nevent: result\ndata: ' + JSON.stringify(res) + '\n\n' }).catch(() => { streamAborted = true })
    })
    await mark('13. 修改中切到 A', () => page.locator(`[data-sid="${SID_A}"] button`).click(), () => page.getByTestId('input').fill('后台工作测试'))
    await page.getByTestId('send').click()
    await page.getByTestId('progress').waitFor({ state: 'visible' })
    await mark('14. 生成中切到 B', () => page.locator(`[data-sid="${SID_B}"] button`).click(), () => page.getByTestId('input').fill('仍可输入'))
    await mark('15. 生成中切回 A', () => page.locator(`[data-sid="${SID_A}"] button`).click(), () => page.getByTestId('input').waitFor({ state: 'visible' }))
    await page.waitForTimeout(2100)
    const qaDone = await page.getByTestId('assistant-msg').count() === 7
    await update
    await mark('16. 修改后切回 C', () => page.locator(`[data-sid="${SID_C}"] button`).click(), async () => {
      await page.getByTestId('revision-1').click()
      await page.getByTestId('version-switch').waitFor({ state: 'visible' })
      await page.getByTestId('revision-1').click()
    })
    console.log('[perf] 后台工作结果: ' + JSON.stringify({ updateDone, qaDone, streamAborted, oldVersion }))
    await page.unrouteAll({ behavior: 'wait' })
    await page.evaluate(() => { window.__JZ_KEEP_ALIVE_MS = 1200 })
    await page.locator(`[data-sid="${SID_A}"] button`).click()
    await page.waitForTimeout(2400)
    await page.route(`**/api/drawing/check/${taskPath}`, async r => {
      await new Promise(resolve => setTimeout(resolve, 650))
      await r.continue()
    })
    let sawReleaseLoading = false
    const t = performance.now()
    await page.locator(`[data-sid="${SID_C}"] button`).click()
    await page.waitForTimeout(400)
    sawReleaseLoading = await page.getByTestId('window-loading').count() > 0
    await page.getByTestId('revision-1').click()
    await page.getByTestId('version-switch').waitFor({ state: 'visible' })
    const ms = Math.round(performance.now() - t)
    results.push({ label: '17. 释放后重开 C', ms, interactiveMs: ms, clickDoneMs: ms, inPageMs: ms, sawLoading: sawReleaseLoading, reqCount: 0, reqs: [] })
    await page.unrouteAll({ behavior: 'wait' })
  }

  await ctx.close()
  return results
}

async function measureBackendContention(apiBase, cookie, taskId) {
  // 对比空闲时 vs 并发请求 6 张图纸瓦片时的 /turns 与 /sidebar 响应时间
  const timeGet = async (p) => {
    const t0 = performance.now()
    const r = await fetch(`${apiBase}${p}`, { headers: { Cookie: cookie } })
    await r.text()
    return { status: r.status, ms: Math.round(performance.now() - t0) }
  }
  const idleTurns = await timeGet(`/api/session/${SID_A}/turns`)
  const idleSidebar = await timeGet('/api/sidebar')

  const tiles = [
    `/api/drawing/check/${taskId}/tiles/2/0/0.svg`,
    `/api/drawing/check/${taskId}/tiles/2/1/0.svg`,
    `/api/drawing/check/${taskId}/tiles/2/0/1.svg`,
    `/api/drawing/check/${taskId}/tiles/2/1/1.svg`,
    `/api/drawing/check/${taskId}/tiles/2/2/0.svg`,
    `/api/drawing/check/${taskId}/tiles/2/2/1.svg`,
  ]
  const tilePromises = tiles.map(t => timeGet(t))
  const [busyTurns, busySidebar, ...tileRes] = await Promise.all([
    timeGet(`/api/session/${SID_A}/turns`),
    timeGet('/api/sidebar'),
    ...tilePromises,
  ])
  return { idleTurns, idleSidebar, busyTurns, busySidebar, tileMs: tileRes.map(x => x.ms) }
}

async function main() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'jz-perf-win-'))
  const dbPath = path.join(tmpDir, 'demo-perf-win.db')
  const uploadDir = path.join(tmpDir, 'uploads')
  fs.mkdirSync(uploadDir, { recursive: true })

  const apiBase = `http://127.0.0.1:${args.apiPort}`
  const webBase = `http://127.0.0.1:${args.webPort}`
  const dwgPath = findSampleDwg()
  const canDraw = Boolean(dwgPath && hasLibreDwg(libredwgDir))

  const env = {
    ...process.env,
    AGENT_DB: dbPath,
    DRAWING_UPLOAD_DIR: uploadDir,
    DRAWING_PLAN_AI: '0',
    DRAWING_EXPLAIN_AI: '0',
    DRAWING_DAILY_LIMIT: '0',
    DRAWING_RETENTION_HOURS: '0',
    DRAWING_RESULT_RETENTION_DAYS: '0',
    RETRIEVAL_EMBED: 'qwen',
    PYTHONIOENCODING: 'utf-8',
    PYTHONUTF8: '1',
    ...(libredwgDir ? { LIBREDWG_DIR: libredwgDir } : {}),
  }

  let apiProc = null
  let webProc = null
  let browser = null

  try {
    console.log(`[perf] 临时目录: ${tmpDir}`)
    console.log(`[perf] Python: ${py}`)
    console.log(`[perf] 图纸窗口 C: ${canDraw ? `启用 (${path.basename(dwgPath)})` : `跳过（LibreDWG=${hasLibreDwg(libredwgDir)}, DWG=${dwgPath || '无'}）`}`)

    seedTempDb(dbPath, env)

    apiProc = spawn(py, ['-m', 'uvicorn', 'agent.app:app', '--host', '127.0.0.1', '--port', String(args.apiPort)], {
      cwd: root,
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    let apiErr = ''
    apiProc.stderr.on('data', d => { apiErr += d.toString() })

    webProc = spawn(process.execPath,
      [path.join(webDir, 'node_modules/vite/bin/vite.js'), 'preview', ...(process.env.PERF_DIST_DIR ? ['--outDir', process.env.PERF_DIST_DIR] : []), '--port', String(args.webPort), '--strictPort', '--host', '127.0.0.1'],
      { cwd: webDir, env: { ...env, API_TARGET: apiBase }, stdio: ['ignore', 'pipe', 'pipe'] },
    )

    await waitHttp(`${apiBase}/api/health`, 60_000).catch(e => {
      throw new Error(`${e.message}\n后端日志:\n${apiErr.slice(-1500)}`)
    })
    await waitHttp(webBase, 30_000)

    const prepared = await prepareProjectAndDrawing(apiBase, dwgPath, canDraw)
    const drawingInfo = prepared.drawing
    if (drawingInfo) {
      console.log(`[perf] 图纸窗口 C 已就绪: task_id=${drawingInfo.taskId}, hasCheckRule=${drawingInfo.hasCheckRule}`)
    }

    const launchOpts = process.env.PLAYWRIGHT_CHROMIUM_PATH ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH } : {}
    browser = await chromium.launch(launchOpts)

    const allRuns = []
    for (let r = 1; r <= args.runs; r++) {
      const res = await runOne(browser, webBase, Boolean(drawingInfo), prepared.projectId, Boolean(drawingInfo?.hasCheckRule))
      allRuns.push(res)
      console.log(`\n=== 第 ${r} 次 ===`)
      for (const s of res) {
        const extra = s.interactiveMs != null ? ` (可交互 ${s.interactiveMs} ms)` : ''
        console.log(`  ${s.label.padEnd(18)} | ${String(s.ms).padStart(5)} ms (click ${s.clickDoneMs}ms / 页内 ${s.inPageMs}ms / DOM ${s.mutMs ?? '-'}ms)${extra} | 读取提示=${s.sawLoading ? '是' : '否'} | 请求数=${s.reqCount}`)
        if (args.trace && s.events?.length) console.log(`    trace: ${JSON.stringify(s.events)}`)
      }
    }

    console.log('\n=== 汇总（各次 ms / 中位数 / 是否出现读取提示）===')
    const stepCount = allRuns[0].length
    for (let i = 0; i < stepCount; i++) {
      const label = allRuns[0][i].label
      const vals = allRuns.map(run => run[i].ms)
      const sorted = [...vals].sort((a, b) => a - b)
      const med = sorted[Math.floor(sorted.length / 2)]
      const anyLoad = allRuns.some(run => run[i].sawLoading)
      const inter = allRuns[0][i].interactiveMs != null
        ? ` | 可交互: [${allRuns.map(run => run[i].interactiveMs).join(', ')}]`
        : ''
      console.log(`  ${label.padEnd(18)} | [${vals.join(', ')}] ms | 中位 ${med} ms${inter} | 读取提示: ${anyLoad ? '是' : '否'}`)
    }

    console.log('\n=== 第 1 次各步请求明细 ===')
    for (const s of allRuns[0]) {
      console.log(`  ${s.label}:`)
      for (const line of s.reqs) console.log(`    - ${line}`)
    }

    if (drawingInfo) {
      const c = await measureBackendContention(apiBase, drawingInfo.cookie, drawingInfo.taskId)
      console.log('\n=== 后端单进程并发探测（瓦片渲染期间 /turns 与 /sidebar 耗时）===')
      console.log(`  空闲 /turns: ${c.idleTurns.ms} ms, /sidebar: ${c.idleSidebar.ms} ms`)
      console.log(`  并发6瓦片时 /turns: ${c.busyTurns.ms} ms, /sidebar: ${c.busySidebar.ms} ms, 瓦片耗时: [${c.tileMs.join(', ')}] ms`)
    }
  } finally {
    await browser?.close().catch(() => {})
    killProc(webProc)
    killProc(apiProc)
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
}

main().catch(e => {
  console.error(e)
  process.exit(1)
})
