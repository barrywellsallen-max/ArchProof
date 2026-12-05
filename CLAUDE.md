# 筑查 ArchProof 项目说明（供参与开发的 AI 助手与贡献者阅读）

> 给谁看：**所有参与本项目的 AI 编程助手与贡献者**（文件名 `CLAUDE.md` 为工具自动加载约定，**现行口径对所有开发者与 AI 助手均有效**）。
> 什么时候读：读完 `AGENTS.md` 之后、动手修改代码或文档之前；修改规则口径、配置项后须同步更新本文件对应条目。
> 读完应该能做什么：说出各模块的现行技术决策、配置项、业务口径与评测方法。

通用入口、目录地图与快速命令见 `AGENTS.md`，版本演进历史见 `CHANGELOG.md`。本文件只记录现行口径（“事实只写一处”：`AGENTS.md` 不重复这里的配置与规则细节，只指向本文件对应章节）；各模块代码入口见 `docs/模块速览.md`，概念定义见 `docs/术语表.md`。

## 项目背景
- 面向初中级建筑师的建筑领域垂直 Agent（规范检索 + 图纸自查），支持本地单用户开箱运行与在线 / 局域网多人协作部署（`docs/路线图.md`）。
- 核心能力：
  1. **规范检索**：自然语言问答、跨规范拆解、条文原文引用与双重代码校对。
  2. **图纸自查**：天正 T3 导出的住宅 DWG 解析、两步流程（先在整套图画布上确认功能格局与编辑边界，再执行确定性规则判定 R1–R16 + 一致性核对）、核对口径记忆、图上评论与画笔标注、五档改后复查。
  3. **项目、记忆与协作**：账号注册登录、项目与窗口管理、长期记忆（自动提取、手动管理、导出导入）、项目成员共享与并发冲突保护、操作记录、个人规范库、管理后台（`/admin`）。
- 文档、代码注释、提交说明与 Pull Request 描述一律使用中文。

## 已确定的技术决策
| 事项 | 决定 | 依据 |
|---|---|---|
| Agent 核心（调度）模型 | DeepSeek `deepseek-flash`（思考开启、`reasoning_effort=low`）；设 `AGENT_LLM=glm` 可切换为智谱 GLM `glm-5.3-flash` | `docs/检索模块设计.md` 第 7 节 |
| 图纸通俗说明模型 | DeepSeek `deepseek-flash`（关闭思考）；设 `DRAWING_EXPLAIN_LLM=glm` 可切换为智谱 GLM | `docs/图纸自查模块设计.md` |
| 图纸 AI 辅助识别（看图） | 智谱 GLM `glm-5.3-flash` | `docs/图纸自查模块设计.md` 第 19 节 |
| 检索流程内的两个 LLM 节点 | DeepSeek `deepseek-flash`，关闭思考（JSON 模式，Schema 由代码校验，格式不合格重试 1 次后走原降级路径）；设 `RETRIEVAL_LLM=qwen` 可切换为千问 `qwen3.8-flash` | `docs/检索模块设计.md` 第 8 节 |
| 嵌入 / 重排序 | 智谱 `embedding-3`（1024 维）/ `rerank`（原始分），纯向量候选 18、保留 6；智谱目录门槛 15.5；显式设为 `qwen` 可切回百炼（两套索引按模型命名并存） | `docs/检索模块设计.md` 第 8 节 |
| 检索对 Agent 暴露的工具 | `regulation_qa`、`get_clause`、`search_clauses` | `docs/检索模块设计.md` 第 2 节 |
| 引用校对 | 检索流程内部单条校对 + Agent 最终输出前的统一校对关口 | “不编造”承诺 |
| 检索流程内的 CLARIFY | 保留；Agent 原样转给用户，不重复追问 | `docs/检索模块设计.md` |
| 图纸读取 | LibreDWG 0.13.3：`dwgread -O JSON`（图元以此为准）+ `dwg2dxf`（核对数量、补文字）；R2007+ 原始 JSON 中文不完整时先 `dwgrewrite --as r2000` 再读文字与名称（`model.json_unicode_intact`，× ° ± 用 `fix_tu_str`）；本机二进制放 `tools/libredwg/`（不入库，环境变量 `LIBREDWG_DIR`） | `docs/图纸自查模块设计.md` 第 3 节 |
| 图纸构件识别 | 自研规则识别（天正 T3 图层、门窗块、编号属性、尺寸标注）；无名房间类别可用 AI 辅助识别，规则判定不使用 AI | `docs/图纸自查模块设计.md` |

## 部署约定
- 所有功能必须能在 Linux（Docker）与主流桌面环境运行；Docker 交付包含在线/局域网版（`docker compose up -d --build`）与本地单用户版（`docker compose -f docker-compose.local.yml up -d --build`），附 `.env.example`（只列变量名与默认值，不含真实 Key）、健康检查接口与中文部署指南（`docs/部署说明.md`）。
- 代码默认值与 `.env.example` 一律为上线值；开发期开关 `DRAWING_DAILY_LIMIT` / `DRAWING_REVISE_QUOTA` / `DRAWING_RETENTION_HOURS` / `DRAWING_RESULT_RETENTION_DAYS` = 0 仅用于本地或开发测试环境的 `.env`（关闭时启动日志、`/api/health` 的 `drawing.notices` 与后台均提示“仅限开发”）；正式部署前按 `docs/部署说明.md` 第 14.6 节检查。
- 在线模式（`APP_MODE=online`）不提供网页端填写 API Key，Key 只由部署者写入服务器 `.env`；本地单用户模式（`APP_MODE=local`）通过网页“设置”页填写 Key 并保存在本机 `local_settings.json`（见下文“Agent 与接口”）。
- `uvicorn` 必须单进程运行（`--workers 1`），因为每日额度、并发闸门、登录失败计数、每 IP 注册上限与停止生成登记均在进程内维护。

## 目录（详见 AGENTS.md 第 3 节）
`agent/` 调度层与 HTTP 接口 · `retrieval/` 规范检索、建库工具与个人规范库 · `drawing/` 图纸自查 · `web/` 前端与 e2e · `regulations/` 规范清单、校验配方 · `eval/` 评测脚本与基线 · `tests/` 单元测试与开发集 · `scripts/` 运维与评测脚本 · `deploy/` Docker 部署文件与 LibreDWG 源码包 · `docs/` 设计、接口与规则文档 · `survey/` 需求调研总结。
不入库：`.env`（绝不提交、打印、写日志）、`agent_data/`（会话、日志与设置文件）、`tools/libredwg/`、`*.db`、用户上传的图纸与规范 PDF、本地生成的规范库全文数据。

## 环境
- `.env` 主要变量名：`GLM_API_KEY`、`GLM_BASE_URL`、`GLM_MODELS`（智谱，默认负责嵌入、重排序、扫描件识别与图纸看图，必填）；`DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODELS`（DeepSeek，默认负责对话调度、检索路由与判定、图纸通俗说明，必填）；`QWEN_API_KEY`、`QWEN_BASE_URL`、`QWEN_MODELS`（百炼，可选回退）；`APP_MODE`、`LOCAL_SETTINGS_FILE`、`LOCAL_TRUST_PROXY`（本地单用户模式）；`REGULATION_DIR`（本地规范库根目录）。完整配置项见 `.env.example`。
- Windows 开发：Python 3.12，使用 `py -3` 或 `.venv\Scripts\python`；依赖安装在根目录 `.venv`，新增依赖须同步写入 `requirements.txt`（运行镜像依赖同步 `requirements-app.txt`）。
- Linux / 容器开发：`bash scripts/cloud_setup.sh` 初始化虚拟环境、前端依赖并编译 LibreDWG，命令使用 `.venv/bin/python`；详见 `docs/云端开发环境.md`。

## 工作规则（硬性；完整 16 条见 docs/开发约定.md 第 1 节）
1. 检索提示词与 Schema（`retrieval/qa/prompts/`）保持版本化管理，默认版本由 `retrieval/config.py` 的 `PROMPT_VERSIONS` 指定，不随意改动。
2. 每完成一步须运行单元测试与对应评测集；非判定类改动（前端、文档、脚本等）不得改变图纸单次检查与改后复查的评测结果。
3. 涉及规范条文的输出，编号、数值、强制性与时效一律来自规范库与工具结果，不得由模型凭记忆补充；回答正文由代码渲染。
4. 图纸自查“错误通过”必须为 0（AI 关、AI 开两套均须满足），改后复查“错判已解决”必须为 0；规则判定只使用确定性代码。
5. **测试集不在仓库中**（规范检索与图纸自查均如此）：`tests/testset/` 只有 `README.md` 与模板，任何时候不得索要、寻找、读取或推测测试集，不得根据测试集结果调参。
6. 不用 `git add -A` / `git add .`，提交前逐个核对文件，不把临时截图或评测生成物带入提交；`eval/llm_judge/` 评分标准与代码未经专门任务要求不作修改。
7. 每个任务使用独立分支，Pull Request 指向 `main`，经审查与自动化测试通过后合并。

## 规范数据
- 用户自备 PDF 生成规范库：`python -m retrieval.regbuild --pdf <文件或目录> --out data/regulations`；按 `regulations/配方/` 做四档校验（`一致` / `数值一致` / `数值不一致` / `缺失`），一致条文按配方验证；数值一致与数值不一致条文保留“文字差异待复核”的自建校验值，缺失不写入；支持通过 `人工修正.json` 对照原 PDF 修正后运行 `--verify-only` 离线复核，加 `--no-embed` 可完全离线运行（详见 `regulations/README.md`）。
- `REGULATION_DIR` 指向含 `规范库/`、`build/` 的根目录；未显式设置时按顺序查找本地生成目录（`/data/regulations/`、`data/regulations/`）（须含 `规范清单.json`）；公开仓库没有示例库；`RETRIEVAL_BUILD_DIR` 可单独覆盖索引目录。缺本时保留清单并在精确查询时说明未提供该本 PDF；自建库中`数值不一致`的条文退出问答检索、直查时提示对照原 PDF 核对；`数值一致`但文字未逐字校对的条文在引用旁由代码加注。缺库时本地模式可启动图纸功能，规范检索提示未找到规范库；在线模式和评测脚本要求先建库。
- 规范清单共 13 本（D01–D13；含 D11 GB 55038-2025、D12 GB 50096-2011、D13 GB 50016-2014（2018年版）等）；其中 D10《老年人居住建筑设计规范》已整本废止，不参与问答检索、仅支持精确查询。
- 记录头部含“替代条文”“附图”字段（`tests/unit/test_n14_fields.py`）。
- 废止强条如实标注（`时效 = 强制性条文已废止（依据…，自…起）`，部分废止精确到款；部分款强条写法见 `docs/检索模块设计.md` 第 3 节），替代关系定义在 `替代对照表.json`。
- 已被现行条文整条替代（状态为已确认、全条废止、有对应且非“部分对应”）的废止条文默认退出问答检索（`build_kb.retired_from_qa`，D13 共 103 条），但 `get_clause`、废止提示与替代条文照常；有附图的替代条文其附图随之展示；当替代条文所在规范在本地未生成（如仅用部分 PDF 建库）时，原条文保留在问答检索中。
- 含表格 / 图片的条文：表格内数值不进向量文本，回答中不复述表格数值，直接附原表截图（“附图”字段）。D12 的参考 PDF 页码与正式出版物不一致：库内保留页码，界面不显示页码。
- 提示词默认版本：`router` v5、`judge` v3（个人规范库参与时为 `judge` v4）、`rewrite` v1，见 `retrieval/config.py` `PROMPT_VERSIONS`。

## Agent 与接口
- 本地启动：`.venv\Scripts\python -m uvicorn agent.app:app --port 8000`（Linux / macOS 用 `.venv/bin/python`），健康检查 `GET /api/health`；接口说明见 `docs/检索模块设计.md` 第 7 节。
- 回答正文一律由代码从工具结果渲染（`agent/render.py`、`agent/structured.py`），调度模型只负责选工具、改写问题、可选给出一句引导语，不改写规范结论；前端按结构化字段（含 `structured`）渲染，不拼写、不改写。
- 调度模型：`AGENT_LLM` = `deepseek`（默认，上线值；`deepseek-flash`，思考开启、`reasoning_effort=low`，回传 `reasoning_content`）/ `glm`（切回智谱 GLM）；通俗说明 `DRAWING_EXPLAIN_LLM` 默认 `deepseek`（关闭思考）；图纸 AI 辅助识别使用智谱 GLM。
- 启动模式 `APP_MODE`（`online` 默认、上线值 / `local` 本地单用户）：本地模式无登录、无多账号与管理后台，只接受本机访问（`127.0.0.1` / `::1`，Docker 本地版由端口绑定与 `LOCAL_TRUST_PROXY=1` 配合），额度不拦截（用量照记）、图纸与结果不自动删除，Key 在设置页填写并存入本机 `local_settings.json`（读取顺序：非空环境变量 > `.env` > 设置文件 > 内置默认地址，调用时读取、保存后免重启生效）；**在线模式行为完全独立不变**；内置用户 `LOCAL` 只在本地模式可用，在线模式启动时自动停用且用户名 `local` 不可注册；规格见 `docs/本地单用户模式设计.md`，代码中只通过 `agent/mode.py` 判断模式。
- 数据库 `AGENT_DB`（默认 `agent_data/agent.db`）；评测与冒烟脚本各用独立的库。反馈接口须带 `session_id`，同一轮多次评价以最后一次为准。
- 时间控制：整轮预算 `TURN_BUDGET_S`（60 秒）；调度模型单次 20 秒、重试 1 次；项目信息提取 15 秒；会话首轮用用户原话预执行 `regulation_qa`（`AGENT_PREFETCH=0` 可关闭）；`regulation_qa` 上限为整轮剩余 − `FALLBACK_RESERVE_S`（10 秒），超时改用 `search_clauses`（`fallback_from`）；整轮不超过 `TURN_BUDGET_S` + 2 秒。
- 在线模式下 `/api/*`（`health`、`auth/login`、`auth/register`、`auth/secq`、`auth/reset`、`logout` 除外）与 `/figures/*` 须带登录 Cookie（`session_token`）；采用账号制（用户名 + 密码，登录与注册分开：`POST /api/auth/register` 遇用户名占用返回 409 `username_taken`；`POST /api/auth/login` 只登录已有账号，用户名不存在与密码错误统一返回 401 `wrong_credentials`；支持密保问题重置与后台一次性临时密码）；统计脚本为 `python scripts/report.py`。
- 项目与窗口：`projects` 表与 `sessions` 扩展列（`project_id` / `kind` / `title` / `drawing_series_id` / `info_mismatch`），接口 `/api/sidebar`、`/api/projects*`、`PATCH /api/session/{sid}`；关联了图纸的会话一律为图纸窗口（`kind='drawing'`），同一图纸系列只对应一个窗口（已有窗口时其他会话关联返回 409 `drawing_window_exists`）；项目内窗口（`project_id` 非空、项目未删除、`info_mismatch=0`）读写项目 `info_json`，单轮提问中与项目信息不同的值只用于本轮并返回 `project_conflicts`；删除项目或图纸窗口时按图纸系列级联清除图纸结果与文件（有图纸排队或检查中返回 409）。
- 多人协作（在线模式）：`agent/members.py` 与 `project_members` 表（`GET/POST /api/projects/{pid}/members`、`DELETE …/members/{uid}`、`POST …/leave`，每项目最多 10 人含所有者）：所有者与成员可访问项目（项目信息成员可改；改项目名/说明、删项目、增删成员仅限所有者，成员返回 403 `owner_only`），非成员一律返回 404；项目内的图纸窗口、图纸、项目记忆与核对口径对项目成员共享，规范检索窗口仍归个人私密；共享图纸窗口里调度上下文只取发言人自己的轮次；图纸提交接口（确认 / 重新检查 / 给出口径）可带 `base_version`、项目信息修改可带 `base_updated_at`，已被他人修改时返回 409 `stale_version`；项目内改动记入 `project_events`（`agent/events.py`，`GET /api/projects/{pid}/events`）；存库文字固定写“依据你确认的…”，**只在接口返回层且项目有其他成员时**，由 `agent/collab.py` 将他人确认或给出的口径动态改写为“依据 X 确认的…”“按 X 在「…」的核对口径”。
- 记忆：`memories` 表（`agent/memory.py`）；用户消息命中线索词时自动提取，只注入调度上下文（`较早对话的摘要` 之前，最多 20 条、`uses+1`），不进检索内部节点、`regulation_qa` 参数与图纸判定；无生效记忆时调度输入逐字节不变；项目内窗口共用项目记忆（上限 50 条），未入项目窗口为窗口记忆（上限 20 条）；支持查看 / 添加 / 编辑 / 忘记与按固定 Markdown 格式导出（含 `/api/memories/export-all` 导出全部项目记忆 ZIP）及两步校验导入。
- 图上评论标注与画笔标注：`POST /api/chat` 与 `/api/chat/stream` 支持可选 `anchor`（图上世界坐标 mm：`{view_id?, x, y, kind: point/stroke, stroke?（≤ 500 点）, thread_id?}`；仅图纸窗口接受）；后端按位置定位检查对象（`drawing_tools.locate`：批注框 → 房间多边形 → 离门 ≤ 1 m → 空白）写入 `turns.anchor_json`；带位置的轮次在调度上下文多一行位置上下文（无位置时逐字节不变）；用户在评论中明确要求修改时，助手通过 `drawing_apply_change` 直接修改（限 `waive` / `resolve` / `room_category` / `door_sides` 四类，参数由代码校验，生成新的判定版本，可一键撤销），评论不再产生 `rule_proposal` 提议卡片；要改房间边界时引导“回到功能格局修改”；`GET /api/session/{sid}/comments` 获取评论串。
- 停止生成与重新生成：进程内登记 `request_id`（`agent/cancel.py`），`POST /api/chat/cancel` 标记停止；被停止的轮次只记入 `cancelled_turns`，不进对话历史、左栏、统计、记忆或项目信息；`regenerate_of` 满足同一用户、同一窗口、同问题、确已停止且未用过时可免扣额度重新生成一次。

## 管理后台
- `/admin`（普通界面无入口），接口 `/api/admin/*`；管理员分主管理员（唯一）与普通管理员：第一个管理员用根目录 `创建管理员账号.bat` / `create_admin.sh`（即 `scripts/admin.py setup`）注册为主管理员，之后由主管理员在后台添加其他管理员（一次性临时密码，首次登录须改密）、停用、恢复、重设、删除并查看操作记录；密码 scrypt 哈希，可在后台“管理员账号”页修改自身用户名或密码（`POST /api/admin/account`）；后台只做查看与用户管理，不提供修改提示词、配置或回答内容的功能；用户管理页支持编辑画像标签、停用 / 恢复账号、生成 12 位一次性临时密码（只显示一次）。
- 对话与图纸记录、统计与导出一律以用户编号（`U001`……，不重复使用）与画像标签标识，不存真实姓名。
- 统计口径在 `agent/admin_stats.py`：好评率、问题解决率、规定任务（前 `TASK_QUESTION_COUNT` 条）与自主提问；图纸对话轮不占规定任务序号、不计入规范检索指标。

## 图纸自查
- 底线：**“错误通过”= 0**，读图任何不确定均传递为“需核对”；**规则判定只用确定性代码**，条文原文一律由 `get_clause` 取得。改后复查**“错判已解决”= 0**。
- 档位：**问题 / 建议 / 需核对 / 未发现问题**（结果中不使用“通过”作为结论）；房间类别可信度分 **高**（正常判定）/ **中**（规则推测的：问题、建议封顶为需核对，未发现问题保留；只有 AI 判断且无佐证的：按 AI 类别 + 规则候选逐类判定，全部一致才采用）/ **低**（不判只汇总）；完整定义见 `docs/术语表.md`“可信度”。
- AI 辅助识别默认开启（`DRAWING_PLAN_AI=1`，上传页可按任务关闭）；只有 AI 判断的房间不能单独支撑“未发现问题”，但有对应图上佐证（卫生间便器/洗浴器、厨房灶台/水池、卧室床）时可信度为高并注明“房间类别为 AI 推断”；公共交通空间只单向使用 AI。批注第二行通俗说明（`DRAWING_EXPLAIN_AI`）经代码校对、后台异步补出。页面固定显示免责声明“AI 可能会犯错，结果仅供参考。”。单元测试默认关闭模型调用。
- 平面模型与疏散模型在检查子进程中复用已读图元运行（超时上限 `DRAWING_PLAN_TIMEOUT_S`、`DRAWING_EGRESS_TIMEOUT_S`），超时或出错时依赖它的规则判“需核对”（R4 退回原方法）。建筑高度优先级：用户填写 / 项目信息 → 图中文字 → 标高推算（依赖推算的结论最多需核对），读不到时提示“请补充建筑高度”。
- 检查项带稳定 `object_id`、可读定位与 `figures`；顶层 `issues[]` 汇总问题与建议；图纸一致性（R12 面积对账 / DW 门窗表核对）在 `consistency` 字段中，不计入规范问题数，有出入一律判“需核对”。
- 接口 `agent/drawing_api.py`（详见 `docs/图纸自查接口说明.md`）：每份图纸独立子进程，整份超时 `DRAWING_TIMEOUT_S`；“格式不支持”“导出不完整”不扣额度；重新检查只修正输入信息、不改限值，不扣额度。
- 两种版本：图纸版本 `revision`（第 N 版 = 第 N 次上传文件）≠ 判定版本 `version`（在同一版上确认功能格局、应用核对口径或重新检查）。
- 两步确认与边界编辑：建出平面模型后默认停在 `confirm.status = pending`，支持确认/修改 16 类房间、门两侧（含“阳台/平台”，R4 不检查阳台门宽）与门开向（用于 R15），支持调整房间边界（离墙 ≤ 250 mm 自动吸附墙内侧）、切分与合并（含跨墙合并，面积为两块之和并注明“依据你修改的边界”），丢门或重叠 > 0.5 m² 返回 422 `invalid_boundary`；确认涉及疏散相关房间/门或边界修改时，在子进程重读原 DWG 重建平面与疏散模型并保存 `analysis_v{n}.json`；上传第 N 版图纸时按几何位置与 R8 面积误差带自动预填沿用第 N−1 版的确认与边界修改。保留期只对在线模式有效：图纸文件 `DRAWING_RETENTION_HOURS` 默认 24 小时、检查结果 `DRAWING_RESULT_RETENTION_DAYS` 默认 7 天；本地模式不删除、也不显示保留期。改后复查只读对比摘要（按位置 + 类别对应，不用句柄），结论五档。
- 核对口径（规则 V0.8 / V0.8.1）：对原识别为推测 / AI 推测 / 未识别且未改过边界的房间给出非疏散 12 类之一的结论并记为核对口径（存 `check_rules` / `check_rule_exclusions` 表），按名称、门数、面积上限（+0.5 m² 向上取 0.5 m² 倍数）、相邻高可信度 7 类确定性匹配；对不一致的洁具/灶台/水池/床（V0.8.1 起佐证与口径类别一致时照样套用）、外窗、超面积、已确认、改过边界、名称确定与单处排除做硬排除；优先级为用户确认 > 核对口径 > 识别，多条冲突不套用；支持预览、单处排除、改措辞、暂停/恢复与撤销，均不计额度。
- 规则详情见 `docs/图纸自查规则_V0.1.md` 至 `docs/图纸自查规则_V0.12.md`；界面约定见 `docs/图纸自查接口说明.md` 第 11 节。

## 个人规范库
- 扫描件识别默认使用智谱（`PERSONAL_OCR_PROVIDER=glm`）；切换嵌入模型后可用 `python scripts/personal_reindex.py --apply` 仅重算已有分块向量而不重新识别 PDF。
- 用户上传规范 PDF 加工为同格式记录与个人索引，默认只对上传者可见；在线模式下上传者可按本共享到自己所在的项目，项目成员在该项目窗口里只能检索与只读查看条文，回答注明上传人，上传者退出项目、删除文件或取消共享即失效（管理后台只看数量，对引用了个人库的对话轮遮盖个人库部分）；文件存放在 `PERSONAL_LIB_DIR`（部署为 `/data/user_library`，不入库、不进镜像、不在每日数据库备份中）。
- 检索范围 `all` / `official` / `personal` 由服务端按登录身份构造，不进工具 Schema；**仅使用官方库或无可用个人库文件时，代码路径与无个人库时完全一致**（由 `TestOfficialRegression` 保证）。只依据个人库的要点由代码加注；废止提示与替代条文只来自官方数据。

## 评测方法与基线对比
- 对外公开的完整评测原则、指标定义与复现步骤见 `docs/评测口径.md`（现有结果及其样本与版本限制见第 6 节）。
- 规范检索开发集：`tests/devset/devset_v2.2.json`（118 题，默认；旧版题库和基线未提供时跳过对应比较）；单轮评测 `python -m eval.devset_eval`，Agent 全量评测 `python -m eval.agent_eval`；一键评测 `python scripts/run_eval.py --set dev --runs 2`（公开副本不含旧基线，自动跳过比较）；准确率与忠实度离线汇总工具在 `eval/llm_judge/`。


### 当前交互与部署能力（11/26–11/29）

- 门口径（V0.9）：支持按确认后的门两侧空间、类型与开启方向核对；规则细则见 V0.9 规则文档。
- 不适用口径（V0.10）：可将指定对象标为不适用，保留来源与撤销入口；这属于用户给定的检查范围，不计作系统自动判定通过。
- 评论与助手修改（V0.11）：助手可根据评论自主修改审查结果，修改受范围、版本与预算约束并记入操作记录，支持撤销；评论与备注也可形成核对口径建议。
- 外观支持配色与明暗模式；边界编辑支持端点菜单、Shift 锁定以及撤销/重做。
- 发布包支持一键启动；没有规范库时，本地模式仍可进行图纸自查与项目管理，规范检索须先用自己的 PDF 建库。在线模式缺库时明确提示并拒绝启动。
- 规范时效监测在管理后台提醒更新，只提醒、不自动改库；部署与定时器说明见 `docs/部署说明.md` 第 16 节。
