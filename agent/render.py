# -*- coding: utf-8 -*-
"""回答渲染：由代码根据工具的结构化结果生成回答正文，Agent 不重写规范结论。

- regulation_qa：工具已由代码生成回答正文（要点、引用、原文、附图、废止提示、目录、折叠分组），这里只在前面加
  项目信息变更提示与 Agent 的引导语，最后统一过 audit_citations（没有引用的结论性要点删除）；
- get_clause、search_clauses：按固定模板渲染；
- Agent 的引导语只保留一句（≤40 字），含数字、条文号或"应/不应/必须"等规范性用语的整句丢弃，防止模型借引导语给出结论。
"""
import re

from retrieval.qa.summary import audit_citations

FIGURE_URL = "/figures/"
LEAD_BAD_RE = re.compile(r"[0-9０-９]|第.{0,6}条|应|不应|不得|必须|严禁|宜|不宜|规定|要求是|最小|最大|不小于|不大于")


def clean_lead(lead):
    lead = (lead or "").strip().replace("\n", " ")
    if not lead:
        return ""
    lead = re.split(r"(?<=[。！？])", lead)[0][:40]
    return "" if LEAD_BAD_RE.search(lead) else lead


def figure_url(path):
    """官方库附图为相对规范库根目录的路径；个人规范库截图已是完整地址（/api/library/docs/…，需本人登录）。"""
    if not path:
        return ""
    return path if path.startswith("/") else FIGURE_URL + path


def render_qa(res):
    ids = [c["citation_id"] for c in res.get("citations", [])]
    out = audit_citations(res.get("answer", ""), ids)
    return out["answer"], out["removed"]


def render_clause(r):
    if r["status"] in ("规范未收录", "条文不存在", "本地规范缺失"):
        return f"【条文查询】\n\n{r['message']}。" + ("\n\n" + r["library_notice"] if r.get("library_notice") else "")
    lines = [f"【条文查询】{r['standard_name']}（{r['standard_code']}）第 {r['clause_id']} 条"]
    if r.get("tier") == "personal":           # 个人规范库（10/28）：来源标注
        lines[0] += "（" + " · ".join(r["tier_labels"]) + "）"
    if r["status"] == "整本规范已废止" or r["message"]:
        lines.append(f"注意：{r['message']}")
    for field in ("verification_warning", "verification_note"):
        if r.get(field):
            lines.append(r[field])
    lines += ["", f"“{r['text']}”", ""]
    meta = [f"规范状态：{r['standard_status']}", f"强制性：{r['mandatory']}"]
    if r["page"]:
        meta.append(f"PDF 页码：{r['page']}")
    lines.append("；".join(meta))
    dep = r["deprecation"]
    rev_notices = [n for n in (r.get("deprecation_notices") or []) if n.get("kind") == "reverse"]
    if "deprecation_notices" not in r and r.get("status") == "找到" and r.get("tier") != "personal":
        try:
            from retrieval.library import get_library, reverse_notice_item
            lib = get_library()
            std, _ = lib.resolve_standard(r.get("standard_code", ""))
            cid = r.get("clause_id", "")
            if std and std["状态"] != "已废止" and std.get("来源") != "个人":
                rev_notices = [reverse_notice_item(old, std["规范编号"], std["规范名称"], cid)
                               for old in lib.reverse_replacements(std, cid)]
        except (OSError, ValueError):
            rev_notices = []
    if dep["deprecated"] and dep["scope"] != "整本规范":
        lines += ["", "【废止提示】", ""]
        lines.append(f"- 本条{dep['scope'] if dep['scope'] != '全条' else ''}原强制性条文已由 {dep['basis']} 自 {dep['date']} 起废止"
                     + ("，现行条文为 " + "、".join(f"{x['standard_code']} 第 {x['clause_id']} 条" + ("（部分对应）" if x.get("partial") else "")
                                               for x in r["replacements"])
                        + "，结论以现行条文为准。" if r["replacements"]
                        else ("；" + r["replacement_note"] + "。" if r["replacement_note"] else "。")))  # 待项目开发者确认：只写已废止
        for n in rev_notices:
            lines.append(f"- {n['text']}")
        for x in r["replacements"]:
            lines += ["", f"现行条文：{x['standard_name']}（{x['standard_code']}）第 {x['clause_id']} 条"
                      + ("（部分对应）" if x.get("partial") else "")]
            lines += [x[f] for f in ("verification_warning", "verification_note") if x.get(f)]
            lines.append(x["unavailable_note"] if x.get("unavailable_note") else f"“{x['text']}”")
            if x.get("figures"):  # 11/07：替代条文的附图随替代条文展示
                lines.append("附图：" + "；".join(x["figures"]))
    elif rev_notices and r.get("status") == "找到":
        lines += ["", "【废止提示】", ""]
        for n in rev_notices:
            lines.append(f"- {n['text']}")
    if r["figures"]:
        lines += ["", "附图：" + "；".join(r["figures"])]
    for a in r["related_appendices"]:
        lines += ["", f"{a['note']}" + (f"（附录截图 {len(a['figures'])} 张：{a['figures'][0]} 等）" if a["figures"] else "")]
    if r.get("library_notice"):
        lines += ["", r["library_notice"]]
    return "\n".join(lines)


FALLBACK_SEARCH_NOTICE = "完整回答暂时无法生成，以下是检索到的相关条文原文，未作结论，可稍后重试"


def render_search(r):
    if not r["results"]:
        return "【相关条文】\n\n没有检索到相关条文。" + ("\n\n" + r["library_notice"] if r.get("library_notice") else "")
    lines = ["【相关条文】（只列出检索到的条文原文，不作结论）"]
    for i, x in enumerate(r["results"], 1):
        head = f"{i}. {x['standard_name']}（{x['standard_code']}）第 {x['clause_id']} 条"
        if x.get("tier") == "personal":
            head += "（" + " · ".join(x["tier_labels"]) + "）"
        if x["deprecation"]["deprecated"]:
            head += f"（{x['deprecation']['note']}）"
        lines += ["", head]
        if x.get("verification_note"):
            lines.append(x["verification_note"])
        lines.append(f"“{x['text']}”")
        if x["figures"]:
            lines.append("附图：" + "；".join(x["figures"]))
    if r["filtered"]:
        lines += ["", "另有 " + str(len(r["filtered"])) + " 条已废止的强制性条文未列出：" +
                  "、".join(f"{x['standard_code']} 第 {x['clause_id']} 条" for x in r["filtered"]) + "。"]
    if r.get("library_notice"):
        lines += ["", r["library_notice"]]
    return "\n".join(lines)


CHAT_INTRO_TPL = ("我是建筑规范智能检索助手，可以查询已收录的 {n} 本建筑规范：回答有规范依据的问题（附条文原文与出处）、"
                  "按条文号查原文与有效性、列出相关条文。请直接提出具体问题，例如“住宅公共楼梯梯段净宽最小是多少”"
                  "或“查一下 GB 50096 第 6.3.2 条”。")
CHAT_PROJECT = "后续问题会按这些项目条件检索。请提出具体问题，例如“电梯有什么要求”。"


def chat_intro():
    """规范本数取自规范清单（11/05：新增 D13 后为 13 本），不写死。"""
    from retrieval.library import official_library
    return CHAT_INTRO_TPL.format(n=len(official_library().catalog))


# 图纸窗口里带图上位置的评论走闲聊（调度模型没有调用工具）时的固定回答：由代码给出，不让模型写
CHAT_ANCHOR_PROPOSAL = "已收到你在图上的说明。要让同类房间都按这个类别判定，请点下方卡片记为核对口径。"
CHAT_ANCHOR = "已收到你在图上的说明。评论不会改变检查结论；要按你的判断重新检查，请点\"回到功能格局修改\"。"


def render_chat_anchor(has_proposal):
    """带图上位置的评论走闲聊：本轮附了提议卡片时提示点卡片，否则提示回到功能格局修改。"""
    return CHAT_ANCHOR_PROPOSAL if has_proposal else CHAT_ANCHOR


def render_chat(project_note=""):
    """闲聊或只陈述项目信息：不调用工具，回答由固定模板生成（模型的自由文本只记日志，不展示，避免夹带规范判断）。"""
    return CHAT_PROJECT if project_note else chat_intro()


MODEL_TEXT_FALLBACK = "没有找到对应条文，请核对规范编号与条文号，或换一种问法。"


def filter_model_text(text):
    """工具没有直接结果、需要附上模型说明时（验收整改 10/20）：按句过滤，含数字、条文号或规范性用语的句子丢弃；
    全部被丢弃时用固定模板。原文由调度层写入日志的 model_text。"""
    sents = [x.strip() for x in re.split(r"(?<=[。！？!?；;\n])", text or "")]
    kept = [x for x in sents if x and not LEAD_BAD_RE.search(x)]
    return "".join(kept) or MODEL_TEXT_FALLBACK


def clean_clarification(text):
    """评论里要求不明确时的助手追问：保留 1–2 句含问号的追问，过滤疑似规范条文结论的句子；全部被丢弃时返回空串。"""
    t = (text or "").strip()
    if not t or ("？" not in t and "?" not in t):
        return ""
    bad_reg = re.compile(r"第.{0,6}条|GB|JGJ|DBJ|CJJ|规范规定|强制性|最低要求|最大.*为|最小.*为")
    sents = [x.strip() for x in re.split(r"(?<=[。！？?!\n])", t) if x.strip()]
    kept = [s for s in sents if not bad_reg.search(s)]
    if not kept:
        return ""
    out = "".join(kept[:2])[:160].strip()
    return out if ("？" in out or "?" in out) else ""


def compose(body, lead="", project_note=""):
    # 回答已有"结合你的项目条件"前缀时不再加引导语，避免重复
    lead = "" if body.startswith("结合你的项目条件") else clean_lead(lead)
    parts = [p for p in (project_note, lead, body) if p]
    return "\n\n".join(parts)
