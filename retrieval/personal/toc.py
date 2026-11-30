# -*- coding: utf-8 -*-
"""目次核对（11/06）：识别目次页（"目次""目录"），解析章、节、附录与页码，与切分出的章节、条文比对，
"目次中有、正文没有"的章、节、附录列为疑似识别不完整，并按目次页码与 PDF 页码的偏移估计大概在哪一页。

- 目次只取前 MAX_TOC_PAGE 页中的中文目次（英文 Contents 页不解析）；没有目次页的文件跳过核对（has_toc = False）；
- 目次页码 → PDF 页码：用已在正文找到的章节（标题或第一条条文所在页）求偏移，缺失项用前面最近一个已找到项的偏移
  （扫描件中途有重复页、插页时偏移会变）；
- 只比对，不补写：章名、条文的文字一律以正文识别结果为准；正文缺章名而条文在时，切分补的章节标题注明"取自目次"。
"""
import re
from collections import Counter

from retrieval.v2tools import store

from .clauses import norm_ids

MAX_TOC_PAGE = 15
TOC_TITLE_RE = re.compile(r"^(目\s*次|目\s*录)$")
_LEADER = r"[\s…．·.\-—_⋯]*"
ENTRY_RE = re.compile(r"^(附录\s*[A-Z]|[0-9]{1,2}(?:\.[0-9]{1,2})?)\s*([^…．·.⋯]*?[一-鿿）)A-Za-z])" + _LEADER + r"[(（]?([0-9]{1,3})[)）]?$")
NOPAGE_RE = re.compile(r"^(附录\s*[A-Z]|[0-9]{1,2}(?:\.[0-9]{1,2})?)\s*([一-鿿（）()、，\s]{2,40})" + _LEADER + "$")


def _flat(s):
    return re.sub(r"\s+", "", s or "")


def find_pages(pages):
    """目次所在页：以"目次 / 目录"开头的页及其后连续的、多数行带页码的页。"""
    out = []
    for p in pages:
        if p["page"] > MAX_TOC_PAGE:
            break
        head = [_flat(t) for t in p["lines"][:3]]
        if not out and any(TOC_TITLE_RE.match(h) for h in head):
            out.append(p["page"])
        elif out and p["page"] == out[-1] + 1:
            n = sum(1 for t in p["lines"] if ENTRY_RE.match(norm_ids(t.strip())))
            if p["lines"] and n >= max(3, len(p["lines"]) // 2) and not re.search(r"[A-Za-z]{4}", p["lines"][0]):
                out.append(p["page"])
            else:
                break
    return out


def parse(pages):
    """返回 {"pages", "entries": [{"kind": 章 / 节 / 附录, "id", "title", "page"}], "chapters": {id: title}, "appendices": {字母: title}}；
    没有目次时 pages 为空。"""
    tp = find_pages(pages)
    entries, carry = [], ""
    for p in pages:
        if p["page"] not in tp:
            continue
        for t in p["lines"]:
            t = norm_ids(t.strip())
            if TOC_TITLE_RE.match(_flat(t)):
                continue
            if carry:
                t, carry = carry + t, ""
            m = ENTRY_RE.match(t)
            if not m:
                if NOPAGE_RE.match(t):          # 标题折行：页码在下一行（去掉行尾的引导点再接下一行）
                    carry = re.sub(_LEADER + "$", "", t)
                continue
            num, title, page = m.group(1).replace(" ", ""), m.group(2).strip(), int(m.group(3))
            if num.startswith("附录"):
                entries.append({"kind": "附录", "id": num[2:], "title": title, "page": page})
            elif "." in num:
                entries.append({"kind": "节", "id": num, "title": title, "page": page})
            else:
                entries.append({"kind": "章", "id": num, "title": title, "page": page})
    return {"pages": tp, "entries": entries,
            "chapters": {e["id"]: e["title"] for e in entries if e["kind"] == "章"},
            "appendices": {e["id"]: e["title"] for e in entries if e["kind"] == "附录"}}


def _label(kind, id_):
    return {"章": f"第 {id_} 章", "节": f"{id_} 节", "附录": f"附录 {id_}"}[kind]


def check(toc, records):
    """目次与切分结果比对。返回 {"has_toc", "toc_pages", "entries", "missing": [...], "title_mismatch": [...],
    "per_chapter": [{"id", "title", "clauses", "in_body"}], "incomplete": [给用户看的缺章 / 缺附录], "offsets"}。"""
    if not toc or not toc.get("entries"):
        return {"has_toc": False, "toc_pages": [], "entries": 0, "missing": [], "title_mismatch": [], "per_chapter": [],
                "incomplete": []}
    heads = {}                                   # 编号 → (标题, PDF 页, 是否切分补的)
    for rid, level, num, title in store.headings(records):
        r = records[rid]
        page = int(r["PDF文件页码"].split(",")[0])
        key = num.replace("附录", "")
        heads.setdefault(key, (title, page, "取自目次" in title or "章名未识别" in title))
    first_clause = {}                            # 章 / 节 / 附录编号 → 第一条条文所在页
    clause_n = Counter()
    for r in records.values():
        if r["资料类型"] not in ("规范条文", "附录条文"):
            continue
        cid, page = r["条文号"], int(r["PDF文件页码"].split(",")[0])
        a, b = cid.split(".")[:2]
        for key in (a, f"{a}.{b}"):
            first_clause.setdefault(key, page)
            clause_n[key] += 1
    found = {}
    for e in toc["entries"]:
        k = e["id"]
        if k in heads and not heads[k][2]:
            found[k] = heads[k][1]
        elif k in first_clause:
            found[k] = first_clause[k]
    offsets = [(e["page"], found[e["id"]] - e["page"]) for e in toc["entries"] if e["id"] in found]
    default = Counter(o for _, o in offsets).most_common(1)[0][0] if offsets else None

    def estimate(book):
        prev = [o for b, o in offsets if b <= book]
        o = prev[-1] if prev else default
        return book + o if o is not None else None
    missing, mismatch, incomplete = [], [], []
    for e in toc["entries"]:
        k, kind = e["id"], e["kind"]
        label = _label(kind, k)
        if k in found:
            if k in heads and heads[k][2]:
                mismatch.append({"kind": kind, "id": k, "title": e["title"], "body_title": "",
                                 "text": f"{label}的标题在正文中没有识别出来（条文已识别，标题取自目次）"})
            elif k not in heads:
                mismatch.append({"kind": kind, "id": k, "title": e["title"], "body_title": "",
                                 "text": f"{label}的标题在正文中没有识别出来（条文已识别）"})
            elif _flat(heads[k][0]) != _flat(e["title"]) and _flat(e["title"]).startswith(_flat(heads[k][0])):
                mismatch.append({"kind": kind, "id": k, "title": e["title"], "body_title": heads[k][0],
                                 "text": f"{label}的标题可能不完整：正文识别为“{heads[k][0]}”，目次为“{e['title']}”"})
            continue
        if kind == "节" and k.split(".")[0] not in found:
            continue                              # 整章缺失时不再逐节列出
        page = estimate(e["page"])
        where = f"，大约在第 {page} 页" if page else ""
        text = f"目次有{' ' if label[0].isdigit() else ''}{label}（{e['title']}），正文未识别{where}"
        missing.append({"kind": kind, "id": k, "title": e["title"], "toc_page": e["page"], "page_est": page, "text": text})
        if kind in ("章", "附录"):
            incomplete.append(label)
    per = []
    for e in toc["entries"]:
        if e["kind"] in ("章", "附录"):
            per.append({"id": e["id"], "kind": e["kind"], "title": e["title"], "clauses": clause_n[e["id"]],
                        "in_body": e["id"] in found})
    return {"has_toc": True, "toc_pages": toc["pages"], "entries": len(toc["entries"]), "missing": missing,
            "title_mismatch": mismatch, "per_chapter": per, "incomplete": incomplete,
            "offsets": sorted(set(o for _, o in offsets))}
