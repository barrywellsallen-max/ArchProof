// 管理后台端到端测试用的真实后端：造一份演示数据库（scripts/seed_demo.py）再启动 uvicorn（端口 8766）。不调用任何模型。
import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '../..')
// E2E_PYTHON：工作区里没有 .venv 时（不在工作区建目录联接），指向主目录 .venv 的 Python
const py = process.env.E2E_PYTHON || [path.join(root, '.venv/Scripts/python.exe'), path.join(root, '.venv/bin/python')].find(p => fs.existsSync(p)) || 'python3'
const db = path.join(os.tmpdir(), 'demo-jz-admin-e2e.db')      // 演示库文件名必须是 demo*.db
for (const f of [db, db + '-journal']) fs.rmSync(f, { force: true })
if (!process.env.E2E_ADMIN_PASSWORD) { console.error('缺少 E2E_ADMIN_PASSWORD（由 playwright.config.ts 随机生成并传入）'); process.exit(1) }
// 管理后台测试不调用模型；显式读取仓库已有的百炼索引。
const env = { ...process.env, RETRIEVAL_EMBED: 'qwen', AGENT_DB: db, PYTHONIOENCODING: 'utf-8', TASK_QUESTION_COUNT: '5', INVITE_DAILY_LIMIT: '50' }
// 公开副本只用虚构清单与零条文、零向量索引预热后台，不请求模型。
if (!fs.existsSync(path.join(root, 'docs/图纸自查接口示例/10_完成_四档齐全_D2.json'))) {
  const fixture = spawnSync(py, ['scripts/prepare_public_e2e_library.py', 'web/e2e/fixtures/regulations/规范清单.json'], { cwd: root, encoding: 'utf8', env })
  if (fixture.status !== 0) { console.error(fixture.stderr); process.exit(fixture.status ?? 1) }
  env.REGULATION_DIR = fixture.stdout.trim()
}
const seed = spawnSync(py, ['scripts/seed_demo.py', '--db', db, '--admin-user', 'admin', '--admin-password', process.env.E2E_ADMIN_PASSWORD], { cwd: root, env, stdio: 'inherit' })
if (seed.status !== 0) process.exit(seed.status ?? 1)
const srv = spawn(py, ['-m', 'uvicorn', 'agent.app:app', '--host', '127.0.0.1', '--port', '8766'], { cwd: root, env, stdio: 'inherit' })
srv.on('exit', code => process.exit(code ?? 0))
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => srv.kill())
