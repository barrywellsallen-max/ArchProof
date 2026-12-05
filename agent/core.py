# -*- coding: utf-8 -*-
"""Agent 调度层：GLM（glm-5.3-flash）选择工具、改写问题；工具结果由代码渲染为回答。

每轮流程：
1. 读会话（摘要、最近 8 轮、项目信息、待衔接状态：上一轮的追问 CLARIFY / 目录 OUTLINE）；
2. 并行：① 从本轮消息提取项目信息（有迹象时才调用模型）；② GLM 带工具调用，选择工具并给出改写后的独立问题；
3. 执行工具（单轮最多 5 次；参数校验失败把错误回传模型重试 1 次）。工具结果可直接作答时不再调用模型，
   否则把简短结果回传模型，由它换工具、追问或说明；
4. 代码渲染回答（render.py），加项目信息变更提示与引导语，过 audit_citations；
5. 写问答日志（store.turns），更新会话状态；超过 8 轮时把较早的轮次压缩为摘要。
闲聊或与规范无关的问题，模型不调用工具，直接简短说明本产品的用途（answer_mode = CHAT）。
验收整改（10/20）：整轮 60 秒预算；调度模型单次 20 秒、重试 1 次；项目信息提取 15 秒；
会话首轮且没有待衔接状态时，用用户原话预执行 regulation_qa（与调度并行），模型选 regulation_qa 时直接使用（prefetch=hit）。
回归评测修复（10/20）：
- regulation_qa 的时间上限 = 整轮剩余时间 − FALLBACK_RESERVE_S（默认 10 秒），给降级留时间；
  regulation_qa 超时出错时，由代码直接用同一问题调用 search_clauses（不再经过调度模型），回答顶部加"未作结论"提示；
  search_clauses 也失败或时间不够时，返回"这一轮没有得到结果"的兜底文案；
- 调度模型带截止时间调用（不足一次完整超时就不重试、不退避），剩余时间少于 MIN_DISPATCH_S（8 秒）时不再调用调度模型；
  预执行等待超时后标记为已用，不重复等待；压缩摘要也受整轮预算约束。整轮耗时不超过 TURN_BUDGET_S + 2 秒；
- 项目信息提取遇到 429 时在剩余时间内退避重试 1 次，仍失败且消息有项目信息迹象时，回答中提示"项目信息暂未记录成功，请再说一次"。
"""
import json
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from contextlib import ExitStack

from retrieval import library
from retrieval.personal import search as psearch
from retrieval.qa.project_context import clean as clean_project, describe as describe_project

from . import apply_change, auth, cancel, drawing_tools, glm, members, memory, personal_api, project, projects, reg_watch, render, store, structured, tools
from . import my_rule_comments

MAX_CALLS = 5
KEEP_TURNS = 8
DRAWING_PENDING = {"DRAWING_CONFIRM": "drawing_recheck", "DRAWING_REVISE": "drawing_revise"}   # 由代码强制确认的图纸操作 → 确认后执行的工具
# 时间控制：都可以在 .env 中配置（见 .env.example），读不到时用默认值。国内服务器复测后按实际耗时调整，说明见 docs/部署说明.md
TURN_BUDGET_S = auth.env_int("TURN_BUDGET_S", 60)               # 整轮总预算：超出时返回已有结果或兜底文案
DISPATCH_TIMEOUT_S = auth.env_int("DISPATCH_TIMEOUT_S", 20)     # 调度模型单次超时
DISPATCH_RETRIES = auth.env_int("DISPATCH_RETRIES", 1)          # 调度模型失败后的重试次数（共尝试 1 + 重试次数 次），仍失败按规则兜底
FALLBACK_RESERVE_S = auth.env_int("FALLBACK_RESERVE_S", 10)   # 给"regulation_qa 超时 → 改用条文列表"预留的时间
PROJECT_TIMEOUT_S = 15      # 项目信息提取单次超时，超时沿用已有项目信息
MIN_DISPATCH_S = 8          # 剩余时间少于此值时不再调用调度模型
MIN_FALLBACK_S = 2          # 降级检索（search_clauses）至少需要的剩余时间
MIN_QA_S = 3                # regulation_qa 至少需要的时间；不够时直接降级
PREFETCH_GRACE_S = 1        # 预执行超出自己的时间上限时，最多再等这么久（其余预留时间给降级检索）
SUMMARY_MIN_S = 5           # 剩余时间少于此值时本轮不压缩摘要（留到下一轮）
NO_RESULT_TEXT = "抱歉，这一轮没有得到结果，请换一种说法再试。"
PREFETCH = os.environ.get("AGENT_PREFETCH", "1") != "0"   # 首轮预执行开关（单元测试中关闭）
_pool = ThreadPoolExecutor(max_workers=16)
_last_raw = {}              # 会话 → 本轮最后一个工具的原始结果（评测脚本读取，不随接口返回）

SYSTEM = """你是“筑查”的调度模块。你只做三件事：选择工具、把用户问题改写成独立完整的问题、必要时给一句简短引导语。
规范内容由工具给出并由程序排版，你不得自己回答规范问题、不得补充任何条文、数值或结论。

工具分工：
- regulation_qa：用户想得到有规范依据的答案（绝大多数问题）。
- get_clause：用户明确给出了条文号（如“查一下 GB 50096 第6.3.2条”“GB50067第6.0.3条还有效吗”）。
- search_clauses：用户明确只要条文列表或原文、不要结论（如“列出……的条文”“有哪些条文涉及……”）。
- 闲聊、问候、与建筑规范无关的问题：不调用工具，用一两句话说明本产品可以查询已收录的建筑规范条文、回答规范问题，并请用户提出具体问题。

改写规则（question / query 参数）：
1. 必须是不看上下文也能理解的独立问题：把追问（如“那高层呢”）、指代、补充条件与上文合并；
2. 上一轮系统向用户追问了缺失信息（见“待衔接”），本轮用户在回答追问：把原问题与本轮回答合并成一个完整问题；
3. 上一轮系统给出了章节目录（见“待衔接”），本轮用户选择了方向（章节号、章节名或自由描述）：把原问题的主题与所选方向合并成一个具体问题，
   例如原问题“建筑防火有哪些要求”、选择“安全疏散” → “建筑防火设计中安全疏散与避难设施有哪些要求？”；
4. 只使用用户说过的内容，不编造条件；项目信息会由系统另行传给工具，不必写进问题，除非它是问题本身的条件；
5. 用户的新问题本身已经完整、与上文无关时，逐字使用用户原话，不要润色；
   合并上文时保留用户问到的每一个方面，不得删减，也不得增加用户没问的方面、规范名称或“有哪些规范要求”之类的扩写；
6. 指代不明时（如“这个前室”“这个建筑”，而上文并没有提到对应的对象），不要强行和上文合并，按原话调用 regulation_qa，由它判断是否需要向用户追问。
无论上文如何，回答都只能通过调用工具产生；除闲聊外，不要直接输出文字回答。
引导语（lead 参数）：可选，一句不超过 40 字，不含任何规范结论、数值或条文号；多数情况留空。
工具返回“规范未收录”“条文不存在”等结果时，可以改用其他工具（如 regulation_qa 或 search_clauses），或用一两句话向用户说明情况。"""

# 第 6 步：会话关联了图纸自查任务时追加的说明（改动原因见 docs/提示词改动_第6步_图纸对话_20261021.md）
SYSTEM_DRAWING = """
本会话关联了一份图纸自查任务（见对话状态），另外可用三个工具：
- drawing_result：用户询问这份图纸的检查结果、某条规则为什么判为问题或需核对、识别出的层数层高等时调用。
- drawing_recheck：用户明确陈述了要修正的识别信息（如“二层层高其实是 3.0 m”“这樘门是卫生间门”“这部是检修楼梯”）时调用，
  把用户说的内容原样整理成修正项；object_id 只能取对话状态中列出的对象编号。
- drawing_revise：用户表示已按批注改好图纸、要上传修改后的图纸复查（如“我改好了，再查一下”）时调用，不需要参数；系统会先确认，再给出上传入口。
约束：
1. 只有用户明确陈述了修正内容才调用 drawing_recheck；不得根据推测、常识或“可能”替用户修正，用户只是提问或表示怀疑时调用 drawing_result 或请用户说明正确值；
2. 系统会先向用户复述修正内容并请用户确认，确认后才重新检查；你不需要也不得自行宣称已经修正或已经重新检查；
3. 修正只能针对输入信息（前提、建筑信息、对象属性），不能修改规范限值或直接改判结论；用户要求“改成通过”“把限值改成……”时，不调用工具，用一句话说明只能修正识别信息；
4. 检查结论由系统根据工具结果排版，你不得复述或改写结论。"""


def _turn_line(i, t):
    """历史轮次的紧凑文字描述（放在【对话状态】里，不作为 assistant 消息，避免模型模仿格式输出文本）。"""
    tl = json.loads(t["tools_json"] or "[]")
    tool = "、".join(x["name"] for x in tl if x.get("status") == "ok") or "未调用工具"
    line = f"{i}. 用户：{t['user_message']}\n   系统：{tool}"
    if t["rewritten"]:
        line += f"，处理的问题“{t['rewritten']}”"
    line += f"，结果档位 {t['answer_mode']}"
    return line


def _context(s, proj_override=None, anchor=None, who=None):
    """who（阶段 5 任务 ①）：本轮发言人，只在项目里的图纸窗口（成员共享）才传；传了就只取本人的轮次，会话摘要里混进别人的发言时不用。
    不传（None）时与原来逐字节相同；窗口里只有本人发言时传了也相同。"""
    lines = []
    dline = drawing_tools.context_line(s, who if who else (s.get("invite_code") or ""))
    if dline:
        lines.append(dline)
    if anchor:      # 阶段 3 任务 ④：只有带图上位置的评论轮才多这一行；没有位置时调度输入与改动前逐字节相同
        detail = apply_change.anchor_context_for_prompt(drawing_tools.linked_task(s), who if who else (s.get("invite_code") or ""), anchor)
        lines.append(drawing_tools.anchor_line(anchor, detail))
    mem_block = memory.context_block(s, actor=who)
    if mem_block:
        lines.append(mem_block)
    if s["summary"] and (not who or members.summary_usable(s["id"], s["summarized_turns"], who)):
        lines.append("较早对话的摘要：" + s["summary"])
    recent_all = store.turns(s["id"], s["summarized_turns"])
    if who:       # 共享图纸窗口：别的成员的发言只在界面上显示，不进本人的调度上下文
        recent_all = [t for t in recent_all if (t.get("invite_code") or "") in ("", who)]
    recent = recent_all[-KEEP_TURNS:]
    if recent:
        lines.append("最近的对话（从早到晚）：\n" + "\n".join(_turn_line(i, t) for i, t in enumerate(recent, 1)))
    proj = clean_project(s["project"] if proj_override is None else proj_override)
    if proj:
        lines.append("已记录的项目信息（系统会自动传给工具）：" + describe_project(proj))
    p = s["state"].get("pending")
    if p and p.get("type") == "CLARIFY":
        lines.append(f"待衔接：上一轮系统针对问题“{p['question']}”追问了缺失信息：“{p['ask']}”。本轮用户很可能是在回答这个追问。")
    if p and p.get("type") == "DRAWING_CONFIRM":
        lines.append("待衔接：上一轮系统向用户复述了图纸修正内容并请用户确认。本轮用户没有直接确认；如果用户调整了修正内容，按新的内容重新调用 drawing_recheck。")
    if p and p.get("type") == "DRAWING_REVISE":
        lines.append("待衔接：上一轮系统询问用户是否上传修改后的图纸复查。本轮用户没有直接确认。")
    if p and p.get("type") == "OUTLINE":
        opts = "；".join(p.get("options", [])[:30])
        lines.append(f"待衔接：上一轮问题“{p['question']}”范围较宽，系统给出了章节目录，请用户选择方向。可选方向：{opts}。")
    return "\n".join(lines)


def _messages(s, message, proj_override=None, anchor=None, who=None):
    msgs = [{"role": "system", "content": SYSTEM + (SYSTEM_DRAWING if drawing_tools.linked_task(s) else "")}]
    ctx = _context(s, proj_override=proj_override, anchor=anchor, who=who)
    msgs.append({"role": "user", "content": (f"【对话状态】\n{ctx}\n\n【用户本轮消息】\n" if ctx else "") + message})
    return msgs


def _summarize(s, deadline=None, who=None):
    """未压缩的轮次超过 KEEP_TURNS 时，把较早的轮次压缩为摘要（保留最近 KEEP_TURNS 轮原样）。
    整轮剩余时间不足 SUMMARY_MIN_S 时跳过，下一轮再压缩。
    who（阶段 5 任务 ①，共享图纸窗口才传）：窗口里出现过别的成员的发言就不再压缩（摘要不能混进别人的发言再给本人用）。"""
    if who and members.other_speakers(s["id"], who):
        return 0
    all_turns = store.turns(s["id"], s["summarized_turns"])
    if len(all_turns) <= KEEP_TURNS:
        return 0
    if deadline is not None and deadline - time.time() < SUMMARY_MIN_S:
        return 0
    old = all_turns[:-KEEP_TURNS]
    text = "\n".join(f"用户：{t['user_message']}\n系统：[{t['answer_mode']}] {t['rewritten'] or ''}" for t in old)
    try:
        msg, usage, ms = glm.chat([{"role": "system", "content": "把下面的对话压缩成 200 字以内的中文摘要，只保留用户关心的主题、已确认的项目条件和未解决的问题，不写规范结论。"},
                                   {"role": "user", "content": (("已有摘要：" + s["summary"] + "\n") if s["summary"] else "") + text}],
                                  temperature=0, timeout=40, retries=1, deadline=deadline)
        s["summary"] = (msg.get("content") or "").strip()[:400]
        s["summarized_turns"] = old[-1]["idx"] + 1
        return ms
    except glm.GLMError:
        return 0


def _mode(name, r):
    if name == "regulation_qa":
        return r.get("answer_mode") or "FALLBACK"
    if name == "get_clause":
        return {"找到": "GET_CLAUSE", "整本规范已废止": "DEPRECATED"}.get(r.get("status"), "NOT_FOUND")
    if name == "search_clauses":
        return "SEARCH"
    return "FALLBACK"


def _rewritten(name, args):
    if name == "regulation_qa":
        return args["question"].strip()
    if name == "search_clauses":
        return args["query"].strip()
    if name == "get_clause":
        return f"{args['standard']} 第 {args['clause_id']} 条"
    return ""


def _stage(on_stage, key):
    """阶段钩子（第 5 步）：界面按真实阶段显示进度。钩子出错不影响回答。"""
    if on_stage:
        try:
            on_stage(key)
        except Exception:
            pass


def _prefetch_qa(message, fut_proj, current, qa_deadline, on_stage=None, personal=None):
    """首轮预执行（验收整改 10/20）：与调度模型并行，用用户原话提前调用 regulation_qa。
    消息有项目信息迹象时先等项目信息提取完成，保证传入的 project_context 与正常路径一致。
    qa_deadline：regulation_qa 必须结束的时刻（整轮截止时刻 − FALLBACK_RESERVE_S），超时出错时留出降级检索的时间。"""
    extracted = {}
    if fut_proj is not None:
        try:
            extracted, _ = fut_proj.result(timeout=max(0.5, min(PROJECT_TIMEOUT_S + 5, qa_deadline - time.time())))
        except FuturesTimeout:
            extracted = {}
    pctx, _ = project.merge(current, extracted)
    t = time.time()
    left = qa_deadline - time.time()
    if left < MIN_QA_S:
        return _qa_timeout_result("预执行开始时剩余时间不足"), 0
    r = tools.execute("regulation_qa", {"question": message}, pctx, time_limit_s=left, on_stage=on_stage, **_pk(personal))
    return r, round((time.time() - t) * 1000)


def _pk(personal):
    """个人库参与检索时才把检索范围传给工具；否则调用方式与个人库上线前完全相同。"""
    return {"personal": personal} if personal is not None and personal.active else {}


def _qa_timeout_result(reason):
    """没有真正执行（或没能等到）regulation_qa 时的超时结果，走与真实超时相同的降级路径。"""
    return {"status": "error", "answer_mode": "FALLBACK", "route": "", "answer": "", "citations": [],
            "deprecation_notices": [], "outline": [], "error": f"超时：{reason}", "trace": {}}


def _is_qa_timeout(name, r):
    return name == "regulation_qa" and r.get("status") == "error" and (r.get("error") or "").startswith("超时")


def _deprecated_standards():
    try:
        return library.get_library().deprecated_standards()
    except (OSError, ValueError):
        return []


def _dep_code_pattern(code):
    num, _ = library.code_key(code)
    m = re.match(r"^([A-Z]+(?:/T)?)(.+)$", num)
    if not m:
        return re.escape(library.half(code).strip())
    return rf"(?<![A-Za-z0-9]){re.escape(m.group(1))}\s*{re.escape(m.group(2))}(?:\s*[-—－]\s*[0-9]{{4}})?(?![0-9])"


def _dep_name_pattern(name):
    chars = [re.escape(c) for c in re.sub(r"\s+", "", library.half(name))]
    return r"\s*".join(chars) if chars else ""


def _mentions_deprecated(text, stds=None):
    s = library.half(text)
    if not s.strip():
        return False
    stds = _deprecated_standards() if stds is None else stds
    flat = re.sub(r"\s+", "", s)
    for std in stds:
        name = (std.get("name") or "").strip()
        code = (std.get("code") or "").strip()
        if name and re.sub(r"\s+", "", library.half(name)) in flat:
            return True
        if code and re.search(_dep_code_pattern(code), s, re.IGNORECASE):
            return True
    return False


def _strip_deprecated(text, stds=None):
    s = library.half(text)
    stds = _deprecated_standards() if stds is None else stds
    for std in stds:
        code = (std.get("code") or "").strip()
        name = (std.get("name") or "").strip()
        if code:
            s = re.sub(_dep_code_pattern(code), "", s, flags=re.IGNORECASE)
        if name:
            pat = _dep_name_pattern(name)
            if pat:
                s = re.sub(pat, "", s)
    s = re.sub(r"《\s*》|（\s*）|\(\s*\)|【\s*】|\[\s*\]", "", s)
    s = re.sub(r"[，,、；;：:]\s*[，,、；;：:]+", "，", s)
    s = re.sub(r"^(?:在|按|根据|依据|关于|针对)\s*[，,、；;：:]+", "", s.strip())
    s = re.sub(r"^(?:(?:里|中|内)\s*(?:的|[，,、；;：:])|的)\s*", "", s.strip())
    s = re.sub(r"^[，,、；;：:\s]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def chat(session_id, message, invite_code="", on_stage=None, drawing_task_id=None, scope=None, project_id=None, request_id=None, anchor=None):
    """invite_code：本轮所属邀请码（第 5 步，写入会话与问答日志）；on_stage：阶段回调，仅用于界面显示进度；
    drawing_task_id：关联的图纸自查任务（第 6 步；调用方须已核对任务属于该邀请码）；
    scope：个人规范库检索范围 all / official / personal（界面开关，10/28），为空时有可用文件 → all；
    project_id：新建会话时所属项目（阶段 2 任务 ②，已存在会话忽略）；
    request_id：可选请求编号（阶段 2 第 12 节），用于停止生成检查点；
    anchor：评论标注 / 画笔标注在图上的位置（阶段 3 任务 ④，调用方已校验并填好 object；只有图纸窗口有），为空时与改动前完全相同。
    范围与用户身份在这里按邀请码构造（personal_api.scope_for），注入三个检索工具，不经过调度模型。"""
    existing = None
    if session_id:
        try:
            existing = store.get_session(session_id, create=False)
        except sqlite3.OperationalError:
            existing = None
    scope_pid = (existing.get("project_id") if existing is not None else project_id) or None
    personal = (personal_api.scope_for(invite_code, scope, project_id=scope_pid)
                if scope_pid else personal_api.scope_for(invite_code, scope))
    with psearch.use(personal), ExitStack() as turn_resources:  # 渲染引用与附图时也按同一范围解析个人库条文
        return _chat(session_id, message, invite_code, on_stage, drawing_task_id, personal, turn_resources,
                     project_id=project_id, request_id=request_id, anchor=anchor)


def _describe_in_project_changes(new_changes, conflict_changes):
    """项目内窗口的变更提示：新字段写'已记入项目信息：…'；与项目信息不同的字段提示本轮按本次输入回答。"""
    parts = []
    if new_changes:
        parts.append("已记入项目信息：" + "；".join(f"{c['字段']} {c['新值']}" for c in new_changes))
    if conflict_changes:
        parts.append("；".join(
            f"本轮按你这次说的{c['字段']} {'未提供' if c['新值'] is None else c['新值']}回答（项目信息里是 {c['原值']}）"
            for c in conflict_changes
        ))
    return "。".join(parts)


def _chat(session_id, message, invite_code, on_stage, drawing_task_id, personal, turn_resources,
          project_id=None, request_id=None, anchor=None):
    t0 = time.time()
    _stage(on_stage, "understand")
    deadline = t0 + TURN_BUDGET_S

    def remaining():
        return deadline - time.time()

    def is_cancelled():
        return bool(request_id and cancel.is_cancelled(request_id))

    store.init()
    s = store.get_session(session_id, owner=invite_code, project_id=project_id, kind="qa")
    who = members.actor_for_session(s, invite_code)         # 本轮发言人：成员在别人建的共享图纸窗口里是他自己，其余与原来相同
    active_proj = projects.active_project_for_session(s)
    base_proj = active_proj["info"] if active_proj else s["project"]
    if is_cancelled():
        scope_info = personal.describe()
        timings = {"agent_ms": 0, "project_ms": 0, "memory_ms": 0, "tool_ms": 0, "render_ms": 0,
                   "total_ms": round((time.time() - t0) * 1000)}
        rec = {
            "user_message": message, "rewritten": "", "route": "", "answer_mode": "CANCELLED",
            "answer": "", "tools": [], "citations": [], "stages": timings, "tokens": 0, "project": base_proj,
            "result": {"deprecation_notices": [], "outline": [], "folded_groups": [], "removed_items": [],
                       "degraded": [], "model_text": "", "prefetch": None, "fallback_from": "", "fallback_error": "",
                       "cancelled": True},
            "invite_code": who,
            "drawing_task_id": drawing_tools.linked_task(s) or "",
            "uses_personal": False, "scope": scope_info["scope"],
        }
        store.add_cancelled_turn(request_id or "", s["id"], who, message, rec)
        return {
            "session_id": s["id"], "turn_id": None, "turn_index": None, "cancelled": True,
            "original_question": message, "rewritten_question": "", "tools": [], "project_info": base_proj,
            "project_updates": [], "project_conflicts": [], "memory_updates": [], "memory_notice": "",
            "timings": timings, "tokens": {"agent": 0, "tool": 0, "project": 0},
            "answer": "", "answer_mode": "CANCELLED", "route": "", "citations": [], "deprecation_notices": [],
            "outline": [], "folded_groups": [], "folded_items": [], "clause": None, "search": None,
            "removed_items": [], "structured": None, "lead": "", "notice": "", "fallback_from": "",
            "fallback_error": "", "drawing": None, "degraded": [], "prefetch": None, "scope": scope_info,
            "project_notice": "",
        }
    if drawing_task_id:
        drawing_tools.link(s, drawing_task_id, invite_code)
        active_proj = projects.active_project_for_session(s)
        base_proj = active_proj["info"] if active_proj else s["project"]
    mem_owner = who
    mem_proj = projects.get_project(s.get("project_id"), mem_owner) if s.get("project_id") else None
    mem_scope_pid = mem_proj["id"] if mem_proj else None
    mem_existing = memory.list_for_extract(mem_owner, project_id=mem_scope_pid, session_id=s["id"])
    task_id = drawing_tools.linked_task(s)
    rule_enabled = bool(task_id and my_rule_comments.enabled(anchor, message))
    rule_slot = turn_resources.enter_context(my_rule_comments.DraftSlot(who)) if rule_enabled else None
    rule_limited = rule_slot is not None and not rule_slot.allowed
    rule_result = my_rule_comments.invalid(my_rule_comments.LIMIT_MESSAGE) if rule_limited else None
    tool_defs = tools.TOOLS + (drawing_tools.tools_for(anchor) if task_id else [])
    fut_proj = _pool.submit(project.extract, message, base_proj, deadline, PROJECT_TIMEOUT_S) if not rule_limited else None
    fut_mem = _pool.submit(memory.extract, message, mem_existing, deadline, memory.TIMEOUT_S) if not rule_enabled else None
    rule_record_called = False
    scope_who = who if members.is_shared_window(s) else None          # 共享图纸窗口：调度上下文只取本人的轮次
    messages = _messages(s, message, proj_override=active_proj["info"] if active_proj else None, anchor=anchor, who=scope_who)
    if rule_enabled and not rule_limited:
        tool_defs.append(my_rule_comments.TOOL)
        messages.insert(1, {"role": "system", "content": my_rule_comments.GUIDE})
    tool_log, results, final_text = [], [], None
    agent_ms = tool_ms = tokens_agent = tokens_tool = 0
    calls, retried, proj, changes, proj_call = 0, False, None, [], None
    degraded = []
    cancelled = False
    bg_change_future = None
    bg_change_id = None

    def ensure_project():
        nonlocal proj, changes, proj_call
        if proj is None and fut_proj is None:
            proj = base_proj
        if proj is None:
            try:
                extracted, proj_call = fut_proj.result(timeout=max(0.5, min(PROJECT_TIMEOUT_S + 5, remaining())))
            except FuturesTimeout:
                extracted, proj_call = {}, {"ms": 0, "tokens": 0, "error": "等待超时"}
            if proj_call and proj_call.get("error"):
                degraded.append(f"项目信息提取失败，沿用已有项目信息：{proj_call['error'][:120]}")
            proj, changes = project.merge(base_proj, extracted)
        return proj

    pending = s["state"].get("pending") or {}
    if pending and scope_who and members.last_turn_speaker(s["id"]) not in ("", scope_who):
        s["state"].pop("pending", None)         # 共享图纸窗口：别的成员留下的待确认 / 待衔接状态不能由本人"确认"
        pending = {}
    # 图纸修正的确认：上一轮已向用户复述修正内容，本轮用户明确确认 → 由代码直接执行（不经过调度模型，执行的是复述过的那份修正）
    # 确认必须出现在复述之后的下一轮（10/21 答复第 26 条）：本轮不是紧接复述的那一轮、或用户没有明确确认，待确认立即作废
    # V0.5：改后复查的确认（DRAWING_REVISE）同一做法：紧接着的下一轮明确确认才给出上传入口
    if pending.get("type") in DRAWING_PENDING and not (
            drawing_tools.AFFIRM.match(message or "") and pending.get("turn_index") == store.count_turns(s["id"]) - 1):
        s["state"].pop("pending", None)
        pending = {}
    if pending.get("type") in DRAWING_PENDING and not rule_limited:
        if is_cancelled():
            cancelled = True
            calls = MAX_CALLS
        else:
            t1 = time.time()
            tname = DRAWING_PENDING[pending["type"]]
            targs = {"corrections": pending.get("corrections") or {}} if tname == "drawing_recheck" else {}
            r = drawing_tools.execute(tname, targs, s, who, message)
            results.append((tname, {}, r))
            tool_log.append({"name": tname, "args": {}, "status": "ok", "by": "user_confirm", "ms": round((time.time() - t1) * 1000),
                             "mode": "DRAWING", "result_status": r["status"]})
            calls = MAX_CALLS        # 不再调度
    # 会话第一轮且没有待衔接状态：没有需要消解的上下文，regulation_qa 直接用用户原话（开发集评测发现模型会擅自扩写或删减问题，
    # 导致路由与召回变化）；模型给出的改写只记日志。search_clauses 仍用模型提炼的检索主题。
    fresh = not s["summary"] and store.count_turns(s["id"]) == 0 and not pending
    # 首轮预执行：与调度模型并行提前调用 regulation_qa；模型选的是 regulation_qa 时直接使用，否则丢弃
    prefetch = _pool.submit(_prefetch_qa, message, fut_proj if project.has_cue(message) else None, base_proj,
                            deadline - FALLBACK_RESERVE_S, on_stage, personal) if fresh and PREFETCH and not rule_enabled else None
    prefetch_status = "miss" if prefetch else None
    fallback_failed, fallback_question = False, ""

    def code_fallback(question, qa_args, entry_reason):
        """regulation_qa 超时出错：由代码直接用同一问题调用 search_clauses（不经过调度模型）。成功返回 True。"""
        nonlocal fallback_failed, fallback_question, tool_ms
        fallback_question = question
        left = remaining()
        if left < MIN_FALLBACK_S:
            fallback_failed = True
            tool_log.append({"name": "search_clauses", "args": {"query": question}, "status": "skipped", "by": "code_fallback",
                             "errors": [f"剩余时间不足（{max(0.0, left):.1f} 秒）"], "ms": 0})
            degraded.append(f"regulation_qa {entry_reason}，剩余时间不足，未能改用条文列表")
            return False
        _stage(on_stage, "retrieve")
        t = time.time()
        try:
            r2 = tools.execute("search_clauses", {"query": question}, time_limit_s=max(0.5, remaining()), **_pk(personal))
            err = "" if r2.get("results") else "没有检索到相关条文"
        except Exception as e:      # 检索也超时或出错：兜底文案
            r2, err = None, f"{type(e).__name__}: {e}"[:200]
        ms2 = round((time.time() - t) * 1000)
        tool_ms += ms2
        if err:
            fallback_failed = True
            tool_log.append({"name": "search_clauses", "args": {"query": question}, "status": "failed", "by": "code_fallback",
                             "errors": [err], "ms": ms2})
            degraded.append(f"regulation_qa {entry_reason}，改用条文列表也失败：{err[:80]}")
            return False
        results.append(("search_clauses", {"query": question}, r2))
        tool_log.append({"name": "search_clauses", "args": {"query": question}, "status": "ok", "by": "code_fallback",
                         "ms": ms2, "mode": "SEARCH"})
        degraded.append(f"regulation_qa {entry_reason}，已由代码改用条文列表")
        return True

    while calls < MAX_CALLS and not rule_limited:
        if is_cancelled():
            cancelled = True
            break
        if remaining() < MIN_DISPATCH_S:
            if results:
                break
            if prefetch is not None and prefetch_status == "miss":
                # 剩余时间不多、预执行还在运行：不再调用调度模型，直接按规则选工具（首轮即使用预执行结果）
                degraded.append("剩余时间不足，不再调用调度模型，按规则选择工具")
                msg, usage, ms = _rule_based_call(s, message), {}, 0
            else:
                degraded.append("整轮超出时间预算，停止调度")
                break
        else:
            t_glm = time.time()
            try:
                # 调度模型的截止时刻同样扣掉降级预留：重试再多也不占用降级检索的时间
                msg, usage, ms = glm.chat(messages, tools=tool_defs, timeout=DISPATCH_TIMEOUT_S,
                                          retries=1 + max(0, DISPATCH_RETRIES), deadline=deadline - FALLBACK_RESERVE_S)
            except glm.GLMError as e:
                # 调度模型不可用（超时、网络中断）：按规则选工具兜底，不让整轮报错；失败等待的时间也计入调度耗时
                agent_ms += round((time.time() - t_glm) * 1000)
                degraded.append(f"调度模型调用失败，按规则选择工具：{str(e)[:120]}")
                if results:
                    break
                msg, usage, ms = _rule_based_call(s, message), {}, 0
        agent_ms += ms
        tokens_agent += usage.get("total_tokens", 0)
        tcs = msg.get("tool_calls") or []
        if not tcs:
            final_text = (msg.get("content") or "").strip()
            break
        messages.append(glm.assistant_message(msg, tcs))   # DeepSeek 思考模式须回传 reasoning_content；GLM 与改动前相同
        # 若模型同一轮并行拆出多个 drawing_apply_change，执行前合并为单次调用以便统一归并 single+similar
        apply_idxs = [idx_tc for idx_tc, x in enumerate(tcs) if x.get("function", {}).get("name") == "drawing_apply_change"]
        if len(apply_idxs) > 1:
            merged_acts, merged_lead, ok_merge = [], "", True
            for idx_tc in apply_idxs:
                try:
                    parsed = json.loads(tcs[idx_tc]["function"].get("arguments") or "{}")
                except ValueError:
                    ok_merge = False
                    break
                if not isinstance(parsed, dict) or not isinstance(parsed.get("actions"), list):
                    ok_merge = False
                    break
                merged_acts.extend(parsed["actions"])
                if not merged_lead and parsed.get("lead"):
                    merged_lead = parsed["lead"]
            if ok_merge and merged_acts:
                first_idx = apply_idxs[0]
                tcs = [
                    ({**tcs[first_idx], "function": {**tcs[first_idx]["function"], "arguments": json.dumps(
                        {"actions": merged_acts, **({"lead": merged_lead} if merged_lead else {})}, ensure_ascii=False,
                    )}} if j == first_idx else x)
                    for j, x in enumerate(tcs)
                    if j == first_idx or j not in set(apply_idxs[1:])
                ]
        mixed_rule_edit = rule_enabled and any(
            tc["function"]["name"] == my_rule_comments.NAME for tc in tcs
        ) and bool(apply_idxs)
        if mixed_rule_edit:
            # 先改结果再试跑，两个请求独立校验。
            tcs = sorted(tcs, key=lambda tc: {"drawing_apply_change": 0, my_rule_comments.NAME: 1}.get(tc["function"]["name"], 2))
        stop = False
        for tc in tcs:
            if is_cancelled():
                cancelled = True
                stop = True
                break
            calls += 1
            name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except ValueError:
                args = None
            if name == my_rule_comments.NAME and rule_enabled:
                errs = my_rule_comments.validate_args(args, message)
            elif name in drawing_tools.NAMES and task_id:
                errs = drawing_tools.validate(
                    name, args,
                    task_id=drawing_tools.linked_task(s) if name == "drawing_apply_change" else None,
                    invite_code=who if name == "drawing_apply_change" else None,
                    anchor=anchor if name == "drawing_apply_change" else None,
                ) if args is not None else ["参数不是合法的 JSON"]
            else:
                errs = tools.validate(name, args) if args is not None else ["参数不是合法的 JSON"]
            if errs:
                tool_log.append({"name": name, "args": args, "status": "invalid", "errors": errs, "ms": 0})
                messages.append({"role": "tool", "tool_call_id": tc["id"],
                                 "content": json.dumps({"error": "参数校验失败：" + "；".join(errs) + "。请修正后重新调用。"}, ensure_ascii=False)})
                if retried:          # 已重试过一次：不再让模型改参数
                    stop = True
                    break
                retried = True
                continue
            if name == my_rule_comments.NAME and rule_enabled:
                if rule_result is None:
                    rule_record_called = True
                    t1 = time.time()
                    rule_result = my_rule_comments.record(message, who, task_id, anchor, remaining(), is_cancelled, rule_slot)
                    ms_tool = round((time.time() - t1) * 1000)
                    tool_ms += ms_tool
                    if rule_result is not None:
                        status = rule_result["result"]
                        tool_log.append({"name": name, "args": args, "status": "ok" if status == "saved" else status,
                                         "mode": "DRAWING", "ms": ms_tool, "result_status": status})
                stop = True
                break
            if name == "drawing_apply_change":
                t1 = time.time()
                try:
                    prep = apply_change.prepare_change(drawing_tools.linked_task(s), who, args, anchor=anchor)
                except apply_change.ApplyChangeError as e:
                    ms_tool = round((time.time() - t1) * 1000)
                    tool_log.append({"name": name, "args": args, "status": "invalid", "errors": [e.message], "ms": ms_tool})
                    messages.append({"role": "tool", "tool_call_id": tc["id"],
                                     "content": json.dumps({"error": "参数校验失败：" + e.message + "。请修正后重新调用。"}, ensure_ascii=False)})
                    if retried:
                        stop = True
                        break
                    retried = True
                    continue
                reserved = apply_change.reserve_processing_change(
                    prep, actor=who, session_id=s["id"],
                    thread_id=str(anchor.get("thread_id")) if isinstance(anchor, dict) and anchor.get("thread_id") else None,
                )
                bg_change_id = reserved["change_id"]
                fut_chg = _pool.submit(
                    apply_change.execute_prepared,
                    prep, who,
                    session_id=s["id"],
                    thread_id=str(anchor.get("thread_id")) if isinstance(anchor, dict) and anchor.get("thread_id") else None,
                    existing_change_id=bg_change_id,
                    is_cancelled_fn=is_cancelled,
                )
                try:
                    r = fut_chg.result(timeout=max(0.05, remaining() - 0.5))
                    if r is None:
                        cancelled = True
                except FuturesTimeout:
                    bg_change_future = fut_chg
                    r = {
                        "status": "processing",
                        "text": apply_change.render_applied_change([], status="processing"),
                        "payload": {"task_id": drawing_tools.linked_task(s), "version": None},
                        "applied_change": reserved,
                    }
                except apply_change.ApplyChangeError as e:
                    apply_change.delete_change_record(bg_change_id)
                    bg_change_id = None
                    r = {"status": "error", "text": f"未能按评论修改：{e.message}",
                         "payload": {"task_id": drawing_tools.linked_task(s), "version": None}}
                ms_tool = round((time.time() - t1) * 1000)
                tool_ms += ms_tool
                if not cancelled:
                    results.append((name, args, r))
                    tool_log.append({"name": name, "args": args,
                                     "status": "ok" if r["status"] in ("ok", "processing") else "error",
                                     "ms": ms_tool, "mode": "DRAWING", "result_status": r["status"]})
                if mixed_rule_edit:
                    continue
                stop = True
                break
            if name in drawing_tools.NAMES:
                t1 = time.time()
                r = drawing_tools.execute(name, args, s, who, message)
                ms_tool = round((time.time() - t1) * 1000)
                tool_ms += ms_tool
                results.append((name, args, r))
                tool_log.append({"name": name, "args": args, "status": "ok", "ms": ms_tool, "mode": "DRAWING", "result_status": r["status"]})
                stop = True          # 图纸工具的结果都由代码渲染作答
                break
            pctx = ensure_project() if name == "regulation_qa" else None
            if is_cancelled():
                cancelled = True
                stop = True
                break
            entry = {}
            if name == "regulation_qa" and fresh and args["question"].strip() != message.strip():
                entry["agent_rewrite"] = args["question"]
                args = {**args, "question": message}
            t1 = time.time()
            r = None
            if name == "regulation_qa" and prefetch is not None and prefetch_status == "miss":
                try:
                    # 预执行的时间上限是整轮截止 − 预留；最多再等 PREFETCH_GRACE_S，其余预留时间给降级检索
                    r, ms_tool = prefetch.result(timeout=max(0.5, deadline - FALLBACK_RESERVE_S + PREFETCH_GRACE_S - time.time()))
                    prefetch_status = "hit"
                    entry["prefetch"] = "hit"
                    entry["prefetch_wait_ms"] = round((time.time() - t1) * 1000)
                except FuturesTimeout:
                    # 预执行没能在时间内返回：标记为已用（不再重复等待），按超时处理并直接降级
                    prefetch_status = "timeout"
                    entry["prefetch"] = "timeout"
                    degraded.append("预执行的 regulation_qa 超出时间上限")
                    r, ms_tool = _qa_timeout_result("预执行未在时间上限内完成"), round((time.time() - t1) * 1000)
            elif name == "regulation_qa" and prefetch_status == "timeout":
                r, ms_tool = _qa_timeout_result("预执行未在时间上限内完成"), 0
            if r is None:
                if name == "regulation_qa" and remaining() - FALLBACK_RESERVE_S < MIN_QA_S:
                    # 剩余时间扣掉降级预留后已不够跑 regulation_qa：直接按超时处理，改用条文列表
                    r, ms_tool = _qa_timeout_result("剩余时间不足，未执行"), 0
                else:
                    # 上一轮给了目录、本轮用户选了方向：不再重复给目录
                    if name != "regulation_qa":
                        _stage(on_stage, "retrieve")
                    r = tools.execute(name, args, pctx, allow_outline=pending.get("type") != "OUTLINE",
                                      time_limit_s=remaining() - FALLBACK_RESERVE_S if name == "regulation_qa" else None,
                                      on_stage=on_stage, **_pk(personal))
                    ms_tool = round((time.time() - t1) * 1000)
            tool_ms += ms_tool
            if name == "regulation_qa":
                tokens_tool += r.get("trace", {}).get("tokens", 0)
            results.append((name, args, r))
            if name == "regulation_qa" and r.get("status") == "error":
                entry["error"] = (r.get("error") or "")[:200]       # 出错原因记入日志（含错误类型），供统计 regulation_qa → search_clauses 降级
            tool_log.append({"name": name, "args": args, **entry, "status": "ok", "ms": ms_tool, "mode": _mode(name, r),
                             "stages_ms": r.get("trace", {}).get("stages_ms", {}) if name == "regulation_qa" else {}})
            if name == "regulation_qa" and r.get("answer_mode") == "DEPRECATED":
                dep_stds = _deprecated_standards()
                if not _mentions_deprecated(message, dep_stds):
                    cleaned = _strip_deprecated(args["question"], dep_stds) if _mentions_deprecated(args["question"], dep_stds) else ""
                    if cleaned and len(cleaned) < 2:
                        cleaned = message.strip()
                    elif not cleaned and args["question"].strip() != message.strip():
                        cleaned = message.strip()
                    if cleaned and not is_cancelled():
                        retry_args = {**args, "question": cleaned}
                        t_retry = time.time()
                        if remaining() - FALLBACK_RESERVE_S < MIN_QA_S:
                            r2, ms_retry = _qa_timeout_result("去掉已废止规范重试时剩余时间不足"), 0
                        else:
                            r2 = tools.execute("regulation_qa", retry_args, pctx,
                                               allow_outline=pending.get("type") != "OUTLINE",
                                               time_limit_s=remaining() - FALLBACK_RESERVE_S,
                                               on_stage=on_stage, **_pk(personal))
                            ms_retry = round((time.time() - t_retry) * 1000)
                        tool_ms += ms_retry
                        tokens_tool += r2.get("trace", {}).get("tokens", 0)
                        args, r = retry_args, r2
                        results[-1] = (name, args, r)
                        retry_entry = {"by": "deprecated_rewrite_retry"}
                        if r.get("status") == "error":
                            retry_entry["error"] = (r.get("error") or "")[:200]
                        tool_log.append({"name": name, "args": args, **retry_entry, "status": "ok", "ms": ms_retry,
                                         "mode": _mode(name, r), "stages_ms": r.get("trace", {}).get("stages_ms", {})})
            if _is_qa_timeout(name, r):
                if is_cancelled():
                    cancelled = True
                    stop = True
                    break
                # 回归评测修复：超时出错不再交回调度模型，由代码直接改用条文列表（成功与否本轮都到此为止）
                code_fallback(args["question"].strip(), args, "超时")
                stop = True
                break
            if tools.is_terminal(name, r) or calls >= MAX_CALLS:
                stop = True
                break
            messages.append({"role": "tool", "tool_call_id": tc["id"],
                             "content": json.dumps(tools.brief(name, r), ensure_ascii=False)})
        if stop:
            break

    cancelled = cancelled or is_cancelled()
    if cancelled:
        if proj is None:
            if fut_proj is not None and fut_proj.done():
                try:
                    extracted, proj_call = fut_proj.result(timeout=0)
                    proj, changes = project.merge(base_proj, extracted)
                except Exception:
                    proj, changes, proj_call = base_proj, [], None
            else:
                proj, changes, proj_call = base_proj, [], None
    else:
        ensure_project()
    _stage(on_stage, "compose")
    t2 = time.time()
    new_changes = []
    if active_proj is not None:
        new_changes = [c for c in changes if c["原值"] is None and c["新值"] is not None]
        conflict_changes = [c for c in changes if c["原值"] is not None]
        proj_note = _describe_in_project_changes(new_changes, conflict_changes)
        project_conflicts = [
            {"field": c["字段"], "project_value": c["原值"], "turn_value": c["新值"]}
            for c in conflict_changes
        ]
        resp_updates = new_changes
    else:
        proj_note = project.describe_changes(changes)
        project_conflicts = []
        resp_updates = changes
    note = proj_note
    proj_failed = bool(proj_call and proj_call.get("error")) and project.has_cue(message)
    if proj_failed:
        # 项目信息提取失败（含 429 重试后仍失败）且消息有项目信息迹象：提示用户再说一次
        note = "。".join(x for x in (note, project.FAIL_HINT) if x)
    lead = ""
    out = {"answer": "", "answer_mode": "CHAT", "route": "", "citations": [], "deprecation_notices": [], "outline": [],
           "folded_groups": [], "folded_items": [], "clause": None, "search": None, "removed_items": [],
           "structured": None, "lead": "", "notice": "", "fallback_from": "", "fallback_error": "", "drawing": None}
    if fallback_failed:
        results = []        # regulation_qa 超时、改用条文列表也失败：不渲染超时回答，统一给兜底文案
    fallback_from, fallback_error = _fallback_info(results)
    _proposal_cache = []

    def _detect_proposal():
        # 评论提议每轮只判定一次（闲聊回答与附加字段共用）：先走原关键词房间路径（命中则逐字节不变）；
        # 未命中且有可定位对象与口径线索词时，再交模型整理为结构化建议（模型只提建议，不改判定）。
        if not _proposal_cache:
            tid = drawing_tools.linked_task(s)
            hit = drawing_tools.detect_rule_proposal(anchor, message, tid, who)
            if hit is None and tid:
                rem = remaining()
                if rem >= 3:
                    from . import note_proposals
                    hit = note_proposals.extract_comment_proposal(
                        anchor, message, tid, who,
                        timeout=min(note_proposals.COMMENT_TIMEOUT_S, rem - 2),
                    )
            _proposal_cache.append(hit)
        return _proposal_cache[0]

    if results:
        name, args, r = results[-1]
        lead = apply_change.clean_apply_lead(args.get("lead", "")) if name == "drawing_apply_change" else args.get("lead", "")
        out["answer_mode"] = _mode(name, r)
        if r.get("library_missing"):
            body = r["message"]
            out["answer_mode"] = "NOT_FOUND"
            out["structured"] = {"kind": "notice", "text": body}
        elif name in drawing_tools.NAMES:
            body = r["text"]
            out["answer_mode"] = "DRAWING"
            p = r.get("payload") or {}
            out["drawing"] = {"task_id": drawing_tools.linked_task(s), "tool": name, "status": r["status"],
                              "version": p.get("version"), "awaiting_confirmation": bool(r.get("pending")),
                              "upload": r.get("upload")}          # V0.5：改后复查确认后的上传入口 {task_id, revision}
            out["structured"] = {"kind": "drawing", "text": body, **out["drawing"]}
            if r.get("applied_change"):
                out["applied_change"] = r["applied_change"]
        elif name == "regulation_qa":
            body, removed = render.render_qa(r)
            if r.get("library_notice"):
                out["library_notice"] = r["library_notice"]
            out.update(route=r["route"], citations=_citations(r), deprecation_notices=r["deprecation_notices"],
                       outline=r["outline"], folded_groups=r.get("folded_groups", []),
                       folded_items=r.get("folded_items", []), removed_items=removed,
                       clarification=r.get("clarification", {}))
            out["structured"] = structured.build_qa(body, r)
        elif name == "get_clause":
            body = render.render_clause(r)
            out["clause"] = {**r, "figure_urls": [render.figure_url(p) for p in r["figures"]],
                             "figure_info": figure_info(r["standard_code"], r["figures"])}
        else:
            body = render.render_search(r)
            out["search"] = {**r, "results": [{**x, "figure_info": figure_info(x["standard_code"], x["figures"])}
                                              for x in r["results"]]}
            if fallback_from:
                # regulation_qa 出错、改用 search_clauses：固定提示放在回答顶部，说明这不是完整回答
                body = render.FALLBACK_SEARCH_NOTICE + "\n\n" + body
                out["notice"] = render.FALLBACK_SEARCH_NOTICE
        if final_text and name not in drawing_tools.NAMES and not tools.is_terminal(name, r):
            # 工具没有直接结果时，附模型的简短说明：逐句过滤数字、条文号与规范性用语，全被丢弃时用固定模板
            body = body + "\n\n" + render.filter_model_text(final_text)
            body = render.audit_citations(body)["answer"]
        rewritten = _rewritten(name, args)
        if not (cancelled or is_cancelled()):
            _last_raw[s["id"]] = (name, r)
    else:
        rewritten = fallback_question
        clarify = render.clean_clarification(final_text) if (anchor and not proj_note and not cancelled and not fallback_failed) else ""
        if cancelled:
            out["answer_mode"] = "CANCELLED"
            body = ""
        elif clarify:
            body = clarify
            out["structured"] = {"kind": "chat", "text": body}
        elif fallback_failed or any(t["status"] == "invalid" for t in tool_log) or (degraded and not final_text):
            out["answer_mode"] = "FALLBACK"
            body = NO_RESULT_TEXT
        else:
            if anchor and not proj_note:
                body = render.render_chat_anchor(False)
            else:
                body = render.render_chat(proj_note)
            out["structured"] = {"kind": "chat", "text": body}
        if not (cancelled or is_cancelled()):
            _last_raw[s["id"]] = (None, None)
    if rule_result is not None:
        rule_body = my_rule_comments.render(rule_result)
        body = body + "\n\n" + rule_body if results else rule_body
        out["my_rule"] = rule_result
        if not results:
            out["answer_mode"] = "DRAWING"
            out["structured"] = {"kind": "chat", "text": body}
        elif out.get("structured") and "text" in out["structured"]:
            out["structured"]["text"] = body
    if fallback_from and out["search"] is not None:
        out["fallback_from"], out["fallback_error"] = fallback_from, fallback_error
    out["model_text"] = final_text or ""   # 模型自由文本原文只记日志，不随接口返回
    if cancelled and not results and not final_text:
        out["answer"] = ""
        out["lead"] = ""
    else:
        out["answer"] = render.compose(body, lead, note)
        out["lead"] = "" if body.startswith("结合你的项目条件") else render.clean_lead(lead)   # 与 compose 的判断一致，前端单独渲染
        skip_guide = (
            cancelled
            or rule_result is not None
            or (results and results[-1][0] == "drawing_apply_change")
            or (not results and anchor and not proj_note and ("？" in out["answer"] or "?" in out["answer"]))
        )
        if not skip_guide and drawing_tools.should_append_edit_guide(anchor, message, out["answer"]):
            out["answer"] = (out["answer"] + "\n\n" if out["answer"] else "") + drawing_tools.EDIT_GUIDE_REPLY
            if isinstance(out.get("structured"), dict) and "text" in out["structured"]:
                st_text = out["structured"]["text"]
                out["structured"]["text"] = (st_text + "\n\n" if st_text else "") + drawing_tools.EDIT_GUIDE_REPLY
        if not cancelled:
            reg_text, reg_notices = reg_watch.notices_for_answer(out["citations"], out["clause"], out["search"])
            if reg_notices:
                out["answer"] = (out["answer"] + "\n\n" if out["answer"] else "") + reg_text
                out["reg_notices"] = reg_notices
    render_ms = round((time.time() - t2) * 1000)

    summary_ms = 0
    out["degraded"] = degraded
    out["prefetch"] = prefetch_status
    # 个人规范库（10/28）：本轮检索范围；回答是否引用了个人库（管理后台分开统计）
    out["scope"] = personal.describe()
    uses_personal = any(c.get("tier") == "personal" for c in out["citations"]) or \
        (out["clause"] or {}).get("tier") == "personal" or \
        any(x.get("tier") == "personal" for x in ((out["search"] or {}).get("results") or []))
    out["project_notice"] = project.FAIL_HINT if proj_failed else ""
    timings = {"agent_ms": agent_ms, "project_ms": (proj_call or {}).get("ms", 0), "memory_ms": 0,
               "tool_ms": tool_ms, "render_ms": render_ms}
    timings["total_ms"] = round((time.time() - t0) * 1000)   # 写入日志用（报表的耗时列）；压缩摘要之后会再更新一次
    turn_rec = {
        "user_message": message, "rewritten": rewritten, "route": out["route"], "answer_mode": out["answer_mode"],
        "answer": out["answer"], "tools": tool_log, "citations": out["citations"], "stages": timings,
        "tokens": tokens_agent + tokens_tool + (proj_call or {}).get("tokens", 0), "project": proj,
        "result": {k: out.get(k) for k in ("deprecation_notices", "outline", "folded_groups", "removed_items", "degraded",
                                            "model_text", "prefetch", "fallback_from", "fallback_error")
                   + (("reg_notices",) if "reg_notices" in out else ())
                   + (("my_rule",) if "my_rule" in out else ())},
        "invite_code": who,
        "drawing_task_id": drawing_tools.linked_task(s) or "",         # 关联了图纸任务的会话中的各轮归入图纸自查模块（管理后台日志）
        "uses_personal": uses_personal, "scope": out["scope"]["scope"]}
    if anchor:
        turn_rec["anchor"] = anchor

    # 整轮写库之前再检查一次：已停止则只写入 cancelled_turns，跳过项目信息、记忆、待衔接、摘要、turns 等全部写入
    if cancelled or is_cancelled():
        if bg_change_id:
            apply_change.delete_change_record(bg_change_id)
        turn_rec["result"]["cancelled"] = True
        store.add_cancelled_turn(request_id or "", s["id"], who, message, turn_rec)
        return {
            "session_id": s["id"], "turn_id": None, "turn_index": None, "cancelled": True,
            "original_question": message, "rewritten_question": rewritten, "tools": tool_log,
            "project_info": base_proj, "project_updates": [], "project_conflicts": [],
            "memory_updates": [], "memory_notice": "", "timings": timings,
            "tokens": {"agent": tokens_agent, "tool": tokens_tool, "project": (proj_call or {}).get("tokens", 0)},
            **{k: v for k, v in out.items() if k != "model_text"},
        }

    # 未停止：按原路径落库项目信息、会话状态、turns、记忆与摘要
    if active_proj is not None and new_changes:
        projects.add_project_fields(active_proj["id"], active_proj["owner"], new_changes, actor=who)
    if active_proj is None:
        s["project"] = proj
    if results and results[-1][0] == "regulation_qa" and out["answer_mode"] == "CLARIFY":
        r = results[-1][2]
        s["state"]["pending"] = {"type": "CLARIFY", "question": rewritten,
                                 "ask": (r.get("clarification") or {}).get("message", "")[:300]}
    elif results and results[-1][0] == "regulation_qa" and out["answer_mode"] == "OUTLINE":
        s["state"]["pending"] = {"type": "OUTLINE", "question": rewritten,
                                 "options": [f"{g['chapter']}（{g['standard_code']}）" for g in out["outline"]]}
    elif results and results[-1][0] in ("drawing_recheck", "drawing_revise") and results[-1][2].get("pending"):
        pass        # 图纸修正 / 改后复查待用户确认：execute 已写入 state["pending"]
    elif _turn_failed(out, results) and pending:
        pass        # 本轮没有得到结果（超预算、调度失败、工具出错等）：保留待衔接状态，用户重试或再点目录章节时仍按衔接处理
    else:
        s["state"].pop("pending", None)
    turn_id, idx = store.add_turn(s["id"], turn_rec)
    memory_updates, memory_notice = [], ""
    mem_call = None
    if rule_enabled and not rule_limited and not rule_record_called:
        fut_mem = _pool.submit(memory.extract, message, mem_existing, deadline, memory.TIMEOUT_S)
    if fut_mem is None:
        pass
    elif not memory.has_cue(message):
        try:
            _, mem_call = fut_mem.result(timeout=0.5)
        except Exception:
            mem_call = None
    else:
        left_mem = remaining()
        if left_mem < memory.MIN_LEFT_S:
            mem_call = {"ms": 0, "tokens": 0, "error": "剩余时间不足，放弃记忆提取"}
        else:
            t_mem_wait = time.time()
            try:
                mem_candidates, mem_call = fut_mem.result(timeout=min(left_mem, memory.TIMEOUT_S))
            except FuturesTimeout:
                mem_candidates = []
                mem_call = {"ms": round((time.time() - t_mem_wait) * 1000), "tokens": 0, "error": "记忆提取等待超时"}
            except Exception as e:
                mem_candidates = []
                mem_call = {"ms": round((time.time() - t_mem_wait) * 1000), "tokens": 0, "error": f"{type(e).__name__}: {e}"[:120]}
            if mem_candidates:
                try:
                    s_now = store.get_session(s["id"], create=False)
                    win_title = (s_now or {}).get("title") or (message or "")[:30]
                    applied = memory.apply(
                        mem_candidates,
                        owner=mem_owner,
                        project_id=mem_scope_pid,
                        session_id=s["id"],
                        turn_id=turn_id,
                        window_title=win_title,
                    )
                    memory_updates = applied["updates"]
                    memory_notice = applied["notice"]
                except Exception as e:
                    mem_call = {**(mem_call or {}), "error": f"记忆写入失败：{type(e).__name__}: {e}"[:120]}
    timings["memory_ms"] = (mem_call or {}).get("ms", 0)
    if (mem_call or {}).get("error"):
        timings["memory_error"] = mem_call["error"][:120]
    p_now = s["state"].get("pending") or {}
    if p_now.get("type") in DRAWING_PENDING and "turn_index" not in p_now:
        p_now["turn_index"] = store.count_turns(s["id"]) - 1     # 复述所在的轮次：只有紧接着的下一轮确认才有效
    if not rule_limited and store.count_turns(s["id"]) - s["summarized_turns"] > KEEP_TURNS:
        summary_ms = _summarize(s, deadline, who=scope_who)
    store.save_session(s)
    timings["summary_ms"] = summary_ms
    timings["total_ms"] = round((time.time() - t0) * 1000)
    store.update_turn_stages(turn_id, timings)
    resp = {"session_id": s["id"], "turn_id": turn_id, "turn_index": idx, "original_question": message,
            "rewritten_question": rewritten, "tools": tool_log, "project_info": proj, "project_updates": resp_updates,
            "project_conflicts": project_conflicts, "memory_updates": memory_updates, "memory_notice": memory_notice,
            "timings": timings, "tokens": {"agent": tokens_agent, "tool": tokens_tool,
                                           "project": (proj_call or {}).get("tokens", 0)}, **{k: v for k, v in out.items() if k != "model_text"}}
    store.save_full_result(turn_id, resp)      # 返回给前端的完整结果原样存库，历史对话恢复时原样渲染
    if bg_change_id:
        thr_id = str((anchor or {}).get("thread_id") or turn_id)
        apply_change.bind_change_turn(bg_change_id, turn_id, thread_id=thr_id, mark_applied=(bg_change_future is None))
        if bg_change_future is not None:
            apply_change.attach_background_completion(bg_change_id, bg_change_future, turn_id, thr_id, lead=lead, note=note)
    return resp


def open_drawing(session_id, invite_code, task_id):
    """开启图纸核对（10/22）：会话关联图纸任务，并写入一条由代码排版的助手开场回答（等同 drawing_result 的渲染）。
    不调用调度模型、不计入问答额度；该轮记为开场回答（turns.opening = 1，不占提问序号，统计时排除）。
    调用方须已核对任务属于该邀请码且已完成、未过期。返回与 /api/chat 相同结构的结果。"""
    t0 = time.time()
    s = store.get_session(session_id, owner=invite_code)
    if (s["state"].get("pending") or {}).get("type") in DRAWING_PENDING:
        s["state"].pop("pending", None)            # 换关联任务：之前待确认的修正作废
    drawing_tools.link(s, task_id, invite_code)
    r = drawing_tools.execute("drawing_result", {}, s, invite_code, "")
    p = r.get("payload") or {}
    drawing = {"task_id": task_id, "tool": "drawing_result", "status": r["status"], "version": p.get("version"),
               "awaiting_confirmation": False, "opening": True}
    out = {"answer": r["text"], "answer_mode": "DRAWING", "route": "", "citations": [], "deprecation_notices": [], "outline": [],
           "folded_groups": [], "folded_items": [], "clause": None, "search": None, "removed_items": [],
           "structured": {"kind": "drawing", "text": r["text"], **drawing}, "lead": "", "notice": "", "fallback_from": "",
           "fallback_error": "", "drawing": drawing, "degraded": [], "prefetch": None, "project_notice": "",
           "memory_updates": [], "memory_notice": "",
           "scope": {"scope": "official", "personal_docs": 0}}   # 字段类型与 /api/chat 一致（开场回答不检索规范）
    ap = projects.active_project_for_session(s)
    pinfo = ap["info"] if ap else s["project"]
    message = f"图纸核对：{p.get('file_name') or task_id}"
    timings = {"agent_ms": 0, "project_ms": 0, "memory_ms": 0, "tool_ms": 0, "render_ms": 0, "summary_ms": 0, "total_ms": round((time.time() - t0) * 1000)}
    turn_id, idx = store.add_turn(s["id"], {
        "user_message": message, "rewritten": "", "route": "", "answer_mode": "DRAWING", "answer": out["answer"],
        "tools": [{"name": "drawing_result", "args": {}, "status": r["status"], "by": "code"}], "citations": [],
        "stages": timings, "tokens": 0, "project": pinfo, "result": {"opening": True},
        "invite_code": s.get("invite_code") or invite_code or "", "opening": True, "drawing_task_id": task_id})
    store.save_session(s)
    resp = {"session_id": s["id"], "turn_id": turn_id, "turn_index": idx, "original_question": "", "rewritten_question": "",
            "tools": [], "project_info": pinfo, "project_updates": [], "project_conflicts": [], "timings": timings,
            "tokens": {"agent": 0, "tool": 0, "project": 0}, **out}
    store.save_full_result(turn_id, resp)
    return resp


def _fallback_info(results):
    """regulation_qa 出错（status = error：超时、内部错误）后又调用了 search_clauses 并得到条文时，返回 ("regulation_qa", 错误类型)。"""
    if not results or results[-1][0] != "search_clauses" or not results[-1][2].get("results"):
        return "", ""
    for name, _args, r in results[:-1]:
        if name == "regulation_qa" and r.get("status") == "error":
            err = (r.get("error") or "").strip()
            return "regulation_qa", (err.split(":", 1)[0].split("：", 1)[0] or "unknown")[:60]
    return "", ""


def _turn_failed(out, results):
    """本轮没有得到可用结果：FALLBACK（超预算、调度失败、工具出错、依据不足）或 regulation_qa 出错后只能改用条文列表。"""
    return out["answer_mode"] == "FALLBACK" or bool(out.get("fallback_from"))


def _rule_based_call(s, message):
    """调度模型失败时的规则兜底：消息里有条文号 → get_clause；否则 → regulation_qa（待衔接时把原问题与本轮消息合并）。"""
    import re
    m = re.search(r"((?:GB|JGJ|CJJ)\s*/?T?\s*[0-9]{5}(?:-[0-9]{4})?|《[^》]+》)[^0-9]{0,6}([0-9]+(?:\.[0-9]+){2,}[A-Za-z]?)", message)
    if m:
        name, args = "get_clause", {"standard": m.group(1).strip("《》"), "clause_id": m.group(2)}
    else:
        p = s["state"].get("pending")
        q = f"{p['question']}（{message}）" if p else message
        name, args = "regulation_qa", {"question": q}
    return {"content": "", "tool_calls": [{"id": "rule-0", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def figure_info(standard_code, paths):
    """附图归属与时效（见 Library.figure_info）：附图属于已废止且无直接对应的条文时，前端加"仅供参考"标注。"""
    if not paths:
        return []
    from retrieval.library import get_library
    lib = get_library()
    std, _ = lib.resolve_standard(standard_code)
    return [{**x, "url": render.figure_url(x["path"])} for x in lib.figure_info(std, paths)]


def _citations(r):
    out = []
    for c in r.get("citations", []):
        if not c.get("used"):
            continue
        out.append({**c, "figure_urls": [render.figure_url(p) for p in c.get("figures", [])],
                    "figure_info": figure_info(c.get("standard_code", ""), c.get("figures", [])),
                    "related_appendices": [{**a, "figure_urls": [render.figure_url(p) for p in a["figures"]]}
                                           for a in c.get("related_appendices", [])]})
    return out


def update_project(session_id, patch):
    """PATCH /api/session/{id}/project：patch 中值为 null 的字段删除，其余覆盖。"""
    s = store.get_session(session_id)
    extracted = {k: v for k, v in (patch or {}).items() if v is not None}
    extracted["清除"] = [k for k, v in (patch or {}).items() if v is None]
    s["project"], changes = project.merge(s["project"], extracted)
    store.save_session(s)
    return s["project"], changes
