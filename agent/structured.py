# -*- coding: utf-8 -*-
"""把 regulation_qa 的回答正文（由代码按固定模板生成）拆成结构化字段，供前端按字段渲染（第 5 步）。

只拆分、不改写：要点原文、引用编号、待验证说明、尚无法确认的条目都原样取自正文。
接口返回的 answer 纯文本保持不变，structured 是它的结构化副本。

正文模板（见 retrieval/qa/summary.py、pipeline.py、agent/render.py）：
  [结合你的项目条件（…）检索]
  【简要回答】 N. 要点 [c1] [c2]（所引[c1]为已废止的原强制性条文，见废止提示）（待验证：…）  /  另有 N 条相关规定……
  【尚无法确认】 当前 Evidence 尚不足以确认：- …  /  以下要点或依据未通过校对：…  /  当前 Evidence 仅支持以上部分要点……
  【废止提示】【规范依据】（这两段的结构化数据在 deprecation_notices、citations 中，这里不拆）
  【回答】【校对说明】（没有可输出的要点、追问、超时等）
"""
import re

from retrieval.qa.summary import is_personal_note

HEADER_RE = re.compile(r"^【([^】]+)】\s*$")
ITEM_RE = re.compile(r"^(?P<n>\d+)[.、．]\s*(?P<text>.*?)\s*(?P<tags>(?:\[c\d+\]\s*)+)(?P<tail>(?:（[^（）]*）\s*)*)$", re.S)
CITE_RE = re.compile(r"\[(c\d+)\]")
GROUP_RE = re.compile(r"（([^（）]*)）")
FOLD_RE = re.compile(r"^另有\s*(\d+)\s*条相关规定")
PREFIX_RE = re.compile(r"^结合你的项目条件（(.*?)）检索\s*$")
MISSING_HEAD = "当前 Evidence 尚不足以确认"
FAILED_HEAD = "以下要点或依据未通过校对"
LIMITED_HEAD = "当前 Evidence 仅支持以上部分要点"


def _sections(text):
    """按【标题】切分，返回 (标题前的文字, [(标题, 内容)])。"""
    pre, secs, cur = [], [], None
    for line in (text or "").splitlines():
        m = HEADER_RE.match(line.strip())
        if m:
            cur = [m.group(1), []]
            secs.append(cur)
        elif cur is None:
            pre.append(line)
        else:
            cur[1].append(line)
    return "\n".join(pre).strip(), [(n, "\n".join(ls).strip()) for n, ls in secs]


def parse_item(chunk):
    """personal_note（个人规范库，10/28）：要点只依据用户上传的文件时，summary 在末尾加的提示（PERSONAL_NOTE），单独成字段。"""
    m = ITEM_RE.match(chunk.strip())
    if not m:
        return {"text": chunk.strip(), "cites": [], "abolished_cites": [], "pending": [], "personal_note": ""}
    abolished, pending, personal = [], [], ""
    for g in GROUP_RE.findall(m.group("tail")):
        if g.startswith("所引"):
            abolished += CITE_RE.findall(g)
        elif is_personal_note(g):
            personal = g
        else:
            pending += [p.strip() for p in g.split("；") if p.strip()]
    return {"text": m.group("text").strip(), "cites": CITE_RE.findall(m.group("tags")),
            "abolished_cites": abolished, "pending": pending, "personal_note": personal}


def _items(content):
    """简要回答段：编号要点 + 折叠提示行。"""
    items, folded_count = [], 0
    for chunk in re.split(r"\n\s*\n", content):
        chunk = chunk.strip()
        if not chunk:
            continue
        f = FOLD_RE.match(chunk)
        if f:
            folded_count = int(f.group(1))
            continue
        m = re.match(r"^(\d+)[.、．]\s", chunk)
        it = parse_item(chunk)
        it["no"] = int(m.group(1)) if m else len(items) + 1
        items.append(it)
    return items, folded_count


def _unconfirmed(content):
    out = {"missing": [], "failed": [], "limited_note": False}
    for chunk in re.split(r"\n\s*\n", content):
        lines = [x.strip() for x in chunk.strip().splitlines() if x.strip()]
        if not lines:
            continue
        if lines[0].startswith(MISSING_HEAD):
            out["missing"] += [re.sub(r"^[-•·*]\s*", "", x) for x in lines[1:]]
        elif lines[0].startswith(FAILED_HEAD):
            out["failed"] += lines[1:]
        elif lines[0].startswith(LIMITED_HEAD):
            out["limited_note"] = True
        else:
            out["missing"] += [re.sub(r"^[-•·*]\s*", "", x) for x in lines]
    return out


def parse_qa(body):
    """回答正文 → 结构化字段。"""
    pre, secs = _sections(body)
    out = {"kind": "qa", "prefix": "", "points": [], "folded_count": 0, "plain": "",
           "unconfirmed": {"missing": [], "failed": [], "limited_note": False}, "reasons": []}
    m = PREFIX_RE.match(pre.strip()) if pre else None
    if m:
        out["prefix"] = m.group(1)
    elif pre:
        out["plain"] = pre
    for name, content in secs:
        if name == "简要回答":
            out["points"], out["folded_count"] = _items(content)
        elif name == "尚无法确认":
            u = _unconfirmed(content)
            for k in ("missing", "failed"):
                out["unconfirmed"][k] += u[k]
            out["unconfirmed"]["limited_note"] = out["unconfirmed"]["limited_note"] or u["limited_note"]
        elif name == "校对说明":
            out["reasons"] = [x.strip() for x in content.splitlines() if x.strip()]
        elif name == "回答":
            out["plain"] = content
    return out


def build_qa(body, result):
    """result：regulation_qa 的返回。status == error（超时、内部错误）时标记 error，前端提示重试。"""
    out = parse_qa(body)
    out["error"] = result.get("status") == "error"
    return out
