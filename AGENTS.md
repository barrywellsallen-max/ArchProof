# AGENTS.md —— 筑查 ArchProof 项目入口（开发者与 AI 助手先读这一页）

> 给谁看：参与本项目的任何开发者与 AI 编程助手。
> 什么时候读：每次开始阅读代码、运行测试或开发新功能之前。
> 读完应该能做什么：了解项目定位、目录结构、硬性规则、怎么运行单元测试与端到端测试，以及按任务类型下一步读哪几份文档（第 6 节）。

**两套入口文件**：`CLAUDE.md` 与本文件（`AGENTS.md`）都保留、都维护。**`CLAUDE.md` 的现行口径对所有开发者与 AI 助手均有效**（文件名是工具自动读取的历史原因）。维护原则是“事实只写一处”：现行技术决策、配置项与各模块详细口径写在 `CLAUDE.md` 与各设计文档；本文件只放入口、目录地图、常用命令、硬性规则摘要与阅读路径，涉及细节的地方写“见 `CLAUDE.md` × 节”。版本演进历史见 `CHANGELOG.md`，贡献流程见 `CONTRIBUTING.md`。

## 1. 项目是什么

建筑领域垂直 Agent（规范检索 + 图纸自查），支持本地单用户模式（下载即用、在设置页填写 API Key）与在线 / 局域网多人协作模式（见 `docs/路线图.md`）。

**用户与场景**：目标用户是以方案设计、施工图设计为主的**初中级建筑师**（工作 5 年以内为主），**不是审图机构**。核心场景：① 方案 / 初设阶段用自然语言查规范、核对条文原文；② 图纸交给审图方之前的内部快速自查。依据：`survey/问卷结果汇总.md` 第一、三节的工作内容、工作年限与规范问题发现阶段汇总；`docs/图纸自查规则_V0.5.md` 第六节第 6 问（“产品定位是交给审图方之前的快速自查”）。

两大核心能力：

1. **规范检索**：用户用自然语言问建筑规范，回答带条文原文引用，引用经代码校对，“不编造”条文编号、数值与时效。
2. **图纸自查**：上传天正 T3 导出的住宅 DWG，先在整套图画布上确认功能格局（或跳过确认），再按确定性规则（R1–R16 + 一致性核对）检查并在图上定位问题，支持核对口径记忆、图上评论与改后复查；底线是“错误通过”= 0。

另有项目与长期记忆管理、多人协作（项目成员、冲突保护、操作记录）、个人规范库（用户上传规范 PDF，仅自己可见）、管理后台（`/admin`）。

## 2. 协作约定

| 角色 | 说明 |
|---|---|
| 产品与规则口径 | 规则限值、档位条件、“需核对”触发条件、提示词与评测标准以 `docs/图纸自查规则_V0.1.md`–`docs/图纸自查规则_V0.12.md`、`docs/检索模块设计.md` 与 `docs/评测口径.md` 为准，不随意更改 |
| 贡献者 / AI 编程助手 | 按 `docs/开发约定.md` 与 `CONTRIBUTING.md` 在独立分支开发，确保单元测试、前端构建及相关规范检索评测通过，提交指向 `main` 的 Pull Request |
| 维护者 | 审查 Pull Request、核对硬性规则与评测基线后合并入 `main` |

## 3. 目录地图

| 目录 / 文件 | 内容 |
|---|---|
| `agent/` | Agent 调度层（默认调度模型 DeepSeek，可切回智谱 GLM，见 `CLAUDE.md`“Agent 与接口”）与 HTTP 接口（FastAPI，`agent/app.py`）；账号认证 `auth.py`、项目 `projects.py`、长期记忆 `memory.py`、成员权限 `members.py`、协作改写 `collab.py`、操作记录 `events.py`、停止生成 `cancel.py`；图纸接口 `drawing_api.py`、核对口径 `check_rules.py`、个人库接口 `personal_api.py`、管理后台 `admin_api.py`；启动模式 `mode.py`（在线 / 本地单用户）与本地设置页接口 `local_api.py` |
| `retrieval/` | 规范检索：检索层、`qa/`（`regulation_qa` 流程与提示词）、`regbuild/`（用户自备 PDF 一条命令按配方建库与四档校验）、`build_kb.py`（规范库 → 知识库与向量索引）、`v2tools/`（规范库加工工具）、`personal/`（个人规范库加工） |
| `regulations/` | 公开规范数据包：`规范清单.json`、`替代对照表.json`、13 本规范的校验`配方/`（含 SHA-256 指纹与数值用词序列，不含条文正文）及说明 `regulations/README.md` |
| `drawing/` | 图纸自查：读图层、`plan/` 平面模型（含 AI 辅助识别与边界编辑 `boundary.py`）、`egress/` 疏散模型、`rules/` 确定性规则（R1–R16）、`revise/` 审图批注、导出与改后复查、`worker.py` 子进程入口 |
| `web/` | 前端（Vite + React + TypeScript）；e2e 的公开适配另行补充 |
| `eval/` | 规范检索评测与 `eval/llm_judge/` 离线评分工具；图纸评测与旧基线不分发 |
| `tests/unit/` | 单元测试（全部使用替身或合成夹具，不调用外部大模型接口） |
| `tests/devset/` | 规范检索开发集（默认 `devset_v2.2.json`，共 118 题） |
| `tests/testset/` | **只有 `README.md` 与 `testset_template.json`；独立测试集不在仓库中** |
| `scripts/` | 账号与后台管理、日志导出、备份、自检、规范检索评测、个人库维护、云端初始化与本地启动器 |
| `deploy/`、`docker-compose.yml`、`docker-compose.local.yml`、`.env.example` | Docker 部署（`Dockerfile.app` / `Dockerfile.web` / `nginx.conf` / `backup.sh` / `vendor/` LibreDWG 0.13.3 源码包）；`docker-compose.yml` 为在线 / 局域网版，`docker-compose.local.yml` 为本地单用户版（不登录、只绑本机端口） |
| `docs/` | 设计文档、接口说明与示例、规则文档（V0.1–V0.12）、功能说明、下载与安装、部署说明、评测口径、开发约定、路线图等 |
| `survey/` | 需求调研：`问卷结果汇总.md`（目标用户画像出处） |
| 根目录 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`CONTRIBUTING.md`、`CHANGELOG.md` | AGPL-3.0 许可证全文、第三方组件许可与数据声明、贡献指南、版本变更记录 |
| 不入库 | `.env`（密钥）、`agent_data/`（会话与日志库、本地设置文件 `local_settings.json`）、`data/`、`tools/libredwg/`（本机 LibreDWG 二进制）、`*.db`、用户上传的图纸与个人规范库 PDF |

## 4. 5 分钟上手

### Linux / macOS（容器或本地开发环境）

```bash
bash scripts/cloud_setup.sh && source ~/.bashrc     # Linux 一键初始化：建 .venv、npm ci、编译 LibreDWG（详见 docs/云端开发环境.md 第 1 节）
.venv/bin/python -m unittest discover -s tests/unit -t .          # 运行全部单元测试，不需要任何 API Key
(cd web && npm run test:e2e)                                       # 运行前端 e2e 测试（模拟后端 + 演示库真实后端）
```

- 运行环境：Python 3.12、Node.js 20.19 以上（建议 22）。`cloud_setup.sh` 不自动下载浏览器：找不到 Chromium 时请先安装系统 `chromium`，或执行 `cd web && npx playwright install chromium`。
- 单元测试说明：公开仓库未附带 13 本规范的受版权保护全文（仅附带规范清单与配方），因此直接读取全量内部规范正文的少数单元测试会自动跳过（`skip`）；未安装 LibreDWG 时，依赖 LibreDWG 读图的单元测试也会自动跳过（Windows 无 LibreDWG 时跳过 31 项）。
- 图纸评测结果会输出到评测结果目录及同名 `_逐项明细.csv`、`_规则明细.csv`、`_定位图/`。**这些本地评测产物与 e2e 运行生成的截图仅用于本地对比验证，提交代码前请用 `git status` 检查，不要随代码提交入库**。
- **图纸评测以 Linux（或 Docker 容器）结果为准**；Windows 上的图纸评测数字仅供参考。

### Windows（本机）

```powershell
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
$env:PYTHONUTF8=1; .venv\Scripts\python -m unittest discover -s tests/unit -t .
cd web
npm ci
npx playwright install chromium
npm run test:e2e
```

- Windows 上 `python` 命令可能指向微软商店占位程序，建议一律使用 `py -3` 或 `.venv\Scripts\python`；运行单元测试时建议设置 `PYTHONUTF8=1` 统一子进程编码。
- 图纸读图需要 LibreDWG 0.13.3 Windows 版放在 `tools/libredwg/`（不入库，安装见 `docs/图纸自查模块设计.md` 第 2 节或 `README.md` 第三节）。
- 本地启动后端：`.venv\Scripts\python -m uvicorn agent.app:app --port 8000`（健康检查 `GET /api/health`）；启动前端开发服务：`cd web && npm run dev`。
- 本地单用户模式（不登录、在网页设置页填写 Key）：先 `cd web && npm run build && cd ..`，再执行 `$env:APP_MODE='local'; .venv\Scripts\python -m uvicorn agent.app:app --host 127.0.0.1 --port 8000`（PowerShell），浏览器打开 `http://127.0.0.1:8000`；详见 `docs/本地单用户模式设计.md` 第 7 节。

### 提交一个 Pull Request

```bash
git switch main && git pull && git switch -c fix/简短英文描述
git add 具体文件路径 ...           # 严禁使用 git add -A / git add .
git commit -m "中文提交说明"
git push -u origin fix/简短英文描述
```

分支前缀、PR 描述格式与验收清单见 `docs/开发约定.md` 与 `CONTRIBUTING.md`。

## 5. 硬性规则（摘要，违反任何一条 PR 不予合并）

本节是摘要，完整 16 条与原因说明见 `docs/开发约定.md` 第 1 节（条号一一对应）。每条后的“查：”是提交前自行核对的命令。

1. **测试集不在仓库中**：`tests/testset/` 只有 `README.md` 与模板，图纸测试集从未入库。任何时候不得索要、寻找、读取或推测测试集。查：`git diff --stat origin/main... -- tests/testset` 为空。（开发约定第 1 条）
2. **API Key** 只在 `.env`、环境变量或本机 `local_settings.json` 中：不得读取、打印、写入日志、写进任何代码/文档文件或提交。查：`git diff origin/main... | grep -nE "sk-|dataset-"` 为空。（开发约定第 2 条）
3. 不手改生成的索引或配方数据（规范建库通过 `python -m retrieval.regbuild` 或 `retrieval.build_kb` 完成）。（开发约定第 3 条）
4. 不把本地运行的评测产物或截图提交进 `eval/results/`。查：`git diff --stat origin/main... -- eval/results` 为空。（开发约定第 4 条）
5. **不用 `git add -A` / `git add .`**，必须逐个添加本任务修改的文件。查：`git status` 中没有误添加的截图、评测产物或临时文件。（开发约定第 5 条）
6. **LLM 评分线只按专门任务要求改**：`eval/llm_judge/` 下的评分工具与评分标准未经专门需求不作改动。（开发约定第 6 条）
7. 文档、注释、提交说明、PR 描述一律用中文。查：`git log --format=%s origin/main..` 逐条核对。（开发约定第 7 条）
8. 检索流程提示词与 Schema（`retrieval/qa/prompts/`）采用版本化管理，不随意修改现有版本。（开发约定第 8 条）
9. 涉及规范条文的输出，编号、数值、时效一律来自规范库与工具结果，不得由模型凭记忆补写；回答正文由代码渲染，模型不改写规范结论。查：单元测试全部通过。（开发约定第 9 条）
10. 图纸“错误通过”= 0；读图任何不确定都传递为“需核对”；规则判定只用确定性代码，AI 辅助识别的结果不能单独支撑“未发现问题”（有与类别对应的图上佐证时可信度为高、正常判定，不属于“单独”）；单次检查 AI 关、AI 开两套结果都须为 0。查：评测报告的“错误通过”行。（开发约定第 10 条）
11. 改后复查“错判已解决”= 0；对应不上一律判“无法对应”。查：复查评测报告的“错判已解决”。（开发约定第 11 条）
12. 非判定类改动不得改变单次检查与复查结果；公开副本不含图纸评测材料，涉及判定的回归需另备有权使用的图纸。（开发约定第 12 条）
13. 规范检索改动后，开发集四项指标不得下降。（开发约定第 13 条）
14. 不改判定代码、提示词、配置默认值，除非任务明确要求；代码默认值与 `.env.example` 一律为上线值（开发期开关只写在本机 `.env`）。查：`git diff --stat origin/main... -- drawing/rules .env.example retrieval/config.py` 为空（任务要求的除外）。（开发约定第 14 条）
15. 用户上传的图纸、个人规范库文件、本地生成的规范全文、`agent_data/`、`*.db` 不入库；公开仓库不分发 DWG。查：`git diff --stat origin/main...` 中没有 `.db`、`.dwg`、`agent_data/`。（开发约定第 15 条）
16. 规则口径改动（规则限值、档位条件、“需核对”条件、评测标注）须有明确的规则文档依据（`docs/图纸自查规则_V0.1.md`–`docs/图纸自查规则_V0.12.md`）。（开发约定第 16 条）
17. 每个任务一个独立分支、PR 指向 `main`。查：`git branch --show-current` 不是 `main`。（开发约定第 2 节）

## 6. 按任务先读哪几份文档

| 任务类型 | 阅读路径（按顺序） |
|---|---|
| 第一次参与贡献 / 提 PR | 本页 → `CONTRIBUTING.md` → `docs/开发约定.md` → `CLAUDE.md` |
| 了解整体进展与规划 | 本页 → `CLAUDE.md` → `docs/路线图.md` → `CHANGELOG.md` |
| 改规范检索与规范建库（`retrieval/`） | 本页 → `CLAUDE.md`（规范数据、评测） → `docs/检索模块设计.md` → `regulations/README.md` |
| 改图纸自查（`drawing/`） | 本页 → `CLAUDE.md`（图纸自查） → `docs/图纸自查规则_V0.1.md` 至 `docs/图纸自查规则_V0.12.md`（口径以最新版末尾的修订为准） → `docs/图纸自查模块设计.md` → `docs/图纸自查接口说明.md` |
| 改脚本（`scripts/`、`eval/`） | 本页 → `docs/开发约定.md` → `docs/模块速览.md` 第 6 节 → `docs/部署说明.md` 第 6、14.6 节与 `.env.example` |
| 了解用户画像与产品定位 | `survey/问卷结果汇总.md`、`docs/路线图.md` |
| 在线 / 局域网部署 | `docs/部署说明.md`（面向非开发者） → `.env.example` → `docs/云端开发环境.md` |
| 本地单用户版（开源下载版） | `docs/本地单用户模式设计.md` → `docker-compose.local.yml` → `.env.example` 末尾“本地单用户模式”三项 |
| 评测方法与复现 | `docs/评测口径.md` → `docs/术语表.md`（指标词条） |

不认识的术语先查 `docs/术语表.md`。


### 当前交互与部署能力（11/26–11/29）

- 门口径（V0.9）：支持按确认后的门两侧空间、类型与开启方向核对；规则细则见 V0.9 规则文档。
- 不适用口径（V0.10）：可将指定对象标为不适用，保留来源与撤销入口；这属于用户给定的检查范围，不计作系统自动判定通过。
- 评论与助手修改（V0.11）：助手可根据评论自主修改审查结果，修改受范围、版本与预算约束并记入操作记录，支持撤销；评论与备注也可形成核对口径建议。
- 外观支持配色与明暗模式；边界编辑支持端点菜单、Shift 锁定以及撤销/重做。
- 发布包支持一键启动；没有规范库时，本地模式仍可进行图纸自查与项目管理，规范检索须先用自己的 PDF 建库。在线模式缺库时明确提示并拒绝启动。
- 规范时效监测在管理后台提醒更新，只提醒、不自动改库；部署与定时器说明见 `docs/部署说明.md` 第 16 节。
