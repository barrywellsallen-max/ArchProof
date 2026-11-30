# 贡献指南（Contributing Guide）

感谢你对 **图纸快速自查建筑Agent** 的关注与贡献！为了保证规范检索的“不编造”承诺与图纸自查的“错误通过 = 0”底线，请在提交 Issue 或 Pull Request 前阅读本指南。

更详细的模块架构与业务口径请参考根目录 [`AGENTS.md`](AGENTS.md)、[`CLAUDE.md`](CLAUDE.md) 以及 [`docs/开发约定.md`](docs/开发约定.md)。

---

## 一、开发环境准备

- **基础环境**：Python 3.12、Node.js 20.19 以上（建议 Node.js 22）、Git。
- **LibreDWG 0.13.3（运行图纸读图测试与图纸评测所需）**：
  - **Linux**：可直接运行仓库自带的初始化脚本 `bash scripts/cloud_setup.sh && source ~/.bashrc`，脚本会自动创建 `.venv`、安装前后端依赖，并从 `deploy/vendor/libredwg-0.13.3.tar.xz` 编译安装 LibreDWG 0.13.3。
  - **Windows**：从 [LibreDWG 0.13.3 官方发布页](https://github.com/LibreDWG/libredwg/releases/tag/0.13.3) 下载 `libredwg-0.13.3-win64.zip`，解压至项目根目录下的 `tools/libredwg/`（或设置环境变量 `LIBREDWG_DIR` 指向包含 `dwgread.exe`、`dwg2dxf.exe`、`dwgrewrite.exe` 的目录）。
  - **macOS**：可通过 `brew install libredwg` 或从源码包编译安装，确保 `dwgread` 在 `PATH` 或 `LIBREDWG_DIR` 中。
- **规范数据**：公开仓库不含示例库、规范原文与截图，仅含规范清单和 `regulations/配方/` 校验配方。单元测试使用合成夹具或明确跳过缺少真实材料的用例。如需在本地生成完整 13 本规范库，请参见 [`regulations/README.md`](regulations/README.md)。

---

## 二、如何运行测试与评测

### 1. 单元测试（不需要任何 API Key）

单元测试全部使用替身（Mock / Stub）或代码合成夹具，**不会调用任何外部大模型接口**，也不会产生费用。

```bash
# Linux / macOS
.venv/bin/python -m unittest discover -s tests/unit -t .

# Windows PowerShell（建议设置 PYTHONUTF8=1 统一子进程编码）
$env:PYTHONUTF8=1; .venv\Scripts\python -m unittest discover -s tests/unit -t .
```

- **关于自动跳过（`skip`）的测试**：
  1. 本机未安装 LibreDWG 时，依赖 LibreDWG 读取真实 DWG 的单元测试会自动跳过；
  2. 公开范围不附真实规范正文、图纸、内部快照与内部加工工具，依赖这些资源的测试会明确跳过。
  3. 除上述因缺少可选二进制或公开范围外资源而自动跳过的用例以外，**其余所有单元测试必须 100% 通过（0 失败、0 错误）**。

### 2. 公开端到端测试

公开 e2e 使用虚构问答、规范清单、代码绘制占位图，以及不含图纸内容的静态协议示例；不调用模型，无须填写 API Key。后台测试会自动构造临时空索引库，仅供测试启动，不是可检索的业务规范库。**依赖未公开图纸数据的图纸 e2e 不在公开副本中**。

从仓库根目录准备 Python 依赖后，设置 E2E_PYTHON 并进入 web：

```powershell
# Windows PowerShell
$env:PYTHONUTF8=1
$env:E2E_PYTHON=(Resolve-Path .venv/Scripts/python.exe).Path
cd web
npm ci
npx playwright install chromium  # 首次需要安装浏览器
npm run build
npx playwright test
```

```bash
# Linux / macOS：命令参考，本轮未在这些系统复跑
export E2E_PYTHON="$PWD/.venv/bin/python"
cd web
npm ci
npx playwright install chromium
npm run build
npx playwright test
```

Windows 完整验证：**217 项通过，0 失败，0 运行时跳过**。相对私有 495 项，261 项随整份文件不分发（图纸结果依赖或仅截图），另 17 项由 e2e/public-skip.json 按标题未纳入，共 278 项。单项排除只用于依赖未公开图纸结果的用例，原因逐条登记；规范、账号、项目、记忆、个人库、规则与上传入口、规范时效及可独立运行的后台用例保留。公开全量单测运行 1668 项、跳过 174 项、0 失败；缺少真实材料、内部快照、内部加工工具或可选二进制的测试明确跳过，数量随环境变化。


---

## 三、核心硬性规则摘要（违反任何一条 PR 不予合并）

完整 16 条开发约定见 [`docs/开发约定.md`](docs/开发约定.md) 第 1 节，以下是最核心的 6 条红线：

1. **测试集隔离**：`tests/testset/` 仅含说明与模板，独立测试集不在仓库中；任何时候不得索要、寻找、读取或推测测试集，不得针对测试集调参。
2. **API Key 零泄露**：API Key 只能存放在本机 `.env`、环境变量或 `local_settings.json` 中，绝不得硬编码、打印、写入日志、写进测试夹具或提交到 Git 仓库。提交前可用 `git diff origin/main... | grep -nE "sk-|dataset-"` 自查。
3. **规范结论“不编造”、由代码渲染**：涉及规范条文的输出，条文编号、数值、强制性属性与时效状态一律来自规范库与工具返回结果，不得由大模型凭记忆补写；**回答正文由确定性代码（`agent/render.py`、`agent/structured.py`）渲染**，调度模型只选工具、改写问题与给出一句引导语，不改写规范结论。
4. **图纸自查“错误通过”= 0，判定只用确定性代码**：
   - 图纸自查的结论档位只有**“问题 / 建议 / 需核对 / 未发现问题”**四档（不使用“通过”作为结论）；
   - 读图或识别中的任何不确定一律传递为**“需核对”**；
   - **规则判定（R1–R16）与核对口径匹配 100% 使用确定性代码**；AI 辅助识别只用于推断无名房间类别，不能单独支撑“未发现问题”；
   - 单次检查（AI 关 / AI 开）的逐项与规则级**“错误通过”必须为 0**；改后复查的**“错判已解决”必须为 0**。
5. **非判定改动零基线偏移**：前端界面、文档、运维脚本、批注样式等不改判定逻辑的 PR，必须保证图纸单次检查与改后复查的评测结果 **0 行变化**。
6. **配置默认值保持上线值 & 用户数据不入库**：代码默认值与 `.env.example` 一律保持生产上线值；`.env`、`*.db`、`agent_data/`、`data/`、用户上传的图纸与 PDF、本地生成的规范全文库一律不入库。

---

## 四、提交规范

1. **全中文约定**：文档、代码注释、Git 提交说明（Commit Message）、Pull Request 标题与正文一律使用中文。
2. **严禁使用 `git add -A` 或 `git add .`**：请始终按具体文件路径逐个添加本任务修改的文件（`git add <文件路径>`），并在提交前用 `git status` 和 `git diff --cached --stat` 核对，防止将本地配置、截图或评测产物带入提交。
3. **分支命名**：一个任务对应一个从最新 `main` 拉出的独立分支，分支名采用 `<前缀>/<简短英文描述>`，前缀包括：
   - `feature/`：新增功能
   - `fix/`：Bug 修复或规则/界面修订
   - `docs/`：文档新增或修订

---

## 五、如何提 Issue 与 Pull Request

### 提 Issue
- **Bug 反馈**：请说明运行方式（Windows / macOS / Linux / Docker 本地版 / Docker 在线版）、复现步骤、预期行为与实际行为（附上报错信息或截图，**注意打码隐去任何 API Key 或涉密图纸内容**）。
- **规则口径或功能建议**：涉及图纸自查规则（R1–R16）或规范检索口径时，请引用对应的规范名称、版次、条文号及 [`docs/图纸自查规则_V0.1.md`](docs/图纸自查规则_V0.1.md)–[`docs/图纸自查规则_V0.8.md`](docs/图纸自查规则_V0.8.md) 中的相关章节。

### 提 Pull Request
1. 从最新 `main` 创建特性或修复分支；
2. 完成开发并补充相应的单元测试（前端改动补充 Playwright e2e 用例）；
3. 在本地运行单元测试（与前端 e2e）确保全部通过，并按上文第三节逐项自查硬性规则；
4. 在 PR 描述中按 [`docs/开发约定.md`](docs/开发约定.md) 第 2 节模板写明**改动内容、设计或规则依据、测试与评测对比结果**，提交指向 `main` 的 Pull Request。


### 当前交互与部署能力（11/26–11/29）

- 门口径（V0.9）：支持按确认后的门两侧空间、类型与开启方向核对；规则细则见 V0.9 规则文档。
- 不适用口径（V0.10）：可将指定对象标为不适用，保留来源与撤销入口；这属于用户给定的检查范围，不计作系统自动判定通过。
- 评论与助手修改（V0.11）：助手可根据评论自主修改审查结果，修改受范围、版本与预算约束并记入操作记录，支持撤销；评论与备注也可形成核对口径建议。
- 外观支持配色与明暗模式；边界编辑支持端点菜单、Shift 锁定以及撤销/重做。
- 发布包支持一键启动；没有规范库时，本地模式仍可进行图纸自查与项目管理，规范检索须先用自己的 PDF 建库。在线模式缺库时明确提示并拒绝启动。
- 规范时效监测在管理后台提醒更新，只提醒、不自动改库；部署与定时器说明见 `docs/部署说明.md` 第 16 节。
