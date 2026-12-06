// 接口返回的数据结构（见 agent/app.py、agent/core.py、docs/检索模块设计.md）

export type Tier = 'official' | 'personal'
export type Scope = 'all' | 'official' | 'personal'

export type Mode =
  | 'FULL' | 'LIMITED' | 'FALLBACK' | 'CLARIFY' | 'OUTLINE' | 'DEPRECATED'
  | 'GET_CLAUSE' | 'NOT_FOUND' | 'SEARCH' | 'CHAT' | 'DRAWING'

export interface Deprecation { deprecated: boolean; scope: string; basis: string; date: string; note: string }

export interface FigureInfo { path: string; url: string; owner_clause: string; owner_source: string; abolished_no_match: boolean }

export interface Appendix { appendix: string; note: string; figures: string[]; figure_urls?: string[] }

/** 来源层级（个人规范库，docs/个人规范库接口说明.md 第 6 节）：官方库条目 tier = official、tier_labels = []；个人库条目带标签与文件 id。
 *  来源文件已删除的个人库条目：source_deleted = true，source_note 为提示，原文与截图已清空。官方库条目没有 source_deleted 字段。 */
export interface TierInfo {
  verification_note?: string
  verification_warning?: string
  tier?: Tier
  doc_id?: string
  tier_labels?: string[]
  source_deleted?: boolean
  source_note?: string
  /** 管理后台的详情与导出：个人库部分已由后端替换为 { tier, hidden: true, note }（或 text），其余字段都不存在，前端只显示这句提示 */
  hidden?: boolean
  note?: string
}

export interface Citation extends TierInfo {
  citation_id: string
  standard_code: string
  standard_name: string
  clause_id: string
  quote: string
  status: string
  mandatory: string
  deprecation: Deprecation
  figures: string[]
  figure_urls: string[]
  figure_info?: FigureInfo[]
  related_appendices: Appendix[]
  page: string
  audit: string
  audit_reason: string
  audit_note: string
  used: boolean
}

// figures：替代条文的附图（11/07 起随替代条文展示）；partial：项目开发者确认为"部分对应"的替代条文
export interface Replacement extends TierInfo { standard_code: string; standard_name: string; clause_id: string; text: string; figures?: string[]; partial?: boolean; unavailable_note?: string }

/** 废止提示中随替代条文展示的附图（回答未引用该替代条文时才给出，11/07） */
export interface ReplacementFigures { standard_code: string; clause_id: string; figures: string[] }

export interface DeprecationNotice extends TierInfo {
  kind?: 'forward' | 'reverse'
  standard_code: string
  standard_name?: string
  clause_ids: string[]
  scope: string
  basis: string
  date: string
  replacements: Replacement[]
  no_direct_match: boolean
  figures: string[]
  replacement_figures?: ReplacementFigures[]
  text: string
}

export interface OutlineGroup { standard_name: string; standard_code: string; chapter: string; sections: string[]; score: number }

export interface FoldedGroup {
  standard_code: string
  standard_name: string
  section: string
  title: string
  count: number
  item_ids: string[]
}

export interface ClauseResult extends TierInfo {
  library_notice?: string
  status: string // 找到 / 整本规范已废止 / 规范未收录 / 条文不存在
  message: string
  standard_name: string
  standard_code: string
  standard_status: string
  clause_id: string
  record_id: string
  text: string
  page: string
  page_note: string
  mandatory: string
  deprecation: Deprecation
  replacements: Replacement[]
  replacement_note: string
  figures: string[]
  figure_urls: string[]
  figure_info?: FigureInfo[]
  related_appendices: Appendix[]
  deprecation_notices?: DeprecationNotice[]
}

export interface SearchItem extends TierInfo {
  standard_name: string
  standard_code: string
  clause_id: string
  text: string
  standard_status: string
  mandatory: string
  deprecation: Deprecation
  page: string
  figures: string[]
  figure_info?: FigureInfo[]
}

export interface SearchResult {
  library_notice?: string
  query: string
  results: SearchItem[]
  filtered: { standard_code: string; clause_id: string }[]
}

export interface Point {
  no: number
  text: string
  cites: string[]
  abolished_cites: string[]
  pending: string[]
  /** 只依据个人库的要点才有文字；官方要点为空字符串 */
  personal_note?: string
}

export interface Structured {
  kind: 'qa' | 'chat' | 'drawing'
  prefix?: string
  points?: Point[]
  folded_count?: number
  plain?: string
  unconfirmed?: { missing: string[]; failed: string[]; limited_note: boolean }
  reasons?: string[]
  error?: boolean
  text?: string
}

export interface ProjectUpdate { 字段: string; 原值: string | number | null; 新值: string | number | null }
export type ProjectInfo = Record<string, string | number>

export interface RuleProposal {
  task_id: string
  object_id: string
  category: string
  kind?: RuleKind
  rule_id?: string
  door_target?: string
  source?: 'model' | 'keyword'
  understood_text?: string
  target_desc?: string
  target_place?: string
  can_apply?: boolean
  reason?: string
  text?: string
  label?: string
  adopted?: boolean
}

export interface AppliedChangeItem {
  action: 'waive' | 'resolve' | 'room_category' | 'door_sides'
  scope: 'single' | 'similar'
  object_id: string
  rule_id?: string | null
  label: string
  before: string
  after: string
  count: number
  text: string
}

export interface AppliedChange {
  change_id: string
  task_id: string
  version?: number | null
  version_kind?: string | null
  undo_version?: number | null
  status: 'applied' | 'undone' | 'processing' | 'failed'
  actor?: string
  items: AppliedChangeItem[]
  undo_allowed?: boolean
  error?: string
}

export interface ChatResult {
  /** 阶段 3 任务 ④：评论标注 / 画笔标注的轮次带回位置（含后端按位置找到的检查对象） */
  anchor?: CommentAnchor
  /** 阶段 4 任务 ③：图上评论由代码附带的核对口径提议（不自动保存，点打开进入 Ⓔ 浮窗） */
  rule_proposal?: RuleProposal
  /** V0.11：助手按评论自主修改审查结果 */
  applied_change?: AppliedChange
  /** 阶段 7：图纸窗口评论中收录 / 拒收我的规则回复卡片 */
  my_rule?: CommentMyRule
  library_notice?: string
  /** 阶段 6：引用里有处于"核对中"（本地版：有新动态）的规范时才有 */
  reg_notices?: RegNoticeRef[]
  session_id: string
  turn_id: number
  turn_index: number
  original_question: string
  rewritten_question: string
  answer: string
  answer_mode: Mode
  route: string
  lead: string
  structured: Structured | null
  citations: Citation[]
  deprecation_notices: DeprecationNotice[]
  outline: OutlineGroup[]
  folded_groups: FoldedGroup[]
  folded_items: unknown[]
  clarification?: { message: string; missing_information: string[] }
  clause: ClauseResult | null
  search: SearchResult | null
  project_info: ProjectInfo
  project_updates: ProjectUpdate[]
  /** 阶段 2：项目内窗口里，本轮说的值与项目信息不同的字段（只用于本轮，不自动改项目）；不在项目里时为 [] */
  project_conflicts?: ProjectConflict[]
  /** 阶段 2：本轮写入的记忆与提示（不进回答正文）；没有写入时为 [] / 空串 */
  memory_updates?: MemoryUpdate[]
  memory_notice?: string
  degraded: string[]
  notice?: string
  /** 项目信息提取失败且消息有项目信息迹象时的提示（回归评测修复，10/20）；为空时不显示 */
  project_notice?: string
  fallback_from?: string
  fallback_error?: string
  /** 关联图纸的对话中，图纸相关回答（answer_mode = DRAWING）带的任务信息 */
  drawing?: DrawingRef
  /** 本轮实际使用的检索范围与参与的个人文件数（个人规范库） */
  scope?: { scope: Scope; personal_docs: number }
}

export type Resolution = 'resolved' | 'partial' | 'unresolved' | 'skipped'

export interface SessionItem {
  kind?: 'qa' | 'drawing'
  id: string; title: string; updated_at: number; turns: number; resolution?: Resolution | null
  /** 待后端补充（docs/图纸自查_前端待后端补充.md）：会话列表直接带上关联的图纸任务；没有时前端逐个查询 GET /api/session/{sid}/drawing */
  drawing_task_id?: string | null
}

/** 阶段 5：共享项目的图纸窗口里每轮的发言人（Agent 的回复归提问的人）；其他情况不返回 */
export interface Author { uid: string; username: string }
export interface RestoredTurn {
  author?: Author
  turn_id: number
  turn_index: number
  created_at: number
  user_message: string
  answer: string
  answer_mode: string
  result: ChatResult | null
  legacy: boolean
  feedback: { rating: 1 | -1; reason: string } | null
}

/* ---------- 阶段 3 任务 ④：评论标注与画笔标注（接口：docs/检索模块设计.md 第 7 节 anchor 与 GET /api/session/{sid}/comments） ---------- */
/** 评论在图上的位置：坐标是整套图世界坐标（mm，Y 向上，与 /layout 一致）；object 由后端按位置找（批注 / 房间 / 门 / 空白），前端只显示 */
export interface CommentAnchor {
  view_id: string | null; x: number; y: number; kind: 'point' | 'stroke'
  /** 画笔线条的点（最多 500 个，世界坐标） */
  stroke?: [number, number][]
  view_title?: string
  object?: { object_id: string; kind: '批注' | '房间' | '门' | '空白'; label: string; rule_codes: string[] }
}
/** 发送时的位置：thread_id 为空 = 新开一条评论；非空 = 在这条评论（第一轮的 turn_id）下回复 */
export type CommentAnchorIn = Omit<CommentAnchor, 'view_title' | 'object'> & { thread_id?: number }
export interface CommentThreadData { thread_id: number; anchor: CommentAnchor; created_at: number; turns: RestoredTurn[] }

export interface Quota { daily_limit: number | null; used_today: number; remaining: number | null; reset_at: string | null }
export type Appearance = { palette: 'xuanzhi' | 'qingzhuan' | 'tonglv' | 'zitan'; mode: 'light' | 'dark' | 'system' }
export interface Me extends Quota { appearance?: Appearance; uid: string; username: string | null; must_change?: boolean; need_secq?: boolean; mode?: 'local' }
export interface AuthLoginResult extends Quota { ok: boolean; created: boolean; need_secq: boolean; must_change: boolean; uid: string; username: string }
export type Provider = 'qwen' | 'deepseek' | 'glm'
export interface RegulationStatus { source: string; books_total: number; books_ready: number; missing: string[]; missing_names: string[]; grades: Record<string, number> }
export interface Health { status?: string; version?: string; mode: 'online' | 'local'; keys_ready: Record<Provider, boolean>; keys_required: Provider[]; regulations?: RegulationStatus; drawing_keys_missing?: boolean; library_build_command?: string }
export type RuntimeKind = 'release' | 'docker' | 'source'
export interface UpdateAsset { name: string; download_url: string; size: number; sha256: string }
export interface UpdateSteps { command: string; steps: string[] }
export interface UpdateCheckResult {
  ok: boolean
  message?: string
  current_version: string
  latest_version?: string
  tag_name?: string
  has_update?: boolean | null
  version_status?: 'update_available' | 'up_to_date' | 'unknown'
  published_at?: string
  release_notes?: string
  release_url: string
  asset?: UpdateAsset | null
  runtime: RuntimeKind
  can_auto_update: boolean
  update_steps: UpdateSteps
}
export interface UpdateLastResult {
  ok: boolean
  from_version?: string
  to_version?: string
  restored_version?: string
  message: string
  detail?: string
  at?: number
}
export interface UpdateStatus {
  boot_id: string
  current_version: string
  runtime: RuntimeKind
  can_auto_update: boolean
  status: 'idle' | 'downloading' | 'verifying' | 'preparing' | 'restarting' | 'failed' | 'cancelled'
  phase: 'idle' | 'downloading' | 'verifying' | 'preparing' | 'restarting' | 'failed' | 'cancelled'
  target_version: string
  downloaded_bytes: number
  total_bytes: number
  percent: number
  message: string
  error: string
  last_result: UpdateLastResult | null
  leftover_warning?: string
  update_steps: UpdateSteps
}
export interface LocalSettings { mode: 'local'; file: string; items: Record<string, { set: boolean; hint: string; source: 'env' | 'dotenv' | 'settings' | 'default' | 'none'; editable: boolean; value?: string }> }
export type ConnectionResult = Record<Provider, { ok: boolean; error: 'auth' | 'network' | 'timeout' | 'other' | ''; skipped: boolean }>

export interface RegBuildFile { name: string; size: number }
export interface RegBuildUploadResp { batch_id: string; files: RegBuildFile[]; total_size: number; skipped: { name: string; reason: string }[] }
export interface RegBuildIdentified {
  file: string
  status: 'matched' | 'skipped' | 'duplicate' | 'error'
  dirname: string
  code: string
  name: string
  how: string
  reason: string
}
export interface RegBuildMissingBook { dirname: string; code: string; name: string; optional?: boolean }
export interface RegBuildBookResult {
  dirname: string
  code: string
  name: string
  how: string
  clause_count: number
  grades: { 一致: number; 数值一致: number; 数值不一致: number; 缺失: number }
}
export interface RegBuildCurrentBook { dirname: string; code: string; name: string; stage: string }
export interface RegBuildStatus {
  boot_id: string
  status: 'idle' | 'running' | 'done' | 'failed' | 'cancelled'
  phase: 'idle' | 'identifying' | 'building' | 'indexing' | 'done' | 'failed' | 'cancelled'
  batch_id: string
  started_at: number | null
  finished_at: number | null
  elapsed_s: number
  total: number
  current: number
  current_book: RegBuildCurrentBook | null
  identified: RegBuildIdentified[]
  catalog_total: number
  missing_books: RegBuildMissingBook[]
  books: RegBuildBookResult[]
  reports: string[]
  logs: string[]
  error: string
  can_auto_restart: boolean
  restarting: boolean
}

export interface StandardInfo {
  code: string
  name: string
  status: string
  effective_date: string
  whole_abolished: boolean
  qa_enabled: boolean
  partial_deprecation: { by: string; since: string; count: number } | null
  /** 阶段 6：只有这本规范处于"核对中"（本地版：有新动态）时才有 */
  notice?: StandardNotice
}

/** 阶段 6：规范时效公告的变化类型（后端给出的原文，前端不改写） */
export interface StandardNotice { id: number; change_type: string; title: string; published_date: string; source_url: string }
/** 阶段 6：回答引用的规范有新的官方公告时，结构化返回里多这一项（回答正文末尾的那句话由后端附，前端只按字段显示提示块） */
export interface RegNoticeRef {
  code: string; name: string; change_type: string; published_date: string; source_url: string
  /** 后端写进回答正文末尾的那句固定写法（去掉"公告原文：链接"），前端原样显示；方案第 10 节，缺失时前端兜底 */
  text?: string
}

export type StageKey = 'understand' | 'retrieve' | 'verify' | 'compose'
export type StageStatus = 'todo' | 'now' | 'done' | 'skipped'

export const PROJECT_FIELDS = ['建筑类型', '建筑高度', '层数', '用地性质', '所在地区', '耐火等级'] as const

/* ---------- 图纸自查：字段以 docs/图纸自查接口说明.md 与 docs/图纸自查接口示例/ 为准 ---------- */
/** unlimited：额度关闭（DRAWING_DAILY_LIMIT=0，V0.5.1 仅限开发），此时 daily_limit = 0、remaining 为占位大数 */
export interface DrawingQuota { daily_limit: number; used_today: number; pending: number; remaining: number; reset_at: string; unlimited?: boolean }

export type PremiseKey = 'stair_type' | 'project' | 'urban' | 'building_type'
export interface DrawingPremise { stair_type: string; project: string; urban: boolean; building_type: string; building_height_m?: number | null }

export interface DrawingRuleInfo { id: string; name: string; description: string }
export interface DrawingRules {
  rules: DrawingRuleInfo[]
  premise_options: { stair_type: string[]; project: string[]; urban: boolean[]; building_type: string[] }
  premise_defaults: DrawingPremise
  /** 待后端补充：各前提选项的说明文字（键为选项的字符串形式）；接口给出时才显示 */
  premise_help?: Partial<Record<PremiseKey, Record<string, string>>>
  /** 选填的前提（V0.3）：建筑高度；说明文字与范围来自接口 */
  premise_optional?: { building_height_m?: { label: string; min: number; max: number; placeholder: string; help: string } }
  scope: string
  max_mb: number
  retention_hours: number
  daily_limit: number
  /** V0.5.1：检查结果保留天数与自动删除开关（false = 开发期不删除） */
  result_retention_days?: number
  auto_delete?: { files: boolean; results: boolean }
  timeout_s: number
  recheck_limit: number
  privacy: string
  /** AI 辅助识别（V0.4）：available 为 false 时服务器关闭，上传页不显示开关 */
  plan_ai?: { available: boolean; default: boolean; label: string; help: string }
  quota: DrawingQuota | null
}

export type DrawingStatus = 'queued' | 'running' | 'done' | 'failed' | 'timeout' | 'expired'
/** 档位 / 检查项状态：问题 | 建议 | 需核对 | 未发现问题 | 未纳入检查 | 不检查 | 不适用 */
export type Verdict = string

export interface DrawingSummary { 问题: number; 需核对: number; 建议: number; 未发现问题: number }

export interface DrawingClause { standard_code: string; clause_id: string; text: string; standard_name: string; standard_full_code?: string }
export interface DrawingLocation {
  text?: string; sheet?: string; sheet_no?: string; view?: string; floors?: number[]; rooms?: string; axis?: string; x?: number; y?: number
}
/** 定位图：局部图（detail）与全图缩略图（sheet），url 指向后端按需生成的 SVG（需登录，对象已在图上用红色标出） */
export interface DrawingFigure {
  figure_id: string
  kind: 'detail' | 'sheet' | 'table'
  /** 后端生成的 SVG 地址（需登录），检查项、问题清单与合并项成员里的定位图都带 */
  url: string
  title: string
  bbox: number[] | null
  sheet?: number | null
  marks?: unknown[]
}
/** 批注（V0.4）：编号、第一行（代码生成）、第二行（AI 说明或代码模板） */
export interface ItemAnno {
  brief?: string; notes?: string[]; code: string; group: string; line1: string; line2: string; line2_template: string; line2_source: '模板' | 'AI'; line2_reason?: string; line1_parts?: TextPart[] }
/** 前端打磨第三轮 Q5：文字分段，推测的类别（guess）单独成段，前端以浅色"推测"显示（接口给出，前端不解析"?"） */
export interface TextPart { text: string; guess?: boolean }
export interface DrawingItem {
  brief?: string; notes?: string[];
  item: string; status: Verdict; finding: string; clause: DrawingClause | null; location: DrawingLocation
  object_id: string; user_provided?: boolean; user_basis?: string; category?: string; anno?: ItemAnno
  check_rule_id?: string; check_rule_source?: string; check_rule_text?: string; check_rule_kind?: 'waive' | string
  door_id?: string; room_id?: string
  r10_waive?: { eligible: boolean; reason_type?: 'missing' | 'only_living' | string; missing?: string[]; unit_categories?: string[]; target_desc?: string; block_reason?: string }
  /** 问题 / 建议 / 需核对的项才有；没有可标对象或生成失败时 figures 为空并带 figure_error */
  figures?: DrawingFigure[]
  figure_error?: string
}
/** 合并项里的每一处 */
export interface IssueMember {
  brief?: string; notes?: string[]; object_id: string; item: string; item_parts?: TextPart[]; location: DrawingLocation; finding: string; figures?: DrawingFigure[]; figure_error?: string }
export interface DrawingIssue {
  brief?: string; notes?: string[];
  anno?: ItemAnno
  rule_id: string; rule_name: string; status: Verdict; item: string; item_parts?: TextPart[]; finding: string; object_id: string
  location: DrawingLocation; clause: DrawingClause | null; user_provided?: boolean
  /** 同一原因的检查项合并后：成员数与每一处（单独一项时 count = 1，members 只有自己） */
  count?: number
  members?: IssueMember[]
  figures?: DrawingFigure[]
  figure_error?: string
}
/** 按检查项计的问题数：问题 / 建议 / 需核对 */
export interface IssueCounts { 问题: number; 建议: number; 需核对: number }
export interface DrawingRule { id: string; name: string; status: Verdict; counts: Record<string, number>; notes: string[]; items: DrawingItem[] }

export interface WholeIssue { type: string; message: string; reasons: string[]; affected_rules?: string[] }
export interface DrawingWhole { status: string; issues: WholeIssue[] }

export interface BuildingInfo {
  storeys: number | null
  storeys_text: string[]
  building_height_m: number | null
  /** 建筑高度的来源，原样显示在数值旁；未识别时为空串 */
  building_height_source?: string
  storey_heights: { floor: number; height_m: number }[]
  floor_elevs: { floor: number; elev_m: number }[]
  top_entry_elev_m: number | null
  outdoor_elev_m: number | null
  user_fields: string[]
}

/** 可信度：高 = 图上文字或几何直接得出；中 = 推测；低 = 不确定 */
export type Confidence = '高' | '中' | '低'
export interface OverviewRoom { id: string; object_id: string; name: string; category: string | null; area_m2: number; confidence: Confidence }
export interface OverviewUnit { id: string; type: string; confidence: Confidence; basis: string; area_m2: number; table_area_m2?: number | null; rooms: OverviewRoom[] }
export interface OverviewView {
  title: string; floors: number[]; status: string; reason: string; view_confidence: Confidence
  units: OverviewUnit[]; unit_count: number; rooms: number; doors: number; windows: number; uncertain_rooms: number
  public_rooms: { id: string; name: string; area_m2: number; confidence: Confidence }[]
}
/** 图纸一致性（R12 面积对账、门窗表核对，10/30）：单列，不计入规范问题数；有出入的一律"需核对"，没有可对账内容时为"不适用" */
export interface DrawingConsistency { note: string; sections: DrawingRule[] }

/** 疏散概况（V0.3）：每张平面每个单元一行，不作判定 */
export interface EgressOverviewUnit {
  view: string; floors: number[]; ground: boolean; unit: string; households: number; stairs: number; forms: string[]; exits: number
  floor_area_m2: number | null; area_basis: string; farthest_m: number | null; must_two: '是' | '否' | '待定'; via_inferred: boolean
}
export interface EgressOverview {
  available: boolean; reason: string; not_applicable: boolean; note: string
  height: { value_m: number | null; source: string | null; basis: string }
  units: EgressOverviewUnit[]
}

export interface DrawingOverview {
  available: boolean
  /** 不可用时的原因（平面模型超时、出错、没有可处理的平面等），原样显示 */
  reason: string
  plan_status?: string
  views: OverviewView[]
  doors_total: number
  /** 门窗表是否识别到（10/30） */
  door_window_table?: { found: boolean; readable: boolean; codes: number; titles: string[] }
  /** 疏散概况（V0.3）；改版前的结果没有此字段 */
  egress?: EgressOverview
  note: string
}

export interface DrawingCorrection {
  section: string; field: string; label: string; object_id: string | null; object?: string; original: unknown; corrected: unknown
  /** 后端给的显示文字（与助手复述同一格式），前端直接显示，不自己拼 */
  text: string
}

export interface DrawingResult {
  disclaimer: string
  width_note: string
  whole: DrawingWhole
  supported: boolean
  message: string
  premise: DrawingPremise
  overall: Verdict
  summary: DrawingSummary
  /** 顶部问题计数：按检查项计（合并前）/ 合并后 */
  issue_counts?: IssueCounts
  issue_counts_merged?: IssueCounts
  /** 阶段 3：确认后的判定版本带与 version 0 的逐条对比 */
  deleted_rooms?: DeletedRoom[]
  confirm_diff?: ConfirmDiff
  issues: DrawingIssue[]
  rules: DrawingRule[]
  building_info: BuildingInfo
  /** 图纸概况（V0.2，10/29）：平面模型的识别汇总，不作判定；改版前的结果没有此字段 */
  overview?: DrawingOverview
  consistency?: DrawingConsistency | null
  version: number
  version_kind: string
  corrections: DrawingCorrection[]
  /** 通俗说明（V0.4.1）：生成中 = 先显示代码模板，后台生成完成后替换第二行 */
  explain?: ExplainInfo
  /** 改后复查（V0.5）：本版图纸与上一版逐条对比；第 1 版没有此字段 */
  recheck?: DrawingRecheck
  /** 标题行右侧的建筑信息小表（前端打磨第二轮 P4，接口按行给出，原样显示） */
  header_info?: { rows: HeaderInfoRow[] }
  /** 阶段 4：核对口径套用情况（只在有口径生效或有排除 / 冲突时出现；没有口径时没有此字段） */
  check_rules?: ResultCheckRules
  /** 阶段 7：我的规则判定结果（没有生效规则时不出现） */
  my_rules?: ResultMyRules
  /** 阶段 7：可选的后端变化提示（无此字段时前端自行比对当前生效规则） */
  my_rules_changed?: { changed: boolean; reason?: string }
}
export interface HeaderInfoRow { key: string; label: string; value: string; source: string; basis?: string; user?: boolean }

/* ---------- 改后复查（V0.5）：字段说明见 docs/图纸自查接口说明.md ---------- */
/** V0.5.1 取消"需确认"（对象类别变化按新类别判断，note 注明"对象类别已变化：A → B，按新类别判断"） */
export type RecheckVerdict = '已解决' | '仍存在' | '档位变化' | '无法对应' | '本次新增'
export interface RecheckItem {
  prev_key: string | null; rule_id: string; prev_object_id: string; item: string; prev_status: string; prev_location: string
  new_key: string | null; new_object_id: string | null; new_item: string | null; new_status: string | null
  how: string; why: string; verdict: RecheckVerdict; note: string; values: string
  /** V0.5.1：图纸一致性（DW / R12）的出入项在新版不再出现、前提满足而记已解决（"该项本次核对一致"） */
  gone?: boolean
  /** V0.5.1：对应上的对象类别变了（按新类别判断） */
  category_changed?: boolean
  /** V0.5.1：上一版该项是图纸一致性的出入项 */
  discrepancy?: boolean
}
export interface RecheckNewItem { key: string | null; rule_id: string; object_id: string; item: string; status: string; location: string; why: string }
export type RecheckSummary = Record<RecheckVerdict, number> & { prev_problems: number; prev_unknown: number; unknown_settled: number
  consistency_prev?: number; consistency_resolved?: number; category_changed?: number }
export interface DrawingRecheck {
  available: boolean
  /** 不能逐条对比的原因，或差异过大转为新检查的说明 */
  message?: string
  converted?: boolean
  prev?: { task_id: string; revision: number | null; file_name: string; version?: number }
  summary?: RecheckSummary
  summary_text?: string
  items?: RecheckItem[]
  new_items?: RecheckNewItem[]
  /** 新版检查项的复查标签：键为 "规则编号|object_id" */
  labels?: Record<string, RecheckVerdict>
  offset?: { dx_mm: number; dy_mm: number; support: number; doors: number; message: string } | null
  match?: { matchable: number; unmatched: number; ratio: number | null; threshold: number; too_different: boolean }
}
export interface DrawingRevisionInfo {
  task_id: string; revision: number; status: DrawingStatus; created_at: number; overall: Verdict | null; summary: DrawingSummary
  recheck: { available: boolean; summary?: RecheckSummary; summary_text: string; converted: boolean; offset: boolean } | null
}

export interface ExplainInfo { status: '生成中' | '已完成' | '已退回模板' | '关闭' | string; detail?: string; pending?: number; ai?: number; template?: number }

/* 审图批注与修订清单（V0.4） */
export type FeedbackValue = 'resolved' | 'unresolved' | 'disagree' | 'noted'
export interface ItemFeedback {
  value: FeedbackValue
  note: string
  at: number
  /** V0.5：manual 设计师手动 / recheck 复查确认 */
  source?: 'manual' | 'recheck'
  /** V0.10：备注里模型整理出的口径建议 */
  proposal?: RuleProposal | null
  proposal_status?: 'understood' | 'none'
  proposal_message?: string
}
export interface AnnotationEntity { d: string; scheme: number; text?: string; x?: number; y?: number }
export interface AnnotationMark {
  brief?: string; notes?: string[];
  code: string; status: string; rule_id: string; d: string; x: number; y: number; cx: number; cy: number; line1: string; line2: string; entities: AnnotationEntity[]
  line1_parts?: TextPart[]
  /** 前端打磨第三轮 Q4：图上标签文字（合成的批注为"R1-01 共 29 处"）；合成的批注带 count 与每一处 members */
  label?: string; count?: number; members?: AnnotationMember[]
}
/** 合成批注中的每一处（页面坐标） */
export interface AnnotationMember {
  brief?: string; notes?: string[]; code: string; line1: string; line1_parts?: TextPart[]; d: string; x: number; y: number; cx: number; cy: number }
export interface AnnotationPage {
  page_id: string; title: string; floors: number[]; width: number; height: number; base_url: string; marks: AnnotationMark[]
  /** 阶段 3 任务 ③：该页的世界坐标 [x0, y0, x1, y1]（与 /layout 同一坐标系）与世界 mm → 页面像素的比例；旧后端没有 */
  box?: Box4; scale?: number
}
export interface RevisionRow {
  brief?: string; notes?: string[];
  /** 仅供结果页关联原始检查项展示，不写回接口。 */
  finding?: string
  key: string; code: string; group: string; rule_id: string; rule_name: string; object_id: string; nth: number; status: string; view: string; floors: number[]; location: string; object: string
  line1: string; line2: string; line2_source?: string; basis: string; clause_text: string; suggestion: string; has_suggestion: boolean; page_id: string | null; feedback?: ItemFeedback | null
  /** 前端打磨第二轮：检查对象（条目首行）与精简位置（第二行小字；房间推测 guess 用浅色加"推测"显示） */
  item?: string
  place?: RowPlace
  /** 前端打磨第三轮 Q5：检查对象与第一行的分段（推测的类别单独成段） */
  item_parts?: TextPart[]
  line1_parts?: TextPart[]
}
export interface RowPlace { view: string; sheet: string; floors: string; rooms: ({ text: string; guess: boolean } | { sep: string })[]; axis: string }
/** 平面功能格局图（前端打磨第二轮 P5）：每张平面一项；url 为空表示没有建出平面模型（显示 reason）；图幅与同名批注页（page_id）一致 */
export interface PlanView {
  plan_id: string; title: string; title_known: boolean; floors: number[]; status: string; reason: string; page_id: string | null
  width: number | null; height: number | null; url: string | null; legend: { color: string; text: string }[]
  /** 前端打磨第三轮 Q3：房间名与面积（页面坐标），前端按屏幕字号叠加 */
  labels?: PlanLabel[]
}
export interface PlanLabel { x: number; y: number; name: string; tag: string; area: string; color: string }
export interface DrawingAnnotations {
  task_id: string; version: number; disclaimer: string; pages: AnnotationPage[]; rows: RevisionRow[]; unplaced: number
  plan_ai?: { used?: boolean; note?: string; status?: string }; downloads: Record<string, string>; feedback_counts: Record<FeedbackValue, number>
  explain?: ExplainInfo | null
  plan_views?: PlanView[]
}

export interface DrawingVersion { version: number; kind: string; created_at: number; overall: Verdict; summary: DrawingSummary; corrections: number }

export interface DrawingTask {
  task_id: string
  status: DrawingStatus
  stage: string
  file_name: string
  created_at: number
  finished_at: number | null
  seconds: number | null
  counted?: boolean
  premise: DrawingPremise
  recheck_count: number
  recheck_limit: number
  expires_at: number | null
  error?: string
  detail?: string
  versions?: DrawingVersion[]
  version?: number
  latest_version?: number
  result?: DrawingResult
  quota?: DrawingQuota
  /** V0.5：检查结果到期时刻（expires_at 为图纸文件到期时刻）；图纸文件已删除时定位图、批注与重新检查不可用 */
  results_expire_at?: number | null
  files_expired?: boolean
  /** V0.5 图纸版本（第 N 版 = 第 N 次上传的图纸；与重新检查的 version 不同） */
  revision?: number
  series_id?: string
  parent_task_id?: string | null
  revision_limit?: number
  revisions?: DrawingRevisionInfo[]
  latest_revision_task_id?: string
  can_revise?: boolean
  converted_from?: string | null
  revise_note?: string
  /** V0.5.1：自动删除开关（false = 开发期不删除，此时 expires_at / results_expire_at 为 null） */
  auto_delete?: { files: boolean; results: boolean }
  /** V0.5.1：复查差异过大时是否按新上传计额度（false = 开发期关闭） */
  revise_quota?: boolean
  /** 前端打磨 11/08：排队中、处理中的分步进度（读图 → 识别房间与疏散 → 规则判定 → 生成批注）；完成后没有此字段 */
  progress?: DrawingProgress
  /** 阶段 3：确认状态（pending / confirmed / skipped；旧任务视为 skipped）与完成后的五步；info_used 为当前判定版本实际使用的建筑条件 */
  confirm?: DrawingConfirm
  stage3_steps?: DrawingProgressStep[]
  info_used?: DrawingInfoUsed
  info_changed?: InfoChange[]
  /** 上传时是否开启 AI 辅助识别 */
  plan_ai?: boolean
  /** 阶段 4 任务 ③：这份图纸是否在项目里（项目或图纸存在口径时返回，供 Ⓔ 决定范围选项） */
  in_project?: boolean
}

export interface DrawingProgressStep { key: string; label: string; status: 'todo' | 'now' | 'done' }
export interface DrawingProgress {
  steps: DrawingProgressStep[]; current: string | null; typical_seconds: number
  /** 阶段 3 任务 ②：等待页五步（读图 → 识别功能格局 → 等你确认 → 规则判定 → 生成说明）；旧后端没有时退回 steps */
  stage3_steps?: DrawingProgressStep[]
}

/* ---------- 阶段 3：确认功能格局（接口：docs/图纸自查接口说明.md 第 12 节） ---------- */
export interface DrawingConfirmCounts { rooms_total: number; rooms_guess: number; rooms_ai: number; rooms_unknown: number; doors_uncertain: number }
export interface DrawingConfirmView extends DrawingConfirmCounts { view_id: string; title: string }
export interface DrawingConfirm {
  status: 'pending' | 'confirmed' | 'skipped'
  reason?: string
  confirmed_version?: number
  counts: DrawingConfirmCounts
  by_view: DrawingConfirmView[]
  /** 沿用第 N−1 版：房间 / 门的确认数，边界修改（polygons）沿用数与对不上而没有沿用的数（polygons_dropped），没有时不出现 */
  carried?: { from_revision: number; rooms: number; doors: number; polygons?: number; polygons_dropped?: number }
}
export interface DrawingInfoUsed {
  building_height_m?: number | null; building_height_source?: string
  storeys?: number | null; storeys_source?: string
  building_type?: string; building_type_source?: string
}

export type Box4 = [number, number, number, number]
export interface CanvasView { view_id: string; title: string; box: Box4 }
/** GET .../canvas：整套图画布范围（世界坐标 mm，Y 向上）、分块参数与可跳转的视图 */
export interface CanvasInfo { task_id: string; canvas_box: Box4; tile_px: number; max_zoom: number; views: CanvasView[] }

export type RoomState = '确定' | '推测' | 'AI 推测' | '未识别' | '你已确认'
export interface LayoutView { view_id: string; title: string; floors: number[]; box: Box4 | null; sheet: string; plan_status: string; plan_reason: string }
export interface LayoutRoom {
  object_id: string; view_id: string; outline: [number, number][]; area_m2: number | null; name: string | null; category: string | null
  state: RoomState | string; why: string; editable: boolean; not_editable_reason?: string; unit?: string | null; evacuation?: boolean
  carried?: boolean; carried_from?: number
  /** 阶段 5：共享项目里确认人的用户名（多人用"、"连接；未知写"项目成员"）；单成员项目没有 */
  confirmed_by?: string
  recognized_state?: string; recognized_why?: string; recognized_category?: string | null; recognized_name?: string | null
  /** 任务 ⑤b：跨墙合并的房间有两块轮廓（outline 是较大的一块）；改过边界的房间带 boundary_edit */
  outlines?: [number, number][][]
  boundary_edit?: BoundaryEditInfo
  /** 调整过边界的房间：原识别的边界（"还原边界"用） */
  recognized_outline?: [number, number][]
  /** 阶段 4：命中生效核对口径、且未由用户逐个确认的房间（state 为"你已确认"、category 为口径类别、why 写"按你在「…」的核对口径"，recognized_* 是原识别） */
  check_rule?: LayoutCheckRule
}
export interface LayoutCheckRule { name?: string; rule_id: string; category: string; text: string; source_loc: string; source_file: string; source_revision: number; source_date: string }
/** 房间的边界修改信息（后端算出：面积、是否有墙线可贴、是否隔墙合并） */
export interface BoundaryEditInfo {
  kind: 'adjust' | 'split' | 'merge' | 'add' | 'clipped'; orig_area_m2: number; area_m2: number; by?: string[]
  no_wall?: boolean; across_wall?: boolean; from?: string | string[]; part?: number
  /** 沿用第 N 版你的修改（待确认页预填的边界修改带；用户改过或取消沿用后没有） */
  carried_from?: number
}
/** 边界修改（提交体 polygons 与 /layout.boundary_edits 同结构）：调整 / 切分 / 合并 */
export type Ring = [number, number][]
export interface DeletedRoom {
  object_id: string; view_id: string; label: string; category: string | null; area_m2: number | null
  reason: 'deleted' | 'covered'; by?: string[]
}
interface CarriedPolygon { carried?: boolean; carried_from?: number }
export interface PolygonAdd extends CarriedPolygon { view_id: string; outline: Ring; category: string; name?: string }
export interface PolygonOps {
  add?: PolygonAdd[]
  delete?: (CarriedPolygon & { object_id: string })[]
  adjust?: { object_id: string; outline: Ring }[]
  split?: { object_id: string; split: Ring[]; categories: string[] }[]
  merge?: { object_ids: string[]; category: string; outlines?: Ring[] }[]
}
/** 422 invalid_boundary 的 errors[]：对象、原因与位置（前端据此高亮） */
export interface BoundaryError { object_id: string | null; code: string; message: string; other?: string; door?: string; point?: [number, number]; view?: number }
/** GET .../walls：这张平面的墙线与门位置（前端画边界时实时吸附） */
export interface WallsInfo { task_id: string; view_id: string; snap_mm: number; walls: [number, number, number, number][]; doors: [number, number][] }
export interface LayoutDoorSide { room: string | null; category: string | null }
export interface LayoutDoorCheckRule {
  rule_id: string; target?: string; category: string; text: string; source_loc: string; source_file: string; source_revision: number; source_date: string; why?: string
}
export interface LayoutDoor {
  check_rule_eligible?: boolean
  side_pts?: [number, number][]
  object_id: string; view_id: string; x: number; y: number; width_mm: number | null
  sides: LayoutDoorSide[]; opens_to?: string; uncertain: boolean; depends_rules: string[]
  editable: boolean; not_editable_reason?: string; side_candidates?: string[]
  carried?: boolean; carried_from?: number; confirmed?: boolean
  confirmed_by?: string
  recognized_sides?: (string | null)[]; recognized_uncertain?: boolean; recognized_opens_to?: string
  /** V0.9：命中生效门口径、且未由用户逐个确认的门 */
  check_rule?: LayoutDoorCheckRule
}
/** GET .../layout：整套图的视图布局、房间多边形与门（世界坐标 mm，Y 向上） */
export interface DrawingLayout {
  task_id: string; confirm_status: string; extent: Box4 | null
  views: LayoutView[]; rooms: LayoutRoom[]; doors: LayoutDoor[]; categories: string[]
  /** 任务 ③：功能分区汇总（按视图；数量与面积由后端算） */
  zones?: LayoutZone[]
  /** 任务 ⑤b：已提交的边界修改（相对原识别）与被切分 / 合并掉的原房间 */
  boundary_edits?: PolygonOps
  origin_rooms?: LayoutRoom[]
  deleted_rooms?: DeletedRoom[]
  /** 第 N−1 版有几处边界修改在这一版对不上、没有沿用（只在待确认页出现） */
  polygons_dropped?: DroppedEdit[]
}
/** 没有沿用的边界修改：种类、原房间编号与名称、原因 */
export interface DroppedEdit { kind: 'adjust' | 'split' | 'merge' | 'add' | 'delete'; object_ids: string[]; label: string; reason: string }
export type ZoneSourceKey = '识别' | '你确认' | '推测' | 'AI推测' | '未识别'
export interface LayoutZoneRow { category: string; count: number; area_m2: number; source: Record<ZoneSourceKey, number> }
export interface LayoutZone { view_id: string; title: string; units: number; rooms: number; rows: LayoutZoneRow[] }
/** 因你的确认而变化（result.confirm_diff）：与 version 0 逐条对比；before / after 为档位（null = 那一版没有这一项） */
export interface ConfirmDiffItem { key: string; rule: string; object: string; before: string | null; after: string | null; basis: string }
export interface ConfirmDiff { items: ConfirmDiffItem[]; summary: Record<string, [number, number]> }
/** 项目信息与本次检查所用的值不同的字段（task.info_changed） */
export interface InfoChange { field: string; label: string; used: number | string | null; now: number | string | null }
export interface ConfirmRoomBody { object_id: string; confirm?: boolean; category?: string; name?: string }
export interface ConfirmDoorBody { object_id: string; sides: string[]; opens_to?: string }
export interface ConfirmBody { rooms: ConfirmRoomBody[]; doors: ConfirmDoorBody[]; polygons?: PolygonOps
  /** 阶段 5：页面上这份图纸的 latest_version（冲突检查；没有时省略，请求与原来逐字节相同） */
  base_version?: number
  /** 阶段 4（第 48 条 B）：随确认一起保存的核对口径与确认页上取消的预填（省略时请求与原来逐字节相同） */
  rules?: { kind?: 'room' | 'door'; object_id: string; category?: string; scope?: RuleScope; text?: string; name?: string }[]
  exclude_rules?: { rule_id?: string; object_id: string }[] }

/** 待后端补充的 GET /api/drawing/tasks 返回的一项（约定见 docs/图纸自查_前端待后端补充.md） */
export interface DrawingTaskItem {
  task_id: string; filename: string; status: DrawingStatus; created_at: number; expires_at: number | null
  overall?: Verdict | null; summary?: DrawingSummary | null
  files_expire_at?: number | null; revision?: number; series_id?: string
}

/** 关联图纸的对话回答里的 drawing 字段 */
export interface DrawingRef {
  task_id: string; tool: 'drawing_result' | 'drawing_recheck' | string; status: string; version: number; awaiting_confirmation: boolean
  /** POST /api/drawing/open 的开场回答：不是用户提问，恢复历史时不显示用户气泡 */
  opening?: boolean
  /** V0.5：用户确认改后复查后的上传入口（上传走 POST /api/drawing/check/{task_id}/revise） */
  upload?: { task_id: string; revision: number } | null
}

/* ---------- 个人规范库：字段以 docs/个人规范库接口说明.md 与 docs/个人规范库接口示例/ 为准 ---------- */
export type LibStatus = 'queued' | 'processing' | 'pending_confirm' | 'ready' | 'failed' | 'in_official'

/** GET /api/library/info 的 texts：界面上的说明、提示与标签文字都取自这里，前端不自己拼写 */
export interface LibTexts {
  agreement: string
  status_labels: Record<LibStatus, string>
  scope_labels: Record<Scope, string>
  tier_labels: Record<Tier, string>
  citation_label: string
  other_edition_label: string
  abolished_label: string
  personal_note: string
  source_deleted: string
  notice_duplicate: string
  notice_other_edition: string
  notice_abolished: string
  confirm_hint: string
  code_required: string
  /** 11/06：识别不完整提示的标题、确认按钮旁的说明、单页重新识别的按钮文字与说明（旧后端可能没有） */
  incomplete_title?: string
  incomplete_confirm_hint?: string
  reocr_button?: string
  reocr_hint?: string
  delete_confirm: string
}

export interface LibInfo {
  agreement: string
  max_docs: number
  max_mb: number
  max_pages: number
  accept: string[]
  used: number
  status_labels: Record<LibStatus, string>
  citation_label: string
  poll_interval_s: number
  has_ready_docs: boolean
  texts: LibTexts
}

export interface LibSpecInfo { name: string; code: string; implement_date: string }

export interface LibRelation {
  kind: 'none' | 'duplicate' | 'other_edition'
  abolished: boolean
  official: { code: string; name: string; year: string; status: string; searchable: boolean } | null
  status_text: string
  messages: string[]
  citation_tags: string[]
  code_recognized: boolean
}

export interface LibClause {
  record_id: string
  /** 规范条文 | 章节标题 | 附录条文 | 附录或文后资料 | 其他正文 */
  type: string
  clause_id: string | null
  pages: string
  text: string
  /** 普通文字 | 需结合原页 */
  layout: string
  /** 完整地址（/api/library/docs/…），直接使用，不加 /figures/ 前缀 */
  figures: string[]
}

export interface LibTocSection { 编号: string; 标题: string }
export interface LibTocChapter { 编号: string; 标题: string; 节: LibTocSection[] }

export interface LibReview {
  toc: LibTocChapter[]
  clause_count: number
  counts: {
    clauses: number; records: number; with_figures: number; pages_text: number; pages_ocr: number; pages_blank: number
    excluded_pages: number[]; figure_shots: number; figure_full_pages: number; fallback_start: boolean
  }
  /** kinds：ocr_failed / few / garbled（页面问题）与 gap / dup（条文号问题）（11/06，旧数据可能没有） */
  suspect_pages: { page: number; reasons: string[]; kinds?: string[] }[]
  /** 11/06：目次核对（没有目次页时 has_toc = false） */
  toc_check?: LibTocCheck
  /** 目次中有、正文未识别的章与附录（如"第 3 章""附录 B"）；非空时顶部提示，仍可确认 */
  incomplete?: string[]
  incomplete_text?: string
  reocr?: { used: number; limit: number; remaining: number; history: LibReocrRecord[] }
  preview: LibClause[]
}

export interface LibTocMissing { kind: string; id: string; title: string; toc_page: number; page_est: number | null; text: string }
export interface LibTocCheck {
  has_toc: boolean
  toc_pages: number[]
  missing: LibTocMissing[]
  title_mismatch: { kind: string; id: string; title: string; body_title: string; text: string }[]
  per_chapter: { id: string; kind: string; title: string; clauses: number; in_body: boolean }[]
}
export interface LibReocrRecord { page: number; before: number; after: number; adopted: boolean; verdict: string; reasons: string[]; time: string }

export interface LibSharedProjectRef { project_id: string; name: string }
export interface LibShareCandidate { project_id: string; name: string; role: 'owner' | 'member' }
export interface LibSharesResp { shares: LibSharedProjectRef[]; candidates: LibShareCandidate[] }
export interface LibSharedDocItem { doc_id: string; title: string; code: string; uploader: Author; shared_at: number }
export interface LibSharedProjectGroup { project_id: string; name: string; docs: LibSharedDocItem[] }
export interface LibSharedResp { projects: LibSharedProjectGroup[] }

export interface LibDoc {
  doc_id: string
  file_name?: string
  size?: number
  pages?: number
  status: LibStatus
  status_label: string
  stage?: string
  progress?: { done: number; total: number; percent: number }
  created_at?: number
  finished_at?: number | null
  confirmed_at?: number | null
  error?: string | null
  info: LibSpecInfo
  info_guess?: LibSpecInfo | null
  relation?: LibRelation | null
  notices?: string[]
  clause_count: number
  suspect_count?: number
  needs_code?: boolean
  actions?: { confirm: boolean; edit: boolean; retry: boolean; view: boolean; reocr?: boolean }
  usage?: Record<string, unknown>
  review?: LibReview | null
  /** 本人文件已共享到的项目列表（无共享时不返回） */
  shared_projects?: LibSharedProjectRef[]
  /** 他人共享给我的只读详情 */
  readonly?: boolean
  uploader?: Author
}

/* ---------- 阶段 2：左栏、项目与窗口（接口：docs/检索模块设计.md 第 7.9 节） ---------- */
export interface SidebarWindow { id: string; kind: 'qa' | 'drawing'; title: string; custom?: boolean; updated_at: number; info_mismatch: boolean; pending_confirm?: boolean
  /** 阶段 5：共享项目里图纸窗口第 1 版的上传人（接口只在项目有其他成员时返回；username 为空串表示查不到，不显示"X 上传"） */
  uploader?: Author }
/** 阶段 5：只有项目有其他成员时才带 shared / role / member_count（单成员项目与阶段 5 之前逐字节相同） */
export interface SharedFields { shared?: boolean; role?: 'owner' | 'member'; member_count?: number }
export interface SidebarProject extends SharedFields { id: string; name: string; updated_at: number; windows: SidebarWindow[]; demo?: boolean }
export interface SidebarData { projects: SidebarProject[]; windows: SidebarWindow[] }

/** 项目信息 6 项（键与会话项目信息一致：PROJECT_FIELDS） */
export type ProjectInfoValues = Partial<Record<(typeof PROJECT_FIELDS)[number], string | number>>
export interface ProjectBody { name: string; description?: string; info?: ProjectInfoValues }
export interface ProjectDrawingInfo { series_id: string; title: string; revision: number; task_id: string; status: string; pending_confirm?: boolean }
export interface ProjectDetail extends SharedFields {
  id: string; name: string; description: string; info: ProjectInfoValues; created_at: number; updated_at: number
  windows: SidebarWindow[]; drawings: ProjectDrawingInfo[]
  demo?: boolean
  /** 任务 ③：前 5 条生效项目记忆与生效总数（按最近更新倒序） */
  memories?: MemoryItem[]
  memories_total?: number
}
export interface InfoDiff { field: string; window_value: string | number | null; project_value: string | number | null }

/* ---------- 阶段 2 任务 ③：记忆（接口：docs/检索模块设计.md 第 7.10 节） ---------- */
export const MEMORY_CATEGORIES = ['项目事实', '检查范围', '回答偏好'] as const
export type MemoryCategory = (typeof MEMORY_CATEGORIES)[number]
export interface MemoryItem {
  id: string; category: string; text: string; origin: 'auto' | 'manual' | 'import' | string
  source: { session_id?: string | null; window_title?: string | null; file_name?: string; exported_by?: string }
  uses: number; created_at: number; updated_at: number
}
export interface MemoryUpdate { id: string; category: string; text: string; replaced: string[] }
export interface ProjectConflict { field: string; project_value: string | number | null; turn_value: string | number | null }
export interface MemoryImportItem { idx: number; category: string; text: string; source: string }
export interface MemoryImportPreview { token: string; title: string; file_name: string; exported_by: string; exported_at: string; items: MemoryImportItem[] }
export interface MemoryImportResult { imported: number; skipped: { idx: number; reason: string }[] }
/** 记忆弹窗的范围：项目记忆（窗口在项目里）或本窗口记忆（不在项目里） */
export type MemoryScope = { kind: 'project'; id: string; name: string; windows?: { qa: number; drawing: number } } | { kind: 'window'; id: string; title: string }
/* ---------- 阶段 4：核对口径（docs/图纸自查接口说明.md 第 13 节） ---------- */
export type RuleScope = 'project' | 'series' | 'view'
export type RuleStatus = 'active' | 'paused'
export type RuleKind = 'room' | 'door' | 'waive'
export interface CheckRuleSource {
  series_id?: string; task_id?: string; revision?: number; version?: number; file_name?: string; view_id?: string; view_title?: string
  room_object_id?: string; door_object_id?: string; room_id?: string; item_object_id?: string; object_id?: string; rule_id?: string; target_desc?: string; location_text?: string; created_date?: string
}
/** 一处套用 / 不套用 / 排除的位置（预览、口径位置、结果摘要共用；不同接口带的字段略有差别，都按可选读取） */
export interface RulePlace {
  kind?: RuleKind; target_rule_id?: string; task_id?: string; series_id?: string; file_name?: string; revision?: number; view_id?: string; view_title?: string
  object_id?: string; door_object_id?: string; room_object_id: string; target_room_object_id?: string; room_id?: string; area_m2?: number | null; place?: string; label?: string; is_source?: boolean; reason?: string; rule_id?: string; before_status?: string; after_status?: string
}
export interface RuleConflict { kind?: RuleKind; task_id?: string; series_id?: string; object_id?: string; door_object_id?: string; room_object_id?: string; place?: string; reason?: string; rules?: { rule_id: string; category: string; text: string }[] }
export interface CheckRuleStats {
  applied_count: number; not_applied_count: number; excluded_count: number; conflict_count: number
  by_view: { view_title: string; count: number }[]; usage_text: string; undo_text: string
}
export interface CheckRule {
  rule_id: string; project_id?: string | null; source_series_id?: string; kind?: RuleKind; category: string; text: string
  conditions?: Record<string, unknown>; condition_texts: string[]; scope: RuleScope; scope_label: string
  source: CheckRuleSource; status: RuleStatus; created_at?: number; updated_at?: number; stats?: CheckRuleStats
  /** 阶段 5：共享项目里口径的给出人；单成员项目没有 */
  given_by?: Author
}
export interface RulePreview {
  kind?: RuleKind; target?: string; rule_id?: string; target_desc?: string; original_status?: string; fail_count?: number; fail_warning?: string
  category: string; scope: RuleScope; scope_label: string; text: string; condition_texts: string[]; conditions?: Record<string, unknown>; source?: CheckRuleSource
  /** 这份图纸的窗口在不在项目里（预览一定返回；第一条口径时任务详情还没有 in_project，范围选项靠它） */
  in_project?: boolean
  applied: RulePlace[]; not_applied: RulePlace[]; conflicts: RuleConflict[]
  counts: { total: number; other: number; in_drawing: number; not_applied: number; conflict: number; fail?: number }
  by_view: { view_title: string; count: number }[]
}
export interface RuleBody { object_id: string; rule_id?: string; category?: string; kind?: RuleKind; sides?: [string, string]; rooms?: { object_id: string; category: string }[]; scope?: RuleScope; version?: number; text?: string; confirm_fail?: boolean
  /** 阶段 5：页面上这份图纸的 latest_version，冲突检查用（409 stale_version） */
  base_version?: number }
/** result.check_rules.applied_items 的一项（顶部提示条与问题清单"按你的核对口径"一组） */
export interface AppliedRuleItem extends RulePlace {
  rule_text: string; category: string; source_loc: string; source_file: string; source_revision: number; source_date: string
  note: string; before_status: string; after_status: string; before_summary: string
  /** 阶段 5：共享项目里口径的给出人（接口只在项目有其他成员时返回） */
  given_by?: Author
}
export interface ResultRuleMeta {
  rule_id: string; kind?: RuleKind; category: string; text: string; scope: RuleScope; source_loc: string; source_file: string; source_revision: number; source_date: string
  applied_count: number; not_applied_count: number; excluded_count: number
  /** 阶段 4 任务 ③：撤销确认文案（与 stats.undo_text 同口径） */
  undo_text?: string
  /** 阶段 5：共享项目里口径的给出人（接口只在项目有其他成员时返回） */
  given_by?: Author
}
export interface ResultCheckRules {
  applied_count: number; not_applied_count: number; excluded_count: number; conflict_count: number
  rules: ResultRuleMeta[]; applied_items: AppliedRuleItem[]; not_applied_items: RulePlace[]; excluded_items?: RulePlace[]; conflicts: RuleConflict[]
}
export interface RuleAffected { task_id?: string; file_name?: string; reason?: string }

export interface PendingProposal {
  id: string
  source_type?: 'comment' | 'feedback'
  source_label?: string
  feedback_id?: number
  turn_id: number
  turn_index: number
  thread_id: number
  comment_no: number
  author: { uid: string; username: string }
  summary: string
  understood_text?: string
  created_at: number
  task_id: string
  object_id: string
  category: string
  kind?: RuleKind
  rule_id?: string
  door_target?: string
  target_desc?: string
  text?: string
  original_status?: string
  fail_count?: number
  fail_warning?: string
  label: string
  target_place: string
  can_apply: boolean
  reason: string
}
export interface PendingProposalsResp { task_id: string; proposals: PendingProposal[]; total: number }
export interface ApplyProposalsResp extends DrawingTask {
  applied_proposals: { id: string; rule_id: string; object_id: string; category: string }[]
  skipped_proposals: { id: string; object_id?: string; category?: string; reason: string }[]
  rules: CheckRule[]
  affected_tasks: RuleAffected[]
  skipped_tasks: RuleAffected[]
}

/* ---------- 阶段 5：项目成员与操作记录（docs/检索模块设计.md 第 7.14、7.15 节） ---------- */
export interface Member { uid: string; username: string; role: 'owner' | 'member'; added_by: string | null; created_at: number }
export interface MembersData { members: Member[]; limit: number }
export interface ProjectEvent {
  id: number; created_at: number; uid: string; username: string; kind: string; summary: string
  target: { series_id?: string | null; task_id?: string | null; session_id?: string | null; file_name?: string; revision?: number; rule_id?: string; room_object_id?: string; memory_id?: string } & Record<string, unknown>
}
export interface EventsData { events: ProjectEvent[]; next_before: number | null }

/* ---------- 阶段 7：我的规则（docs/图纸自查接口说明.md 第 19 节） ---------- */
export type MyRuleObject = 'room' | 'door' | 'unit' | 'floor' | 'stair'
export type MyRuleStatus = '待验收' | '已验收' | '已暂停'
export type MyRuleOp = '≥' | '≤' | '>' | '<' | '含' | '不含'

export interface MyRuleSourceClause {
  type: '条文'
  standard_code: string
  clause_id: string
  tier?: 'official' | 'personal'
  doc_id?: string
  text?: string
  snapshot?: string
}

export interface MyRuleSourceCustom {
  type: '自定义要求'
  text: string
  series_id?: string
  thread_id?: string | number
}

export type MyRuleSource = MyRuleSourceClause | MyRuleSourceCustom

export interface MyRuleFilter {
  categories?: string[]
  sides?: [string, string]
  from?: number
  to?: number
}

export interface MyRuleWhen {
  building_type?: string
  urban?: boolean
  project?: '新建' | '改造'
  stair_type?: '公共' | '套内'
  building_height_m?: { min?: number; max?: number }
  storeys?: { min?: number; max?: number }
}

export interface MyRuleDraft {
  name: string
  object: MyRuleObject
  filter: MyRuleFilter
  metric: string
  op: MyRuleOp
  value: number | string
  unit: string
  when?: MyRuleWhen
  uncovered?: string[]
  level?: '问题' | '建议'
  source: MyRuleSource
}

export interface MyRule extends MyRuleDraft {
  warnings?: string[]
  rule_id: string
  when: MyRuleWhen
  uncovered: string[]
  level: '问题' | '建议'
  status: MyRuleStatus
  global: boolean
  pause_reason?: string
  resume_status?: MyRuleStatus
}

export interface MyRuleCatalog {
  objects: Record<string, Record<string, [string, string]>>
  categories: string[]
}

export interface MyRuleValidateResult {
  ok: boolean
  errors: string[]
  reasons: string[]
  warnings: string[]
  rule: MyRuleDraft & { level?: '问题' | '建议'; status?: MyRuleStatus; global?: boolean; uncovered?: string[]; when?: MyRuleWhen }
}

export interface MyRuleSaveResult extends MyRuleValidateResult {
  rule: MyRule
}

export interface MyRuleItem {
  code?: string
  item: string
  status: Verdict
  finding: string
  measured_value: number | boolean | null
  brief?: string
  notes?: string[]
  object_id: string
  location: DrawingLocation
  figures?: DrawingFigure[]
  figure_error?: string
  my_rule_id: string
  my_rule_status: MyRuleStatus
  source_label: string
  clause: DrawingClause | null
  anno?: ItemAnno
}

export interface MyRuleEvalResult {
  rule_id: string
  name: string
  status: MyRuleStatus
  source_label: string
  items: MyRuleItem[]
  counts: DrawingSummary
}

export interface ResultMyRules {
  rules: MyRuleEvalResult[]
  counts: DrawingSummary
}

export interface ProjectMyRulesResp {
  rule_ids: string[]
  rules: MyRule[]
}

export interface CommentMyRule {
  scope_warnings?: string[]
  result: 'saved' | 'unsupported' | 'invalid'
  rule_id?: string
  name?: string
  status?: string
  source_label?: string
  summary?: string
  trial?: {
    counts: {
      满足?: number
      需核对?: number
      读不出?: number
      问题?: number
      建议?: number
      未发现问题?: number
    }
  }
  message?: string
}

export interface DrawingFocusTarget {
  taskId: string
  objectId?: string
  x?: number
  y?: number
  view?: string
  ts: number
}
