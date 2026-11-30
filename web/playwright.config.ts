import fs from 'node:fs'
import path from 'node:path'
import { randomBytes } from 'node:crypto'
import { defineConfig } from '@playwright/test'

// 管理后台端到端测试的演示库管理员密码：每次运行随机生成（worker 进程继承同一个值），不写在任何文件里
process.env.E2E_ADMIN_PASSWORD ||= 'e2e-' + randomBytes(12).toString('hex')

// 云端环境使用自带的 Chromium（scripts/cloud_setup.sh 写入 PLAYWRIGHT_CHROMIUM_PATH）；未设置时用 Playwright 自己安装的浏览器
// 公开副本按文件与用例标题排除依赖未公开图纸结果的测试；私有仓库没有清单。
const skipPath = path.resolve('e2e/public-skip.json')
const publicSkips: { file: string; title: string; reason: string }[] = fs.existsSync(skipPath) ? JSON.parse(fs.readFileSync(skipPath, 'utf-8')) : []
const escapeRegex = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const hasAdmin = fs.existsSync('e2e/start-admin-backend.mjs')
const chromiumLaunch = process.env.PLAYWRIGHT_CHROMIUM_PATH ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH } : {}

// 端到端测试：模拟后端（e2e/mock-server.mjs，端口 8765）+ 生产构建的前端（vite preview，端口 4199，/api 转发到模拟后端）
export default defineConfig({
  testDir: './e2e/specs',
  grepInvert: publicSkips.map(s => new RegExp(escapeRegex(s.file) + '.*' + escapeRegex(s.title))),
  timeout: 30_000,
  expect: { timeout: 8_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: { baseURL: 'http://127.0.0.1:4199', locale: 'zh-CN', trace: 'retain-on-failure', launchOptions: chromiumLaunch },
  webServer: [
    // 管理后台：真实后端 + 演示数据库（端口 8766），前端预览（端口 4198）把 /api 转发过去
    ...(hasAdmin ? [
    { command: 'node e2e/start-admin-backend.mjs', url: 'http://127.0.0.1:8766/api/health', reuseExistingServer: false, timeout: 90_000,
      env: { E2E_ADMIN_PASSWORD: process.env.E2E_ADMIN_PASSWORD! } },
    { command: 'npm run build && npx vite preview --port 4198 --strictPort --host 127.0.0.1', url: 'http://127.0.0.1:4198', reuseExistingServer: false, timeout: 60_000,
      env: { API_TARGET: 'http://127.0.0.1:8766' } },
    ] : []),
    { command: 'node e2e/mock-server.mjs', url: 'http://127.0.0.1:8765/api/health', reuseExistingServer: true, timeout: 20_000 },
    {
      command: 'npx vite preview --port 4199 --strictPort --host 127.0.0.1',
      url: 'http://127.0.0.1:4199', reuseExistingServer: true, timeout: 120_000,
      env: { API_TARGET: 'http://127.0.0.1:8765' },
    },
  ],
  projects: [
    { name: 'desktop', use: { browserName: 'chromium', viewport: { width: 1440, height: 900 } }, testIgnore: /(?:^|[\\/])(mobile[^\\/]*|admin[^\\/]*)\.spec/ },
    { name: 'mobile', use: { browserName: 'chromium', viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }, testMatch: /(?:^|[\\/])mobile[^\\/]*\.spec/ },
    ...(hasAdmin ? [{ name: 'admin', use: { browserName: 'chromium' as const, viewport: { width: 1440, height: 900 }, baseURL: 'http://127.0.0.1:4198' }, testMatch: /(?:^|[\\/])admin[^\\/]*\.spec/ }] : []),
  ],
})
