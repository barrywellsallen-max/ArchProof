# 图纸快速自查建筑Agent

> Building Regulation QA & Residential Drawing Self-Check Agent for Junior Architects

**面向以方案设计、施工图设计为主的初中级建筑师（工作 5 年以内为主）：用于方案与初设阶段用自然语言查规范、核对原文，以及图纸交给审图方之前的内部快速自查；不是审图机构工具。**

---

## 一、核心功能

### 1. 规范检索（主）
- **自然语言提问与多规范整合**：支持日常业务语言提问、跨规范子问题拆解（`DECOMPOSE`）、宽泛问题给章节目录（`OUTLINE`）、信息不足时先追问（`CLARIFY`）以及按条文号直查（`get_clause`）。
- **条文原文引用与代码级校对**：每条结论均附【规范依据】与条文原文；检索流程内部与 Agent 最终输出前设有双重引用校对关口（`audit.py` / `audit_citations`），无有效引用支撑的结论自动剔除。
- **“不编造”承诺**：条文编号、数值、强制性属性与时效状态一律来自规范库与工具返回结果，**回答正文由确定性代码从工具结果渲染**，调度模型只负责选择工具、改写检索词与给出简短引导语，绝不凭记忆补写或改写规范结论。
- **废止条文与原表附图**：已废止的强制性条文如实标注废止依据与施行日期，并自动关联现行替代条文；含复杂表格或公式的条文不复述表内数值，直接附原表截图供核对。
- **规范时效监测**：管理后台支持定期或手动抓取住建部官网标准公告，与本库收录规范比对后提醒管理员核对更新（只提醒、不自动改库）；部署与定时器说明见 `docs/部署说明.md` 第 16 节。

### 2. 图纸自查（BETA）
- **天正 T3 住宅图纸解析**：支持天正建筑执行“图形导出”为 T3 格式的住宅 DWG 图纸，采用 LibreDWG 0.13.3 双路径（`dwgread -O JSON` + `dwg2dxf`）互相核对并自动过滤 CAD 隐藏/冻结图层图元。
- **两步流程（先确认功能格局，再审查）**：上传图纸建出平面模型后，可在整套图矢量分块画布上**确认或修改房间功能类别（16 类）、门连接的两侧空间与开启方向**，并支持**调整房间边界（实时吸附墙线与门点）、画线切分房间、合并相邻或跨墙房间**；确认涉及疏散对象或边界修改时自动重读 DWG 重建平面与疏散模型。亦支持“跳过确认，直接检查”，或在结果页随时“回到功能格局修改”。
- **确定性规则判定（R1–R16 + 一致性核对）**：覆盖住宅层高（R1）、阳台与临空栏杆高度（R2）、楼梯扶手与栏杆高度（R3）、门洞净宽（R4）、楼梯踏步与级数（R5）、梯段净宽（R6）、电梯设置（R7）、房间使用面积（R8）、卧室短边净宽（R9）、套型（R10）、卫生间门位置（R11）、安全出口数量（R13）、前室使用面积与短边（R14）、楼梯间与前室门开向（R15）、疏散走道与首层外门净宽（R16），以及面积表对账（R12）与门窗表核对（DW）。
- **核对口径记忆**：对“需核对”的无名或推测房间给出非疏散 12 类之一的结论并勾选“记为核对口径”，系统按房间名、门数、面积上限与相邻高可信度空间自动生成确定性同类条件，在本项目（或本图纸/本平面）内自动匹配套用并注明来源；支持预览套用位置、单处排除（“这处不适用”）、改措辞、暂停/恢复与一键撤销。
- **门口径（V0.9）**：支持按确认后的门两侧空间、类型与开启方向核对并生成同类门口径；规则细则见 `docs/图纸自查规则_V0.9.md`。
- **不适用口径（V0.10）**：可将指定规则对某类对象标为不适用（“此类不检查”），保留来源与撤销入口；这属于用户给定的检查范围，不计作系统自动判定通过。
- **图上评论与画笔标注**：在审查结果画布任意位置点击放图钉或用画笔圈选提问，后端自动定位该坐标处的批注框、房间或门，Agent 结合该检查对象在评论串下直接回复；当评论指明某待核对房间的类别时，代码自动附“记为核对口径”提议卡片。
- **评论与助手修改（V0.11）**：助手可根据评论自主修改审查结果，修改受范围、版本与预算约束并记入操作记录，支持撤销；评论与问题清单备注也可形成核对口径建议。
- **审图批注、导出与改后复查**：画布支持“审图批注 / 功能格局”图层切换、右上角多标签联动、批注浮窗与虚线修改建议，支持导出批注 DXF、批注 PDF 及修订清单（Excel / PDF）。上传修改后的新版图纸（第 2 版起）自动沿用上一版确认与边界修改，并按位置 + 类别输出五档复查对比（**已解决 / 仍存在 / 档位变化 / 无法对应 / 本次新增**）。
- **外观与画布编辑体验**：界面支持配色方案与明暗模式；边界编辑支持右键端点菜单、Shift 锁定水平或垂直方向以及撤销/重做。

#### 图纸适用范围

- 格式：天正导出的 T3 DWG；建筑类型：住宅。
- 默认按城镇住宅检查；非城镇住宅中依据 GB 55038 的检查项只给“需核对”。
- 改造住宅的部分规则只给“需核对”。
- 开发与评测用过独栋与私家住宅、30 层高层住宅、一类高层与小高层住宅标准层、保障房公寓户型；其他类型未经评测。

### 3. 项目与长期记忆
- **项目制归集**：左栏按“项目”组织多个规范检索窗口与图纸自查窗口；同一项目内的窗口共享 6 项项目信息（建筑类型、建筑高度、层数、用地性质、所在地区、耐火等级），单轮提问中明确给出的条件优先于项目信息（并提供一键同步回项目或仅用于本轮）。
- **长期记忆管理**：对话命中线索词时自动提取“项目事实 / 检查范围 / 回答偏好”三类记忆（或手动添加），在后续对话调度时自动注入上下文；支持查看、编辑、忘记（停用），以及单项目或全部项目记忆的 Markdown / ZIP 导出与两步校验导入。

### 4. 多人协作（在线模式，可部署于局域网）
- **项目成员与权限**：在线模式支持账号注册与登录；项目所有者可按用户名添加成员（每项目最多 10 人），项目内的图纸窗口、多版本图纸、项目信息、项目记忆与核对口径对全体成员共享，而规范检索窗口仍归个人私密。
- **共同修改与操作记录**：多人同时操作同一图纸或项目信息时通过 `base_version` / `base_updated_at` 进行乐观并发控制（409 `stale_version` 冲突提醒，刷新后保留未提交的本地修改）；界面按当前查看人动态显示“依据 X 确认的…”“按 X 在「…」的核对口径”及评论作者；项目内所有关键变更均记入“操作记录”页供筛选追溯。

### 5. 个人规范库
- 用户可上传自己的规范 PDF（支持含文字层 PDF 与扫描件 OCR），系统自动识别条文、核对目次并建立个人向量索引；确认后可选择“官方 + 个人”“仅官方”或“仅个人”检索范围。个人规范库文件与索引**仅对上传者本人可见**。

### 6. 本地单用户模式与一键启动
- 发布包支持一键启动；没有规范库时，本地模式仍可进行图纸自查与项目管理，规范检索须先用自己的 PDF 建库。在线模式缺库时明确提示并拒绝启动。



---

## 二、界面效果

- 规范检索效果（截图待补）
- 确认功能格局（截图待补）
- 审查结果（截图待补）
- 评论与助手修改（截图待补）
- 查看口径（截图待补）
- 项目首页与协作（截图待补）
- 外观（截图待补）

---

## 三、快速开始

### 下载发布包（推荐，不装 Docker）

从仓库 Releases 页面下载 Windows 发布包 zip，解压到任意目录（可含中文与空格），安装 Python 3.12 后双击 `一键启动.bat`。发布包已含前端与 LibreDWG Windows 版，无需 Node.js 或 Docker。首次启动联网安装依赖约几分钟；浏览器自动打开，首次在“设置”页填写 API Key。关闭窗口即退出。随后按“规范数据”一节，用自己的规范 PDF 生成规范库。没有规范库时，图纸自查和项目管理可用，规范检索不可用。

数据在解压目录的 `agent_data/` 等目录中。升级前关闭程序，将 `agent_data/` 拷到新目录。macOS 双击 `一键启动.command`，Linux 运行 `./start.sh`；Windows 包的 LibreDWG 不能在这些平台运行，需另装当地平台版本。

### 前置说明：LibreDWG 0.13.3（图纸自查读 DWG 所需）
- **Docker 方式（本地版或在线版）**：镜像构建时会自动从随仓库分发的 `deploy/vendor/libredwg-0.13.3.tar.xz` 编译安装 LibreDWG 0.13.3，**无需手动安装**。
- **本机直接运行（不用 Docker）**：
  - **Windows**：从 [LibreDWG 0.13.3 官方发布页](https://github.com/LibreDWG/libredwg/releases/tag/0.13.3) 下载 `libredwg-0.13.3-win64.zip`，将包含 `dwgread.exe`、`dwg2dxf.exe`、`dwgrewrite.exe` 的二进制文件解压至项目根目录下的 `tools/libredwg/`（或设置环境变量 `LIBREDWG_DIR` 指向该目录）。
  - **macOS / Linux**：可从 `deploy/vendor/libredwg-0.13.3.tar.xz` 编译安装（Linux 开发环境可直接运行 `bash scripts/cloud_setup.sh`），或通过系统包管理器安装（如 macOS `brew install libredwg`），确保 `dwgread` 在 `PATH` 或 `LIBREDWG_DIR` 中。
  - 若暂不安装 LibreDWG，规范检索与项目管理功能仍可正常运行。

### 1. 从源码运行：Windows 本地单用户版（不装 Docker）

在项目根目录下打开 PowerShell（需要 Python 3.12 与 Node.js 20.19+ / 22）：

```powershell
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
cd web
npm ci
npm run build
cd ..
$env:APP_MODE='local'; .venv\Scripts\python -m uvicorn agent.app:app --host 127.0.0.1 --port 8000
```

启动后在浏览器打开 **http://127.0.0.1:8000**。本地单用户模式（`APP_MODE=local`）无需登录，首次打开会自动进入“设置”页填写 API Key（保存在本机 `agent_data/local_settings.json`，保存后立即生效，无需重启），且不限制每日提问与图纸自查额度、不自动删除图纸结果。


### 2. 从源码运行：macOS / Linux 本地单用户版（不装 Docker）

在项目根目录下执行（需要 Python 3.12 与 Node.js 20.19+ / 22）：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
(cd web && npm ci && npm run build)
APP_MODE=local .venv/bin/python -m uvicorn agent.app:app --host 127.0.0.1 --port 8000
```

启动后在浏览器打开 **http://127.0.0.1:8000**，在“设置”页填写 API Key 即可使用。

### 3. Docker 本地单用户版（推荐：开箱自带 LibreDWG）

无需在本机配置 Python、Node.js 或 LibreDWG，只需安装 Docker Desktop（或 Docker Engine + Compose 插件）：

```bash
docker compose -f docker-compose.local.yml up -d --build
```

- 服务只绑定本机环回地址 `127.0.0.1:8080`（可通过环境变量 `WEB_PORT` 修改端口），外部网络无法访问。
- 浏览器打开 **http://127.0.0.1:8080**，首次进入在“设置”页填写 API Key（保存在宿主机 `./data/local_settings.json`），数据与图纸保存在宿主机 `./data/` 下。

在线模式要求先准备规范库；可先运行 Docker 本地版，按第五节建库命令生成到宿主机 `data/regulations/`，再切换在线部署。

### 4. Docker 在线 / 局域网多人协作版

适合团队在局域网主机或云服务器上部署，支持多账号注册登录、项目共享与多人协作、每日额度控制与 `/admin` 管理后台：

```bash
cp .env.example .env
# 编辑 .env，填写 GLM_API_KEY、GLM_BASE_URL、DEEPSEEK_API_KEY，以及对外端口 WEB_PORT（如 8088 或 80）
docker compose up -d --build

# 运行部署自检（不调用外部付费接口）
docker compose exec app python scripts/selfcheck.py

# （可选）首次创建管理后台账号（密码交互输入，至少 10 位）
docker compose exec -it app python scripts/admin.py create admin_user
```

- 团队成员在浏览器打开 `http://<服务器或局域网IP>:<WEB_PORT>`，在登录页切换至“注册”标签创建账号并设置密保问题后即可创建共享项目、邀请成员协作。
- 管理员访问 `http://<服务器或局域网IP>:<WEB_PORT>/admin` 查看统计概览、问答与图纸记录及管理用户账号。
- 完整部署指南、国内镜像加速、每日自动备份与上线前检查清单见 [`docs/部署说明.md`](docs/部署说明.md)。

---

## 四、API Key 获取与说明

本项目默认采用**“智谱 GLM + DeepSeek”两家 Key 配置**（阿里云百炼为可选回退项）：

| 服务商 | 环境变量名 | 是否必填 | 默认负责的环节与模型 | 获取方式与默认地址 |
|---|---|---|---|---|
| **智谱开放平台** | `GLM_API_KEY`<br>`GLM_BASE_URL` | **必填** | · 规范检索向量嵌入（`embedding-3`，1024 维）<br>· 规范检索重排序（`rerank`，原始分）<br>· 规范建库与个人规范库扫描件识别（`glm-ocr` + `glm-5.3-flash`）<br>· 图纸自查 AI 辅助识别房间类别（`glm-5.3-flash`） | 在智谱开放平台（bigmodel.cn）申请 API Key。<br>默认地址：`https://open.bigmodel.cn/api/paas/v4` |
| **DeepSeek 开放平台** | `DEEPSEEK_API_KEY`<br>`DEEPSEEK_BASE_URL` | **必填** | · Agent 核心对话调度、项目信息与记忆提取（`deepseek-flash`，思考开启、`reasoning_effort=low`）<br>· 检索流程内的问题路由与证据判定节点（`deepseek-flash`，JSON 模式）<br>· 图纸审图批注的 AI 通俗说明（`deepseek-flash`） | 在 DeepSeek 开放平台（platform.deepseek.com）申请 API Key。<br>默认地址：`https://api.deepseek.com` |
| **阿里云百炼** | `QWEN_API_KEY`<br>`QWEN_BASE_URL` | 可选 | 默认不使用；仅在显式将 `RETRIEVAL_EMBED`、`RETRIEVAL_RERANK`、`RETRIEVAL_LLM` 或 `PERSONAL_OCR_PROVIDER` 设为 `qwen` 时启用（`text-embedding-v4` / `qwen3-rerank` / `qwen3.8-flash` / `qwen-vl-ocr`） | 在阿里云百炼控制台申请。<br>默认地址（北京地域）：`https://dashscope.aliyuncs.com/compatible-mode/v1`（其他地域需在设置或 `.env` 中修改地址） |

- **Key 存储安全**：
  - **本地单用户模式（`APP_MODE=local`）**：可在网页“设置”页直接填写并点击“测试连接”，Key 仅保存在本机 `local_settings.json`（已被 `.gitignore` 排除，不进 Git、不进数据库备份、不写入日志或接口返回）；也可写在 `.env` 或环境变量中（读取优先级：环境变量 > `.env` > `local_settings.json`）。
  - **在线 / 局域网模式（`APP_MODE=online`）**：为避免服务器替用户托管 Key 带来泄露风险，网页端不提供 Key 填写页面，Key 仅由部署者配置在服务器的 `.env` 文件中。

---

## 五、规范数据（用户自备 PDF 一条命令生成）

为遵守国家标准的出版版权，公开仓库**不附带规范全文与全量原表截图**，而是提供：
1. **13 本规范清单与校验配方（`regulations/配方/`）**：收录 D01–D13 共 13 本常用规范（含《建筑防火通用规范》GB 55037-2022、《住宅项目规范》GB 55038-2025、《住宅设计规范》GB 50096-2011、《民用建筑设计统一标准》GB 50352-2019、《建筑设计防火规范》GB 50016-2014（2018年版）等；其中 D10《老年人居住建筑设计规范》已整本废止不参与问答检索，可不准备）的条文骨架、替代对照表、单向 SHA-256 正文指纹与数值/规范用词序列。

### 一条命令构建本地完整规范库

自行准备上述规范的官方 PDF（支持只准备部分规范，未准备的规范在直查时会明确提示缺本），放入任意文件夹后运行：

```bash
# 本机运行（Windows 将路径换为 .venv\Scripts\python）
.venv/bin/python -m retrieval.regbuild --pdf ./我的规范PDF目录 --out data/regulations

# Docker 本地单用户版（将 PDF 放入宿主机 ./data/regulation_pdfs/ 目录）
docker compose -f docker-compose.local.yml exec app python -m retrieval.regbuild --pdf /data/regulation_pdfs

# Docker 在线版（将 PDF 放入宿主机 ./data/regulation_pdfs/ 目录）
docker compose exec app python -m retrieval.regbuild --pdf /data/regulation_pdfs
```

- `regbuild` 只需使用智谱 `GLM_API_KEY`（用于扫描件识别、图表定位与向量嵌入）。
- 每条识别出的条文都会自动与配方做四档校验：**`一致`**（正文指纹完全吻合）、**`数值一致`**（指纹不同但所有数字与“应/不应/必须/严禁”等规范用词序列完全吻合，正常入库并在引用旁标注“本条文字由机器识别，未逐字校对”）、**`数值不一致`**（退出问答检索，直查时提示核对原 PDF 页码）、**`缺失`**。
- 支持通过 `人工修正.json` 对个别差异条文对照原 PDF 修正后运行 `--verify-only` 离线重新分档。完整的 13 本规范列表与参数说明详见 [`regulations/README.md`](regulations/README.md)。

---

## 六、系统架构

```mermaid
flowchart TD
    subgraph Frontend["前端（Vite + React + TypeScript）"]
        UI_Project["项目与窗口管理 · 长期记忆 · 多人协作"]
        UI_QA["规范检索视图 · 结构化引用面板 · 个人规范库"]
        UI_Drawing["整套图分块画布 · 两步确认与边界编辑 · 审图批注 / 核对口径 / 图上评论"]
    end

    subgraph AgentLayer["Agent 调度与 HTTP 接口层（FastAPI · agent/）"]
        API["HTTP 接口与权限控制（app.py / auth.py / members.py / mode.py）"]
        Core["Agent 核心循环（core.py）· 项目信息与记忆注入（projects.py / memory.py）"]
        Render["确定性代码渲染（render.py / structured.py）+ 最终引用校对（audit_citations）"]
        DrawingAPI["图纸任务与版本管理（drawing_api.py / check_rules.py / collab.py）"]
    end

    subgraph DispatchLLM["调度模型（只选工具、改写问题、给引导语，不改写规范结论）"]
        DeepSeek_Agent["DeepSeek（deepseek-flash，思考开启）"]
    end

    subgraph RetrievalModule["规范检索模块（retrieval/）"]
        QA_Pipe["regulation_qa：路由（router）→ 检索与重排序 → 证据判定（judge）→ 单条引用校对（audit）"]
        ClauseTools["get_clause（按条文号直查） / search_clauses（按主题检索）"]
        RegBuild["本地规范建库与四档配方校验（regbuild/ · build_kb.py） / 个人规范库（personal/）"]
    end

    subgraph DrawingModule["图纸自查模块（drawing/ · 独立子进程 worker.py）"]
        DWG_Read["LibreDWG 0.13.3 双路读图（dwgread JSON + dwg2dxf）与隐藏图元过滤"]
        Models["平面模型（房间围合 / 门两侧 / 户归组）+ 疏散模型（楼梯 / 前室 / 走道 / 单元）"]
        Confirm_Rule["用户确认 / 边界调整切分合并 / 核对口径确定性匹配 / 重读 DWG 重建"]
        DetRules["确定性规则判定（R1–R16 + R12/DW 一致性）· 审图批注与五档改后复查（revise/）"]
    end

    subgraph DataAndServices["规范数据与外部模型服务"]
        KB["规范知识库与向量索引（用户 regbuild 生成库 / 个人规范库）"]
        GLM_Svc["智谱 GLM 接口（embedding-3 / rerank / glm-ocr / glm-5.3-flash 看图识别）"]
        DS_Svc["DeepSeek 接口（检索路由与判定 JSON 模式 / 批注通俗说明）"]
    end

    UI_Project & UI_QA --> API
    UI_Drawing --> API & DrawingAPI
    API --> Core
    Core <--> DeepSeek_Agent
    Core --> QA_Pipe & ClauseTools
    QA_Pipe & ClauseTools --> Render
    Render --> UI_QA
    DrawingAPI --> DWG_Read --> Models --> Confirm_Rule --> DetRules --> DrawingAPI
    QA_Pipe & ClauseTools & RegBuild <--> KB
    QA_Pipe & RegBuild <--> GLM_Svc
    QA_Pipe <--> DS_Svc
    Models -.->|"可选：无名房间 AI 辅助识别"| GLM_Svc
    DetRules -.->|"可选：批注第二行通俗说明（代码校对）"| DS_Svc
```

---

## 七、评测口径

规范检索开发集 118 题、独立测试集 43 题；准确率分别为 93.81% / 86.78%，严格忠实度为 95.46% / 96.02%。图纸自查埋错 39 项中检出 38 项、另 1 项为需核对，错误通过为 0。样本、版本、评分条件与局限以 [`docs/评测口径.md`](docs/评测口径.md) 第 6 节为准；这些结果不代表工程审查合格率。

单元测试运行：`python -m unittest discover -s tests/unit -t .`。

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

## 八、已知限制

1. **仅支持天正 T3 导出的 DWG**：图纸自查依赖天正建筑图层与构件图元规律，仅支持在天正建筑中执行**“图形导出”（导出为 T3 格式）**将天正专有对象转为普通 AutoCAD 图元后的 DWG 文件；未导出为 T3（仍含天正代理图元）或非天正绘图的 DWG 会给出“导出不完整”或“格式不支持”提示（不扣减额度）。
2. **适用于天正 T3 住宅图纸**：默认按城镇住宅检查；非城镇住宅中依据 GB 55038 的检查项只给“需核对”，改造住宅部分规则只给“需核对”。开发与评测用过独栋与私家住宅、30 层高层住宅、一类高层与小高层住宅标准层、保障房公寓户型；其他类型未评测，见 `docs/评测口径.md` 第 4.1 节。平面模型、疏散模型与规则库（R1–R16）针对住宅建筑设计，不适用于办公楼、商场、医院、厂房等公共或工业建筑。
3. **图纸自查处于 BETA 阶段，“错误通过 = 0”优先于检出覆盖率**：
   - 系统把**“错误通过 = 0”**作为最高底线（绝不把违规项或未读准项美化为没有问题）；
   - 结论档位只有**“问题 / 建议 / 需核对 / 未发现问题”**四档（不使用“通过”一词）；
   - 凡遇到图层不标准、尺寸或文字缺失、构件未能闭合围合、建筑高度靠标高推算或房间类别仅靠推测且可能影响结论时，系统一律判为**“需核对”**，提示建筑师在“确认功能格局”页补充确认或结合原图人工复核；
   - AI 辅助识别仅用于推测无名房间类别，**规则判定 100% 由确定性代码执行**，AI 识别结果不能单独支撑“未发现问题”。
4. **需要联网调用模型服务**：规范检索问答、向量嵌入与重排序、扫描件 OCR 以及图纸 AI 辅助识别/通俗说明需联网访问智谱 GLM 与 DeepSeek 接口（图纸自查可在上传页关闭 AI 开关，关闭后图纸仅在本机由 LibreDWG 与确定性规则处理，不向外部发送任何图纸内容）。

---

## 九、免责声明

> **AI 可能会犯错，结果仅供参考。**

1. 本项目是面向建筑方案与施工图内部快速自查的研究与演示性质开源软件，**所有规范检索回答、条文引用提示、图纸自查批注、虚线修改建议与复查结论仅供参考，不构成任何工程设计文件审批或合规性承诺**。
2. 本项目的输出**不能替代法定施工图设计文件审查机构（审图机构）的审查意见，亦不能替代注册建筑师及各专业工程师的独立核对与专业判断**。
3. 在实际工程设计与施工中，请务必核对并遵循国家及地方现行有效的正式出版标准规范原文。项目作者与贡献者不对因使用本软件或其输出结果而产生的任何直接或间接工程损失承担责任。

---

## 十、贡献指南

我们欢迎建筑师与开发者提交 Bug 报告、规则改进建议或代码 Pull Request！
- 参与开发前请先阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md)（测试运行方法、提交流程与硬性规则摘要）、[`AGENTS.md`](AGENTS.md)（目录地图与 5 分钟上手）以及 [`docs/开发约定.md`](docs/开发约定.md)。

---

## 十一、许可证

本项目采用 **GNU Affero General Public License v3.0（[AGPL-3.0](LICENSE)）** 开源发布。随仓库分发的 LibreDWG 源码包（GPL-3.0-or-later）及各前后端第三方依赖的许可证说明详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
