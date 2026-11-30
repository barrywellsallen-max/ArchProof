# -*- coding: utf-8 -*-
"""切分章节与条文、排除条文说明、生成记录、质量检查。

切分直接用 new_docs.segment（校对库 v2 加工 D11、D12 的同一函数）：正文从"1 总则"（其后紧跟 1.0.1）开始，
遇到"条文说明"或第二个"中华人民共和国国家标准"（条文说明封面）结束，条文号形如 4.2.1、附录 A.0.1。
找不到"1 总则"时（目录页缺失、OCR 把章名识别错等）退回：从第一条条文号所在行开始，并补一个"章名未识别"的章标题。
记录格式与官方校对库相同，另加"来源 = 个人""所有者 = 用户编号""文件id"三个字段。
"""
import re
from collections import Counter

from retrieval.v2tools import new_docs

from . import meta as M

SOURCE = "个人"
STATUS_SOURCE = "用户上传，未经校对"
MANDATORY = "用户上传文件，未认定强制性"


def _end_of_body(lines, start):
    """条文说明的起点（与 new_docs.segment 的结束条件相同）；没有时返回 None。"""
    for k in range(start, len(lines)):
        t = lines[k][2]
        if t.replace(" ", "") == "条文说明" or (t.startswith("中华人民共和国国家标准") and k > start):
            return k
    return None


def _start(lines):
    for k, (_, _, t) in enumerate(lines):
        if re.fullmatch(r"1\s*总\s*则", t):
            nxt = next((x[2] for x in lines[k + 1:k + 4] if x[2]), "")
            if nxt.startswith("1.0.1"):
                return k
    return None


ROMAN_LETTER = str.maketrans({"Ⅰ": "I", "Ⅴ": "V", "Ⅹ": "X", "Ｉ": "I", "Ｖ": "V", "Ｘ": "X"})
_ID_AT_START = re.compile(r"^\s*([0-9０-９]{1,2}|[A-ZＡ-ＺⅠⅤⅩ])\s*[.．。]\s*([0-9０-９]{1,2})\s*[.．。]\s*([0-9０-９]{1,3})(?![0-9０-９])")
_APPX_AT_START = re.compile(r"^(\s*附\s*录\s*)([A-ZＡ-ＺⅠⅤⅩ])(?![A-Za-z])")


def _fw(s):
    return s.translate(new_docs.FULLDIGIT).translate({0xFF21 + i: 0x41 + i for i in range(26)})


def norm_ids(t):
    """只在条文号与附录编号的位置统一写法（11/06）：罗马数字"Ⅰ"→"I"、全角字母与数字→半角、"4. 2. 4""4．2．4"→"4.2.4"。
    正文中的"Ⅰ类""Ⅱ级"等不动。"""
    m = _ID_AT_START.match(t)
    if m:
        a, b, c = (_fw(x).translate(ROMAN_LETTER) for x in m.groups())
        return f"{a}.{b}.{c}" + t[m.end():]
    m = _APPX_AT_START.match(t)
    if m:
        return "附录 " + _fw(m.group(2)).translate(ROMAN_LETTER) + t[m.end():]
    return t


HEAD_RE = re.compile(r"([0-9]+)\s*([一-鿿（）、\s]{2,20})")
SECTION_RE = re.compile(r"([0-9]+)\.([0-9]+)\s*([一-鿿（）()、，\s]{2,30})")
_CONT_BAD = re.compile(r"[。；;：:，,]|^\s*([0-9A-Z]\s*[.．]|表|图|注|式|\(|（)")


def _next_text(lines, k, n=3):
    return [x[2] for x in lines[k + 1:k + 1 + n] if x[2]]


def _confirmed_chapter(lines, k, num, toc_chapters):
    """章号跳跃时的确认：目次中有这一章且标题一致，或其后紧跟本章第一节 / 第一条。"""
    title = re.sub(r"\s+", "", HEAD_RE.fullmatch(lines[k][2]).group(2))
    if toc_chapters.get(str(num)) and re.sub(r"\s+", "", toc_chapters[str(num)]) == title:
        return True
    nxt = _next_text(lines, k, 2)
    return bool(nxt) and bool(re.match(rf"{num}\.(1\s*[一-鿿]|0\.1(?![0-9])|1\.1(?![0-9]))", nxt[0]))


def _appendix_title_cont(lines, k, letter, toc_appendix):
    """附录章名折行：下一行可以并入章名时返回该行文字，否则 None。下一行不得是条文号、表 / 图 / 式 / 注、节标题，
    不得含句读，且不超过 20 字；有目次时并入后须与目次中该附录的章名一致（或仍是其前缀）。"""
    if k + 1 >= len(lines):
        return None
    nxt = lines[k + 1][2].strip()
    if not nxt or len(nxt) > 20 or _CONT_BAD.search(nxt) or new_docs.CLAUSE_RE.match(nxt) \
            or new_docs.APPENDIX_HEAD_RE.match(nxt) or not re.fullmatch(r"[一-鿿（）()、\s]+", nxt):
        return None
    head = re.sub(r"^附录\s*[A-Z]\s*", "", lines[k][2]).replace(" ", "")
    want = re.sub(r"\s+", "", toc_appendix.get(letter, ""))
    if want:
        return nxt if want.startswith(head + nxt.replace(" ", "")) and want != head else None
    return nxt if len(head) >= 6 else None


def _segment(lines, doc_id, toc=None):
    """new_docs.segment 的个人库版（官方路径不变）。差异（11/06）：
    - 章号可以跳跃（OCR 漏了一整章时，后面各章仍能认出），但须经确认（目次一致或其后紧跟本章第一节 / 第一条）；
    - 进入附录后不再把数字开头的短行当作章标题（附录表格中"3 热绝缘材料"之类）；
    - 节号可以跳跃，但须其后紧跟本节第一条；
    - 附录章名折行时并入下一行（_appendix_title_cont）；
    - 条文号与附录编号的写法先经 norm_ids 统一。"""
    toc = toc or {}
    toc_ch, toc_ap = toc.get("chapters", {}), toc.get("appendices", {})
    start = None
    for k, (_, _, t) in enumerate(lines):
        if re.fullmatch(r"1\s*总\s*则", t):
            nxt = next((x[2] for x in lines[k + 1:k + 4] if x[2]), "")
            if nxt.startswith("1.0.1"):
                start = k
                break
    if start is None:
        raise ValueError(f"{doc_id}：未找到正文起点")
    recs = []
    cur = None
    chapter, section = 0, None
    mode = "body"
    appendix = None
    skip = set()
    for k in range(start, len(lines)):
        page, ln, t = lines[k]
        if k in skip:
            continue
        if t.replace(" ", "") in ("条文说明",) or (t.startswith("中华人民共和国国家标准") and k > start):
            break
        compact = t.replace(" ", "")
        if any(compact.startswith(x) for x in new_docs.BACK_MATTER) and len(compact) <= 10:
            mode = "back"
            cur = {"type": "附录或文后资料", "id": f"APPENDIX.P{page:03d}", "pages": [page], "lines": [t]}
            recs.append(cur)
            continue
        if mode == "back":
            if cur["pages"][-1] != page:
                cur = {"type": "附录或文后资料", "id": f"APPENDIX.P{page:03d}", "pages": [page], "lines": []}
                recs.append(cur)
            cur["lines"].append(t)
            continue
        m = new_docs.CLAUSE_RE.match(t)
        if m:
            cid = m.group(1)
            ctype = "附录条文" if cid[0].isalpha() else "规范条文"
            head = cid.split(".")[0]
            # 章 / 附录标题没有识别出来（OCR 漏识别）而条文在：补一个章节标题，否则条文会挂到上一章下
            if ctype == "规范条文" and mode == "body" and int(head) > chapter:
                title = toc_ch.get(head)
                recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}H", "pages": [page],
                             "lines": [f"{head} {title}（章名取自目次）" if title else f"{head} 章名未识别"], "synthetic": True})
                chapter, section = int(head), 0
            elif ctype == "附录条文" and head != appendix:
                title = toc_ap.get(head)
                recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}H", "pages": [page],
                             "lines": [f"附录 {head} {title}（章名取自目次）" if title else f"附录 {head} 章名未识别"],
                             "synthetic": True})
                mode, appendix = "appendix", head
            cur = {"type": ctype, "id": "C." + cid, "cid": cid, "pages": [page], "lines": [t]}
            recs.append(cur)
            continue
        hm = HEAD_RE.fullmatch(t)
        sm = SECTION_RE.fullmatch(t)
        am = new_docs.APPENDIX_HEAD_RE.match(t)
        if hm and mode == "body" and (int(hm.group(1)) == chapter + 1 or
                                      (int(hm.group(1)) > chapter + 1 and _confirmed_chapter(lines, k, int(hm.group(1)), toc_ch))):
            chapter, section = int(hm.group(1)), 0
            cur = None
            recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": [t]})
            continue
        if sm and mode == "body" and int(sm.group(1)) == chapter and section is not None and (
                int(sm.group(2)) == section + 1 or
                (int(sm.group(2)) > section + 1 and _next_text(lines, k, 1)[:1]
                 and _next_text(lines, k, 1)[0].startswith(f"{chapter}.{int(sm.group(2))}.1"))):
            section = int(sm.group(2))
            cur = None
            recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": [t]})
            continue
        if am and re.match(r"附录\s*([A-Z])", t).group(1) == appendix:
            am = None                   # 同一附录的标题再次出现（扫描件重复页）：不再新建章节标题，按正文处理
        if am:
            mode = "appendix"
            cur = None
            head = [t]
            appendix = re.match(r"附录\s*([A-Z])", t).group(1)
            cont = _appendix_title_cont(lines, k, appendix, toc_ap)
            if cont:
                head[0] = t.rstrip() + cont.strip()
                skip.add(k + 1)
            recs.append({"type": "章节标题", "id": f"HEADING.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": head})
            continue
        if cur is None:
            cur = {"type": "其他正文", "id": f"TEXT.{doc_id}_{page:03d}_L{ln:03d}", "pages": [page], "lines": []}
            recs.append(cur)
        if page not in cur["pages"]:
            cur["pages"].append(page)
        cur["lines"].append(t)
    return recs


def segment(lines, prefix, toc=None):
    """返回 (切分记录列表, 说明 dict)。说明：start_page、fallback、excluded_pages（条文说明所在页）。
    toc：目次解析结果（toc.parse），用于确认跳跃的章号与折行的附录章名；可省略。"""
    lines = [(p, ln, norm_ids(t)) for p, ln, t in lines]
    note = {"fallback": False, "start_page": None, "excluded_pages": []}
    start = _start(lines)
    if start is None:
        first = next((k for k, (_, _, t) in enumerate(lines) if new_docs.CLAUSE_RE.match(t)), None)
        if first is None:
            return [], {**note, "error": "没有识别出条文（未找到形如 1.0.1、4.2.1 的条文号）"}
        chap = re.match(r"([0-9]+|[A-Z])", lines[first][2]).group(1)
        if not chap.isdigit() or int(chap) > 2:
            return [], {**note, "error": f"没有识别出正文起点（第一条条文 {lines[first][2][:12]} 之前没有章标题）"}
        page = lines[first][0]
        # new_docs.segment 的起点条件：一行"1 总则"、其后紧跟 1.0.1；补两行占位，切分后去掉
        lines = [(page, 0, "1 总则"), (page, 0, "1.0.1")] + ([(page, 0, f"{chap} 章名未识别")] if chap == "2" else []) \
            + list(lines[first:])
        note["fallback"] = True
        start = 0
    end = _end_of_body(lines, start)
    if end is not None:
        note["excluded_pages"] = sorted({p for p, _, _ in lines[end:]})
        note["end_page"] = lines[end][0]          # 其后没有识别出文字的页（OCR 空结果）也属条文说明
    note["start_page"] = lines[start][0]
    recs = _segment(lines, prefix, toc)
    if note["fallback"]:
        recs = recs[2:]          # 去掉占位的"1 总则"与"1.0.1"
        if recs and recs[0]["type"] != "章节标题":
            # 第一章的条文前没有章标题：补一个，否则 build_kb 无法确定条文的层级
            recs.insert(0, {"type": "章节标题", "id": f"HEADING.{prefix}_{recs[0]['pages'][0]:03d}_L000",
                            "pages": recs[0]["pages"][:1], "lines": ["1 章名未识别"]})
    return recs, note


def _layout(r, body):
    """与 new_docs.build_record 相同的版面判断：引用本条自身表格、含表题行、含表格分隔符或计算公式 → 需结合原页。"""
    own_table = r.get("cid") and re.search(r"表\s*" + r"\s*\.\s*".join(r["cid"].split(".")), body)
    if (own_table or any(new_docs.TABLE_CAPTION_RE.match(x) for x in r["lines"]) or " | " in body
            or re.search(r"[=＝]\s*[^，。；]{0,20}[×/÷]", body)):
        return "需结合原页"
    return "普通文字"


def build_record(prefix, r, info, owner, doc_id, ocr_pages):
    """切分记录 → 校对库记录（字段顺序与官方一致，另加 来源 / 所有者 / 文件id）。info：{"name","code","implement_date","status"}。"""
    body = "\n".join(r["lines"]).strip()
    body = re.sub(r"(?<=[0-9])[ \t]*[．.][ \t]*(\n?)[ \t]*(?=[0-9])", r".\1", body)
    if set(r["pages"]) & ocr_pages:   # OCR 输出的半角标点统一为全角（与 new_docs 处理 D11 相同）；比例"1:20"中的冒号保留
        body = body.replace(",", "，").replace(";", "；").replace("?", "？").replace("!", "！")
        body = re.sub(r"(?<![0-9]):|:(?![0-9])", "：", body)
        body = re.sub(r"\((?=[^()]*[一-鿿])([^()]*)\)", r"（\1）", body)
    body = re.sub(r"(?<=[一-鿿，。；：、（）“”])[ \t　]+|[ \t　]+(?=[一-鿿，。；：、（）“”])", "", body)
    return {"记录ID": f"{prefix}.{r['id']}", "规范名称": info["name"] or "未识别名称", "规范编号": info["code"] or "编号未识别",
            "资料类型": r["type"], "条文号": r.get("cid", "无"), "PDF文件页码": ",".join(map(str, r["pages"])), "分段": "1/1",
            "文字差异待复核": "未核对", "表格或公式版面": _layout(r, body), "源文件状态": info["status"],
            "状态来源": STATUS_SOURCE, "实施日期": info["implement_date"] or "未识别", "强制性标注": MANDATORY,
            "替代条文": "无", "附图": "无", "来源": SOURCE, "所有者": owner, "文件id": doc_id, "原文文字": body}


def build_records(segs, prefix, info, owner, doc_id, ocr_pages):
    """返回有序 {记录ID: 记录}。记录 ID 重复（OCR 把条文号识别错导致两条同号）时后者加 .DUPn，并在质量检查中列出。"""
    out = {}
    for s in segs:
        rec = build_record(prefix, s, info, owner, doc_id, ocr_pages)
        rid, n = rec["记录ID"], 1
        while rec["记录ID"] in out:
            n += 1
            rec["记录ID"] = f"{rid}.DUP{n}"
        out[rec["记录ID"]] = rec
    return out


def apply_info(records, info):
    """用户修改规范信息后改写各记录的头部字段。"""
    for r in records.values():
        r["规范名称"] = info["name"] or "未识别名称"
        r["规范编号"] = info["code"] or "编号未识别"
        r["实施日期"] = info["implement_date"] or "未识别"
        r["源文件状态"] = info["status"]
    return records


def _cid_key(cid):
    parts = cid.split(".")
    return parts[0], parts[1], int(parts[2]) if parts[2].isdigit() else None


def _between(prev, cur):
    """同一节内 prev 与 cur 之间缺的条数说明。"""
    n = cur[2] - prev[2] - 1
    return f"{'.'.join(map(str, prev))} 之后直接是 {'.'.join(map(str, cur))}，中间 {n} 条可能漏识别" if n > 0 else \
        f"{'.'.join(map(str, prev))} 之后是 {'.'.join(map(str, cur))}，条文号顺序不对，可能识别错误"


def excluded_pages(pages, note):
    """条文说明所在页：切分判定的起点页及其后所有页（含没有识别出文字的页）。"""
    ex = set(note.get("excluded_pages") or [])
    end = note.get("end_page")
    if end:
        ex |= {p["page"] for p in pages if p["page"] >= end}
    return ex


def quality(pages, records, note, min_chars=30, garbled_max=0.1):
    """疑似识别异常的页（说明用用户看得懂的话）：识别失败、文字过少、乱码比例高、条文号断档（同一节内、跨节、跨章）或重复。
    返回 {"suspect_pages": [{"page", "reasons", "kinds"}], "counts": {...}, "ocr_fix": {...}}。
    kinds：页面问题（ocr_failed / few / garbled，可单页重新识别）与条文问题（gap / dup）。"""
    excluded = excluded_pages(pages, note)
    start = note.get("start_page") or 1
    issues, kinds = {}, {}

    def add(page, text, kind):
        issues.setdefault(page, [])
        kinds.setdefault(page, [])
        if text not in issues[page]:
            issues[page].append(text)
        if kind not in kinds[page]:
            kinds[page].append(kind)
    for p in pages:
        chk = p.get("check") or {}
        if chk.get("status") == "failed":
            # 识别失败的页：正文范围以外（封面、目次、条文说明）的不列入，但计入统计
            if p["page"] >= start and p["page"] not in excluded:
                add(p["page"], chk.get("reason") or "这一页识别失败", "ocr_failed")
            continue
        if p["source"] == "blank" or p["page"] in excluded or p["page"] < start:
            continue
        if p["chars"] < min_chars:
            add(p["page"], "这一页没有识别出文字" if p["chars"] == 0 else f"这一页文字很少（{p['chars']} 字），可能漏识别", "few")
        if p["garbled"] > garbled_max:
            add(p["page"], f"这一页有较多乱码（约 {round(p['garbled'] * 100)}%）", "garbled")
    prev = None
    seen = Counter()
    chapters_with_clauses = set()
    for r in records.values():
        if r["资料类型"] not in ("规范条文", "附录条文"):
            continue
        cid = r["条文号"]
        page = int(r["PDF文件页码"].split(",")[0])
        seen[cid] += 1
        if seen[cid] == 2:
            add(page, f"条文号 {cid} 出现了两次，可能是识别错误", "dup")
        try:
            cur = _cid_key(cid)
        except IndexError:
            continue
        if cur[0].isdigit():
            chapters_with_clauses.add(int(cur[0]))
        if prev and cur[2] is not None and prev[2] is not None:
            same_kind = prev[0].isdigit() == cur[0].isdigit()
            if cur[:2] == prev[:2]:
                if cur[2] != prev[2] + 1 and seen[cid] == 1:
                    add(page, _between(prev, cur), "gap")
            elif same_kind and cur[0].isdigit() and int(cur[0]) > int(prev[0]) + 1:
                miss = list(range(int(prev[0]) + 1, int(cur[0])))
                add(page, f"第 {prev[0]} 章之后直接是第 {cur[0]} 章，第 {'、'.join(map(str, miss))} 章可能整章漏识别", "gap")
            elif cur[0] == prev[0] and cur[1].isdigit() and prev[1].isdigit() and int(cur[1]) > int(prev[1]) + 1 \
                    and not (prev[1] == "0" or cur[1] == "0"):
                miss = [f"{cur[0]}.{s}" for s in range(int(prev[1]) + 1, int(cur[1]))]
                add(page, f"{prev[0]}.{prev[1]} 节之后直接是 {cur[0]}.{cur[1]} 节，{'、'.join(miss)} 节可能漏识别", "gap")
            if cur[:2] != prev[:2] and cur[2] != 1:
                add(page, f"{cur[0]}.{cur[1]} 节从 {cid} 开始，{cur[0]}.{cur[1]}.1–{cur[0]}.{cur[1]}.{cur[2] - 1} 可能漏识别"
                    if cur[2] > 2 else f"{cur[0]}.{cur[1]} 节从 {cid} 开始，{cur[0]}.{cur[1]}.1 可能漏识别", "gap")
        elif prev is None and cur[2] not in (None, 1):
            add(page, f"第一条条文是 {cid}，前面的条文可能漏识别", "gap")
        prev = cur
    # 识别出了章标题、却没有任何条文的章（数字章；附录可以只有表格）
    for r in records.values():
        if r["资料类型"] != "章节标题":
            continue
        m = re.fullmatch(r"([0-9]+)\s*([一-鿿].*)", r["原文文字"].strip().splitlines()[0])
        if m and int(m.group(1)) not in chapters_with_clauses:
            add(int(r["PDF文件页码"].split(",")[0]), f"第 {m.group(1)} 章没有识别出条文", "gap")
    clause_n = sum(1 for r in records.values() if r["资料类型"] in ("规范条文", "附录条文"))
    fix = Counter((p.get("check") or {}).get("status") for p in pages if p["source"] == "ocr")
    return {"suspect_pages": [{"page": p, "reasons": issues[p], "kinds": kinds[p]} for p in sorted(issues)],
            "counts": {"clauses": clause_n, "records": len(records),
                       "with_figures": sum(1 for r in records.values() if r["附图"] != "无"),
                       "pages_text": sum(1 for p in pages if p["source"] == "text"),
                       "pages_ocr": sum(1 for p in pages if p["source"] == "ocr"),
                       "pages_blank": sum(1 for p in pages if p["source"] == "blank"),
                       "pages_ocr_failed": fix.get("failed", 0), "pages_ocr_fixed": fix.get("fixed", 0),
                       "excluded_pages": sorted(excluded)}}


def info_for(meta_info, rel):
    return {"name": meta_info.get("name", ""), "code": meta_info.get("code", ""),
            "implement_date": meta_info.get("implement_date", ""), "status": M.record_status(rel)}
