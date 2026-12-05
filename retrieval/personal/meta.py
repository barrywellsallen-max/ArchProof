# -*- coding: utf-8 -*-
"""规范信息识别（封面与前几页）与官方规范清单比对（需求第 4 节）。

编号比较忽略空格、大小写、全半角、连接号写法（- — – －）与年份写法（两位 / 四位）；
年份后的版次说明（"GB 50016-2014（2018 年版）"）不影响识别，清单项"版次年份"中的年份视为同一年版：
  同一规范同一年版   → duplicate      "官方库已收录此规范，将使用已校对版本"，不建索引
  同一规范不同年版   → other_edition  "官方库收录的是 X 年版"，个人库照常可用，引用时标注"非官方收录版本"
  编号在官方清单中为整本废止 → abolished = True  "该规范已整本废止"，引用时附废止提示（可与上两种同时出现）
  其余               → none           时效未知
"""
import re

from retrieval.v2tools import common

PREFIXES = r"GB/T|GBJ|GB|JGJ/T|JGJ|CJJ/T|CJJ|JG/T|JG|CECS|DBJ\d*/T|DBJ\d*|DB\d*/T|DB\d*|T/[A-Z]+"
CODE_RE = re.compile(r"(" + PREFIXES + r")\s*([0-9]+(?:\.[0-9]+)?)\s*[-—–－‐―]\s*([0-9]{2,4})(?![0-9])")
NAME_WORDS = ("规范", "标准", "规程", "导则")
NAME_SKIP = ("中华人民共和国", "国家标准", "行业标准", "发布", "批准", "主编", "公告", "出版", "前言", "目次", "说明", "施行")
DATE_RE = re.compile(r"([12][0-9]{3})\s*[-—年.]\s*([0-9]{1,2})\s*[-—月.]\s*([0-9]{1,2})\s*日?\s*实\s*施")

TEXT_DUPLICATE = "官方库已收录此规范，将使用已校对版本"
TEXT_OTHER_EDITION = "官方库收录的是 {year} 年版"
TEXT_ABOLISHED = "该规范已整本废止"
TEXT_UNKNOWN = "时效未知"
CITE_UNCHECKED = "你上传的文件 · 未经校对 · 时效未知"
CITE_OTHER_EDITION = "非官方收录版本"


def cite_unchecked(uploader=""):
    """引用标签：本人上传沿用 CITE_UNCHECKED；项目共享的他人文件写清上传人用户名。"""
    return f"{uploader} 上传的文件 · 未经校对 · 时效未知" if uploader else CITE_UNCHECKED


def _flat(s):
    return (s or "").translate(common.WIDTH).upper()


def parse_code(s):
    """编号文字 → (前缀, 顺序号, 四位年份)；识别不出返回 None。"""
    m = CODE_RE.search(_flat(s).replace("／", "/"))
    if not m:
        return None
    prefix, num, year = m.group(1), m.group(2), m.group(3)
    if len(year) == 2:
        year = ("19" if int(year) >= 50 else "20") + year
    elif len(year) == 3:
        return None
    return prefix, num, year


def format_code(parts):
    return f"{parts[0]} {parts[1]}-{parts[2]}" if parts else ""


def identify(pages):
    """pages：[{"page", "lines"}]（前几页）。返回预填信息 {"name", "code", "implement_date"}，识别不出的为空字符串。"""
    code, name, date, code_at = "", "", "", None
    flat = [(p["page"], k, t) for p in pages for k, t in enumerate(p["lines"])]
    for i, (_, _, t) in enumerate(flat):
        parts = parse_code(t)
        if parts:
            code, code_at = format_code(parts), i
            break
    cands = []
    for i, (_, _, t) in enumerate(flat):
        s = re.sub(r"\s+", "", t)
        if (any(w in s for w in NAME_WORDS) and not any(w in s for w in NAME_SKIP) and 4 <= len(s) <= 40
                and re.fullmatch(r"[一-鿿、，（）()《》·\-—]+", s)):
            cands.append((abs(i - code_at) if code_at is not None else i, i, s))
    if cands:
        name = min(cands)[2]
    for _, _, t in flat:
        m = DATE_RE.search(re.sub(r"\s+", "", _flat(t)))
        if m:
            date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
            break
    return {"name": name, "code": code, "implement_date": date}


def relation(code, catalog=None):
    """与官方规范清单比对。返回字段见模块说明；messages 为上传后要显示的提示（按顺序）。"""
    if catalog is None:
        from retrieval.library import official_library
        catalog = official_library().catalog
    parts = parse_code(code)
    out = {"kind": "none", "abolished": False, "official": None, "status_text": TEXT_UNKNOWN, "messages": [],
           "citation_tags": [CITE_UNCHECKED]}
    if not parts:
        out["code_recognized"] = False
        return out
    out["code_recognized"] = True
    same = [s for s in catalog if (parse_code(s["规范编号"]) or ())[:2] == parts[:2]]
    if not same:
        return out
    # 清单项的"版次年份"（11/05，D13）：GB 50016-2014（2018年版）也常写作 GB 50016-2018，按同一年版处理
    exact = next((s for s in same if parse_code(s["规范编号"]) == parts or parts[2] in s.get("版次年份", [])), None)
    off = exact or same[0]
    out["official"] = {"code": off["规范编号"], "name": off["规范名称"], "year": parse_code(off["规范编号"])[2],
                       "status": off["状态"], "searchable": bool(off["是否参与问答检索"])}
    if exact:
        out["kind"] = "duplicate"
        out["messages"].append(TEXT_DUPLICATE)
    else:
        out["kind"] = "other_edition"
        out["messages"].append(TEXT_OTHER_EDITION.format(year=out["official"]["year"]))
        out["citation_tags"].append(CITE_OTHER_EDITION)
    whole = [s for s in same if s["状态"] == "已废止" and (s.get("废止信息") or {}).get("范围") == "整本"]
    if whole:
        out["abolished"] = True
        out["abolish_info"] = whole[0].get("废止信息")
        out["status_text"] = TEXT_ABOLISHED
        out["messages"].append(TEXT_ABOLISHED)
    return out


def record_status(rel):
    """写入记录"源文件状态"字段的文字（个人库不从记忆补充时效，只用官方清单能判断的部分）。"""
    if rel.get("abolished"):
        return "已整本废止（据官方规范清单）"
    if rel.get("kind") == "other_edition":
        return f"时效未知；非官方收录版本（官方库收录的是 {rel['official']['year']} 年版）"
    return "时效未知"
