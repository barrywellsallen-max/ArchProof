# -*- coding: utf-8 -*-
"""D13《建筑设计防火规范》GB 50016-2014（2018 年版）入库：切分正文、去条文说明、强制性与时效、交叉核对。

做法与 D11 / D12（new_docs.py）一致，差别在于本 PDF 的条文说明夹在正文中：
- 文字层为主来源（gb50016_pdf：按坐标聚行、去水印与"图示"、上标还原）；
- 正文 / 条文说明用字体区分（楷体 = 条文说明），并用"同一条文号第二次出现"交叉核对：
  每条正文之后，下一条正文之前，须出现以该条文号开头的条文说明段；
- 只保留正文条文与附录（含用词说明、引用标准名录），去掉封面、公告、前言、局部修订说明、目次与全部条文说明；
- 2018 年局部修订：PDF 中只有修订后的条文（修订内容带下划线），"经此次修改的原条文同时废止"，
  因此每个条文号只应出现一次，出现两次即报错；
- 强制性：住房和城乡建设部第 517 号公告（2014）与 2018 第 35 号公告（局部修订）列出的条（款），
  2018 年修订的条文以第 35 号公告为准；黑体字（"以黑体字标志的条文为强制性条文"）与条文说明中的
  "本条为强制性条文"作交叉核对，不一致的列入待确认；
- 废止：所附 docx 中 GB 55037-2022 公告废止的条（款），自 2023-06-01 起。
运行：python -m retrieval.v2tools.gb50016 probe     （第一步：结构探查报告，不写数据）
      python -m retrieval.v2tools.gb50016 build     （第二步：生成记录、待确认点、强制性核对表）
      python -m retrieval.v2tools.gb50016 write     （第四步：附图截图，写入规范库、规范清单与替代对照表）
"""
import json
import re
import sys
import time
from collections import Counter, OrderedDict, defaultdict

from retrieval.v2tools import gb50016_pdf as pdf
from retrieval.v2tools.ocr import V2_DIR

DOC_ID = "D13"
META = {"规范名称": "建筑设计防火规范", "规范编号": "GB 50016-2014（2018年版）", "实施日期": "2015-05-01",
        "目录": "GB50016-2014"}
CID = r"(?:[0-9]+\.[0-9]+\.[0-9]+[A-Z]?|[A-Z]\.[0-9]+\.[0-9]+)"
CLAUSE_RE = re.compile(r"^(" + CID + r")(?![0-9.])\s*(.*)$")
# 条文说明段的开头：一个或几个条文号（"5.1.3、5.1.4""3.3.1～3.3.3"），其后为说明文字
EXPL_HEAD_RE = re.compile(r"^(" + CID + r"(?:\s*[、，～~—\-]\s*" + CID + r")*)(?![0-9.])\s*(.*)$")
BACK_MATTER = ("本规范用词说明", "引用标准名录")
SUBHEAD_RE = re.compile(r"(?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|IV|V?I{1,3}|V|X)\s*[一-鿿（）、]{2,15}")


def cid_key(c):
    """条文号排序键：'5.1.3A' → (5, 1, 3, 'A')；附录 'A.0.1' 排在数字章之后。"""
    m = re.fullmatch(r"([0-9A-Z]+)\.([0-9]+)\.([0-9]+)([A-Z]?)", c)
    a = m.group(1)
    return (int(a) if a.isdigit() else 1000 + ord(a), int(m.group(2)), int(m.group(3)), m.group(4))


def expl_ids(head):
    """说明段开头的条文号表达式 → 条文号列表；"～"表示区间（同一节内连续编号，不含字母后缀条文）。"""
    parts = re.split(r"\s*([、，～~—\-])\s*", head)
    ids, rng = [], False
    for p in parts:
        if p in ("、", "，"):
            continue
        if p in ("～", "~", "—", "-"):
            rng = True
            continue
        if rng and ids:
            a, b = ids[-1], p
            pa, pb = a.split("."), b.split(".")
            if pa[:2] == pb[:2] and pa[2].isdigit() and pb[2].isdigit():
                ids += [f"{pa[0]}.{pa[1]}.{k}" for k in range(int(pa[2]) + 1, int(pb[2]) + 1)]
            else:
                ids.append(b)
            rng = False
        else:
            ids.append(p)
    return ids


def segment(items):
    """items：gb50016_pdf.all_content() 的结果。返回 (记录列表, 核对信息)。
    记录：{type, id, cid?, pages, lines:[Line], images:[Image]}。"""
    recs, cur = [], None
    mode = "body"          # body：正文条文；expl：条文说明；back：文后资料
    started = False
    chapter, section = 0, 0
    info = defaultdict(list)
    expl_of = {}           # 条文号 → 说明段首次出现的页码
    expl_heads = []        # 全部说明段开头（条文号表达式, 页码）
    last_cid = None
    recent = []
    for k, (kind, o) in enumerate(items):
        if kind == "image":
            if not started:
                continue
            if mode == "expl":
                info["说明中的图片"].append((o.page, [round(x) for x in o.bbox]))
            elif cur is not None:
                cur["images"].append(o)
                if o.page not in cur["pages"]:
                    cur["pages"].append(o.page)
            else:
                info["无归属的图片"].append((o.page, [round(x) for x in o.bbox]))
            continue
        t = o.text.strip()
        compact = t.replace(" ", "")
        if not started:
            if re.fullmatch(r"1总则", compact) and o.size >= 14:
                started = True
            else:
                continue
        # ---- 标题（黑体大字，任何模式下都可开启新的章节）----
        if not o.is_expl and o.size >= 13.5:
            prev = recs[-1] if recs else None
            if prev and prev["type"] == "章节标题" and prev["lines"][-1].page == o.page \
                    and o.y0 - prev["lines"][-1].y1 < 30 and not re.match(r"^[0-9]|^附录", t):
                prev["lines"].append(o)  # 标题折行（如附录 C 标题末尾的"标准"另起一行）
                continue
            if any(compact.startswith(x) for x in BACK_MATTER):
                mode = "back"
                cur = {"type": "附录或文后资料", "id": f"APPENDIX.P{o.page:03d}", "pages": [o.page],
                       "lines": [o], "images": []}
                recs.append(cur)
                continue
            hm = re.fullmatch(r"([0-9]+)\s*(\S.{0,40})", t)
            sm = re.fullmatch(r"([0-9]+)\.([0-9]+)\s*(\S.{0,40})", t)
            am = re.match(r"^附录\s*([A-Z])", t)
            if am or (hm and int(hm.group(1)) == chapter + 1) or (sm and int(sm.group(1)) == chapter):
                if am:
                    chapter, section = 10 ** 6, 0
                elif hm:
                    chapter, section = int(hm.group(1)), 0
                else:
                    if int(sm.group(2)) != section + 1:
                        info["节号不连续"].append((o.page, t))
                    section = int(sm.group(2))
                mode = "body"
                cur = None
                recs.append({"type": "章节标题", "id": f"HEADING.{DOC_ID}_{o.page:03d}_L{_ln(items, k):03d}",
                             "pages": [o.page], "lines": [o], "images": []})
                continue
            info["未识别的大字行"].append((o.page, t))
        if mode == "back":
            if cur["pages"][-1] != o.page:
                cur = {"type": "附录或文后资料", "id": f"APPENDIX.P{o.page:03d}", "pages": [o.page],
                       "lines": [], "images": []}
                recs.append(cur)
            if o.is_expl:
                info["文后资料中的楷体行"].append((o.page, t))
                continue
            cur["lines"].append(o)
            continue
        # ---- 条文说明 ----
        if o.is_expl:
            m = EXPL_HEAD_RE.match(t)
            if m and o.x0 < 80:
                ids = expl_ids(m.group(1))
                if re.match(r"^(条|款|、|和|或|及|～|~|至)", m.group(2)):
                    mode = "expl"  # 说明中引用条文号的续行
                    continue
                expl_heads.append({"head": m.group(1), "ids": ids, "page": o.page, "text": t})
                if last_cid not in ids:  # 说明段一般紧跟在它说明的条文之后；不是的如实记录（整理者排版所致，不影响正文）
                    info["说明段位置与正文不相邻"].append((o.page, f"前一条正文 {last_cid}", f"说明段 {m.group(1)}"))
                for c in ids:
                    expl_of.setdefault(c, o.page)
            elif expl_heads and len(expl_heads[-1]["text"]) < 400:
                expl_heads[-1]["text"] += t  # 说明段开头几行，供"本条为强制性条文"核对
            mode = "expl"
            continue
        # ---- 正文 ----
        if SUBHEAD_RE.fullmatch(t):  # 节内的罗马数字小节标题（如 5.5 节"Ⅱ 公共建筑"）
            mode = "body"
            cur = None
            recs.append({"type": "章节标题", "id": f"HEADING.{DOC_ID}_{o.page:03d}_L{_ln(items, k):03d}",
                         "pages": [o.page], "lines": [o], "images": []})
            continue
        m = CLAUSE_RE.match(t)
        # 以条文号开头、但其后紧跟"条""款"等的行是上一行引用的续行（如"6.2.2 条的规定。"），不是新条文
        is_ref = m and re.match(r"^(条|款|、|和|或|及|～|~|至|的)", m.group(2))
        # 条文号须递增：不递增的是上一行"表 / 第"的换行续行（如"应符合表"换行后接"3.3.1 的规定"）
        if m and last_cid and cid_key(m.group(1)) <= cid_key(last_cid) and not is_ref:
            info["条文号未递增（按续行处理）"].append((o.page, last_cid, t[:40]))
            is_ref = True
        if m and o.x0 < 80 and o.size >= 11.5 and not is_ref:
            cid = m.group(1)
            last_cid = cid
            recent.append(cid)
            mode = "body"
            ctype = "附录条文" if cid[0].isalpha() else "规范条文"
            cur = {"type": ctype, "id": "C." + cid, "cid": cid, "pages": [o.page], "lines": [o], "images": []}
            recs.append(cur)
            continue
        if mode == "expl":
            # 说明中的非楷体行（说明里的表格、表题等）：跳过并记录
            info["说明中的非楷体行"].append((o.page, round(o.size, 1), o.font, t[:60]))
            continue
        if cur is None:
            cur = {"type": "其他正文", "id": f"TEXT.{DOC_ID}_{o.page:03d}_L{_ln(items, k):03d}", "pages": [o.page],
                   "lines": [], "images": []}
            recs.append(cur)
        if o.page not in cur["pages"]:
            cur["pages"].append(o.page)
        cur["lines"].append(o)
    # 条文号唯一（"经此次修改的原条文同时废止"：PDF 中只应有修订后的条文）
    cnt = Counter(r["cid"] for r in recs if "cid" in r)
    info["条文号重复"] = [c for c, n in cnt.items() if n > 1]
    clause_ids = [r["cid"] for r in recs if "cid" in r]
    info["正文条文无说明段"] = [c for c in clause_ids if c not in expl_of]
    info["说明段无对应正文"] = sorted({c for c in expl_of if c not in cnt}, key=cid_key)
    info["说明段开头"] = expl_heads
    return recs, info


def _ln(items, k):
    """该行在本页的行号（与 D12 的 HEADING 记录 ID 写法一致：页内第几行）。"""
    page = items[k][1].page
    n = 0
    for kind, o in items[:k + 1]:
        if kind == "line" and o.page == page:
            n += 1
    return n


# ---------- 公告与修订清单（PDF 第 3、4、10 页，程序化解析） ----------

ITEM_RE = re.compile(r"(" + CID + r")\s*(?:[（(]([0-9、,，\s]+)[）)])?")


def items_of(seg):
    """'5.1.3A、5.4.4（1、2、3、4）、5.4.4B' → [('5.1.3A', None), ('5.4.4', [1,2,3,4]), ('5.4.4B', None)]"""
    out = []
    for m in ITEM_RE.finditer(seg):
        parts = [int(x) for x in re.split(r"[、,，\s]+", m.group(2)) if x] if m.group(2) else None
        out.append((m.group(1), parts))
    return out


def _page_text(pno):
    lines, _, _ = pdf.page_content(pno)
    return "".join(l.text for l in lines).replace(" ", "")


def announcements():
    """返回 517 号公告、35 号公告的强制性条（款）与局部修订条文清单，均从 PDF 文字层解析。"""
    p10, p3, p4 = _page_text(10), _page_text(3), _page_text(4)
    a517 = p10.split("其中，第", 1)[1].split("条（款）为强制性条文")[0]
    a35 = p3.split("其中，第", 1)[1].split("条（款）为强制性条文")[0]
    rev = p4.split("此次局部修订共", 1)[1]
    n_rev = int(re.match(r"([0-9]+)条", rev).group(1))
    rev_seg = rev.split("分别为第", 1)[1].split("条。", 1)[0]
    n_new = int(re.search(r"其中新增([0-9]+)条", rev).group(1))
    return {"517": items_of(a517), "35": items_of(a35), "修订条文": [c for c, _ in items_of(rev_seg)],
            "修订条文数（公告所写）": n_rev, "新增条文数（公告所写）": n_new}


def mandatory_official():
    """强制性条文清单：517 号公告中 2018 年未修订的条（款） + 35 号公告的条（款）。
    返回 ({条文号: None（全条）| [款号]}, 被 35 号公告替换掉的 517 条目, 公告解析结果)。"""
    a = announcements()
    revised = set(a["修订条文"])
    out, replaced = {}, []
    for cid, parts in a["517"]:
        if cid in revised:
            replaced.append((cid, parts))
            continue
        out[cid] = parts
    for cid, parts in a["35"]:
        out[cid] = parts
    return out, replaced, a


# ---------- 款与黑体 ----------

def clause_items(rec):
    """把一条正文的行分成"引导语 + 各款"：款以缩进行（x0≈95）开头的"数字 + 空白"识别，款号须连续。
    返回 [(款号或 0, [Line])]；表注（10.6 号字）归入它前面的款。"""
    out = [(0, [])]
    expect = 1
    for i, l in enumerate(rec["lines"]):
        t = l.text.strip()
        # 款号后可能没有空格（黑体款号与正文分属两个片段，如"1住宅部分……"）
        m = re.match(r"^([0-9]+)(?![0-9.])\s*[一-鿿（“]", t) if i > 0 else None
        if m and 90 <= l.x0 <= 100 and l.size >= 11.5 and int(m.group(1)) == expect:
            out.append((expect, [l]))
            expect += 1
        else:
            out[-1][1].append(l)
    return out


def bold_ratio(lines):
    b = sum(l.fonts.get("黑", 0) for l in lines)
    n = sum(v for l in lines for f, v in l.fonts.items() if f in ("宋", "黑", "楷"))
    return b / n if n else 0.0


def expl_statement(text):
    """条文说明开头对强制性的说法：'全条' / [款号] / None。
    写法有"本条为强制性条文""本条为强制性标准条文""本条第2款为强制性条款""本条第1~4款……""这4条均为强制性条文"。"""
    t = text.replace(" ", "")
    if re.search(r"这[0-9一二三四五六七八九十]+条均为强制性(?:标准)?条文", t):
        return "全条"
    m = re.search(r"本条(?:第([0-9、，,~～\-]+)款)?(?:为|是)强制性(?:标准)?条[文款]", t)
    if not m:
        return None
    if not m.group(1):
        return "全条"
    out = []
    for part in re.split(r"[、，,]", m.group(1)):
        r = re.fullmatch(r"([0-9]+)[~～\-]([0-9]+)", part)
        out += list(range(int(r.group(1)), int(r.group(2)) + 1)) if r else ([int(part)] if part else [])
    return out


def font_verdict(rec):
    # 表注（10.6 号字）不参与判断：强条的表注常为宋体（如第 9.3.11 条）
    items = [(k, [l for l in ls if l.size >= 11]) for k, ls in clause_items(rec)]
    whole = bold_ratio([l for l in rec["lines"] if l.size >= 11])
    n = len(items) - 1
    bold_items = [k for k, ls in items if k and bold_ratio(ls) > 0.6]
    if n and bold_items:
        # 各款均为黑体即视为全条（引导语有时为宋体，如第 4.3.2 条，公告为全条）
        return ("全条" if len(bold_items) == n else bold_items), whole, n
    if whole > 0.85:
        return "全条", whole, n
    if whole > 0.3:
        return "部分黑体（无法对应到款）", whole, len(items) - 1
    return None, whole, len(items) - 1


def mandatory_check(recs, info):
    """强制性条文三方核对：公告清单 / 黑体字 / 条文说明。返回 (逐条结果, 不一致清单, 汇总)。"""
    official, replaced, ann = mandatory_official()
    expl = {}
    for h in info["说明段开头"]:
        st = expl_statement(h["text"])
        if st is not None:
            for c in h["ids"]:
                expl.setdefault(c, st)
    rows, bad = [], []
    for r in recs:
        if "cid" not in r:
            continue
        cid = r["cid"]
        by_font, whole, n_items = font_verdict(r)
        off = ("全条" if official[cid] is None else official[cid]) if cid in official else None
        ex = expl.get(cid)
        issues = []
        if off != by_font:
            issues.append("公告与黑体不一致")
        if ex is not None and ex != off:
            issues.append("公告与条文说明不一致")
        if ex is None and off is not None:
            issues.append("公告列为强条但条文说明未写")
        if isinstance(off, list) and max(off) > n_items:
            issues.append(f"公告款号超出本条款数（{n_items}）")
        row = {"条文号": cid, "款数": n_items, "公告": off, "黑体": by_font, "条文说明": ex,
               "黑体比例": round(whole, 2), "页码": r["pages"], "问题": issues}
        rows.append(row)
        if issues:
            bad.append(row)
    ids = {r["cid"] for r in recs if "cid" in r}
    return rows, bad, {"公告清单中未切出的条文": [c for c in official if c not in ids],
                       "被35号公告替换的517条目": replaced, "强制性条文条数": len(official), "公告": ann}


# ---------- 记录 ----------

FULLDIGIT = str.maketrans({chr(0xFF10 + i): str(i) for i in range(10)})
TABLE_REF_RE = re.compile(r"表\s*[0-9A-Z]+(?:\.[0-9]+)+")


def norm_line(s):
    s = s.translate(FULLDIGIT).replace("　", " ")
    s = re.sub(r"(?<=[0-9])\s*[．.]\s*(?=[0-9])", ".", s)
    s = re.sub(r"^(" + CID + r")\s+", r"\1", s)  # 条文号后不留空格，与现有校对库一致
    return s.rstrip()


def record_text(r):
    body = "\n".join(norm_line(l.text.strip()) for l in r["lines"] if l.text.strip()).strip()
    # 与现有校对库写法一致：汉字及中文标点两侧不留空格
    body = re.sub(r"(?<=[一-鿿，。；：、（）“”])[ \t　]+|[ \t　]+(?=[一-鿿，。；：、（）“”])", "", body)
    return body


def build_record(r, label, revised_date=None):
    body = record_text(r)
    layout = "普通文字"
    if r["images"] or TABLE_REF_RE.search(body) and r.get("cid") and re.search(
            r"表\s*" + re.escape(r["cid"]) + r"(?![0-9.])", body) or re.search(r"[=＝]\s*[^，。；]{0,20}[×/÷]", body):
        layout = "需结合原页"
    pages = sorted(set(r["pages"]))
    return {"记录ID": f"{DOC_ID}.{r['id']}", "规范名称": META["规范名称"], "规范编号": META["规范编号"],
            "资料类型": r["type"], "条文号": r.get("cid", "无"),
            "PDF文件页码": ",".join(map(str, pages)), "分段": "1/1", "文字差异待复核": "0处",
            "表格或公式版面": layout, "源文件状态": "现行有效", "状态来源": "用户确认及所附Word",
            "实施日期": revised_date or META["实施日期"], "强制性标注": label,
            "替代条文": "无", "附图": "无", "原文文字": body}


# ---------- 与 OCR 交叉核对 ----------

OCR_ONLY_RE = re.compile(r"^(?:图示|《建筑设计防火规范》GB50016-2014|最新消防规范全集[,，]?欢迎下载[:：]?d\.1190119\.com|"
                         r"公众号CN00119|中国消防资源网www\.1190119\.com|[0-9]{1,3})+$")


def cross_check(rec, stats, model="qwen-vl-ocr", vote_model="qwen3-vl-plus"):
    """记录文字（文字层）与 qwen-vl-ocr 页文字逐处比对（做法同 D12）：
    - OCR 多出的只是"图示"、页眉页脚水印或页码（文字层已按版面去掉的内容）→ 不算差异；
    - 其余不一致处由 qwen3-vl-plus 补一票：与文字层一致 → 保留文字层；否则列入待确认。
    stats：Counter，累计各类处数。返回待确认点列表。"""
    from retrieval.v2tools.stage1 import NUMERIC_RE, Text, expand, merge_regions, ocr_alignment, pages_of
    A = Text(rec["原文文字"])
    if not A.norm:
        return []
    aln, _, _ = ocr_alignment(A.norm, DOC_ID, pages_of(rec), model)
    if aln is None:
        stats["OCR 未定位"] += 1
        return [{"rid": rec["记录ID"], "doc": DOC_ID, "规范编号": rec["规范编号"], "条文号": rec["条文号"],
                 "页码": rec["PDF文件页码"], "类型": ["OCR未定位"], "i1": 0, "i2": len(A.norm), "A": rec["原文文字"],
                 "A_norm": A.norm, "C": None, "C2": None, "判定": "review", "依据": "qwen-vl-ocr 未定位",
                 "涉及数字": True, "上下文": ""}]
    pts, aln2 = [], None
    seeds = [(a1, a2, frozenset(["文字层与qwen-vl-ocr不一致"])) for _, a1, a2, _, _ in aln.diffs]
    for i1, i2, tags in merge_regions([expand(s, [None, aln], (None, 12)) for s in merge_regions(seeds)]):
        a = A.norm[i1:i2]
        c = aln.span(i1, i2)
        if c == a:
            continue
        stats["文字层与 qwen-vl-ocr 不一致"] += 1
        if a == "" and c and OCR_ONLY_RE.fullmatch(c):
            stats["OCR 多出图示 / 水印 / 页码（不算差异）"] += 1
            continue
        if aln2 is None:
            aln2, _, _ = ocr_alignment(A.norm, DOC_ID, pages_of(rec), vote_model)
        c2 = aln2.span(i1, i2) if aln2 else None
        if c2 is not None and c2 == a:
            stats["qwen3-vl-plus 支持文字层（保留文字层）"] += 1
            continue
        stats["待确认"] += 1
        pts.append({"rid": rec["记录ID"], "doc": DOC_ID, "规范编号": rec["规范编号"], "条文号": rec["条文号"],
                    "页码": rec["PDF文件页码"], "类型": sorted(tags), "i1": i1, "i2": i2,
                    "A": A.raw_span(i1, i2), "A_norm": a, "C": c, "C2": c2, "判定": "review",
                    "依据": "文字层与两个 OCR 均不一致" if c2 is not None else "文字层与 qwen-vl-ocr 不一致，qwen3-vl-plus 未定位",
                    "涉及数字": any(NUMERIC_RE.search(x or "") for x in (a, c, c2)),
                    "上下文": A.norm[max(0, i1 - 12):i1] + "【" + a + "】" + A.norm[i2:i2 + 12]})
    return pts


# ---------- 第二步：修正、强制性与时效、写出记录 ----------

# 11/05 项目开发者决定（第一步汇报后）：
# - 文字层与 OCR 不一致处，采用 qwen-vl-ocr 与 qwen3-vl-plus 一致的写法，全部列入待确认清单；
# - 第 5.5.16 条第 1 款原 PDF 缺款号，按条文结构补"1"，注明"原 PDF 缺款号，按结构补"。
# (记录ID后缀, 行内原文, 改为, 依据)
# 11/07 项目开发者审核：
# - 1.0.4"同一建筑"同意；
# - 2.2 符号"ΔH"：项目开发者决定保留文字层的"ΔH"（不改为"△H"），故不再列入修正；
# - 用词说明两处"„„"→"……"：项目开发者表中写"改为„„"，11/07 更正为保持原先采用的"……"
#   （两个 OCR 一致；文字层的"„„"是 Word 导出 PDF 时省略号的错码）。
TEXT_FIXES = [
    ("C.1.0.4", "同-建筑", "同一建筑", "文字层与两个 OCR 不一致，采用 qwen-vl-ocr 与 qwen3-vl-plus 一致的写法（项目开发者 11/07 同意）"),
    ("APPENDIX.P294", "„„", "……", "文字层与两个 OCR 不一致，采用 qwen-vl-ocr 与 qwen3-vl-plus 一致的写法"
                                   "（文字层为 Word 导出时省略号的错码；项目开发者 11/07 更正为保持此写法）"),
]
# 项目开发者已逐条确认的待确认清单（10 处全部有决定）：这些记录的待确认点不再计入"文字差异待复核"
REVIEW_SHEET = "eval/results/GB50016_待确认清单_20261105_1643_项目开发者审核.xlsx"
REVIEW_CORRECTIONS = {"D13.APPENDIX.P294": "（项目开发者 11/07 更正：保持原先采用的“……”）"}
MISSING_ITEM_NO = {"5.5.16": 1}   # 条文号 → 缺失的款号（补在第 2 款之前那一段的开头）
NOTE_MISSING_NO = "原 PDF 缺款号，按结构补"
NOT_ANNOUNCED_BOLD = "原 PDF 为黑体，公告未列"
ABOLISH_BY, ABOLISH_DATE = "GB 55037-2022", "2023-06-01"
REVISED_DATE = "2018-10-01"


def student_reviewed():
    """项目开发者审核过的待确认清单：{记录ID: 项目开发者决定}（表不存在或没有填写时为空）。"""
    from retrieval import config
    p = config.ROOT / REVIEW_SHEET
    if not p.exists():
        return {}
    import openpyxl
    ws = openpyxl.load_workbook(p, data_only=True)["待确认"]
    out = {}
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[3] and str(r[10] or "").strip():
            out.setdefault(r[3], str(r[10]).strip())
    return out


def apply_fixes(recs, log):
    """在行上做修正（款的划分依赖行，所以不在拼好的正文上改）。log：记录ID → [修正痕迹]。"""
    by_id = {r["id"]: r for r in recs}
    for rid, old, new, why in TEXT_FIXES:
        r = by_id[rid]
        n = 0
        for l in r["lines"]:
            if old in l.text:
                n += l.text.count(old)
                l.text = l.text.replace(old, new)
        if not n:
            raise ValueError(f"修正未命中：{rid} {old}")
        for _ in range(n):
            log.setdefault(f"{DOC_ID}.{rid}", []).append({"修正前": old, "修正后": new, "依据": why,
                                                         "类型": ["文字层与OCR不一致"]})
    for cid, no in MISSING_ITEM_NO.items():
        r = by_id["C." + cid]
        nxt = next(i for i, l in enumerate(r["lines"]) if i > 0 and re.match(rf"^{no + 1}(?![0-9.])\s*\S", l.text.strip()))
        # 第 no+1 款之前、引导语之后的第一行缩进行即第 no 款的开头
        k = next(i for i in range(1, nxt) if 90 <= r["lines"][i].x0 <= 100)
        l = r["lines"][k]
        l.text = f"{no} " + l.text.lstrip()
        log.setdefault(f"{DOC_ID}.C.{cid}", []).append({"修正前": "", "修正后": f"{no}（款号）", "依据": NOTE_MISSING_NO,
                                                       "类型": ["补款号"]})


def abolished_items():
    """docx 中"同时废止《建筑设计防火规范》GB 50016-2014（2018年版）以下相关条文："之后的清单。
    这句话接在 GB 55038 清单段落的末尾（同一段内换行），新规范编号与日期取这句话本身所在的公告句。"""
    from retrieval.v2tools import mandatory
    paras = mandatory.docx_paragraphs()
    for i, p in enumerate(paras):
        key = "同时废止《建筑设计防火规范》GB 50016-2014（2018年版）以下相关条文"
        if key not in p:
            continue
        sent = p[:p.index(key)].rsplit("\n", 1)[-1]
        m = re.search(r"编号为\s*(GB\s*[0-9]+-[0-9]{4})，自([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日起实施", sent)
        code = re.sub(r"GB\s*", "GB ", m.group(1))
        date = f"{m.group(2)}-{int(m.group(3)):02d}-{int(m.group(4)):02d}"
        seg = p.split(key, 1)[1] + (paras[i + 1] if i + 1 < len(paras) else "")
        seg = seg.split("条（款）", 1)[0]
        return code, date, items_of(seg)
    raise ValueError("docx 中未找到 GB 50016 的废止清单")


def labels(recs, official):
    """强制性标注（记录字段）。全部强条都在 GB 55037 废止清单中（第一步已核对一致）。"""
    code, date, abol = abolished_items()
    if (code, date) != (ABOLISH_BY, ABOLISH_DATE):
        raise ValueError(f"废止依据与预期不同：{code} {date}")
    abol = dict(abol)
    out, check = {}, []
    for r in recs:
        if "cid" not in r:
            out[r["id"]] = "非编号条文，不单独认定强制性"
            continue
        cid = r["cid"]
        n_items = len(clause_items(r)) - 1
        if cid in abol:
            parts = abol[cid]
            if parts:
                p = "、".join(map(str, parts))
                lab = f"第{p}款原强制性条文已废止；依据{code}，自{date}起；其余各款现行有效（据所附Word）"
            else:
                lab = f"原强制性条文已废止；依据{code}，自{date}起（据所附Word）"
        else:
            lab = "所附Word未将本条列为强制性条文"
        out[r["id"]] = lab
        if cid in official or cid in abol:
            check.append({"条文号": cid, "公告强条": official.get(cid, "无") if cid in official else None,
                          "在GB 55037废止清单": cid in abol, "废止款": abol.get(cid), "本条款数": n_items,
                          "款号超出": bool(abol.get(cid)) and max(abol[cid]) > n_items, "强制性标注": lab})
    missing = [c for c in abol if c not in {r.get("cid") for r in recs}]
    return out, check, missing, (code, date, len(abol))


def build():
    """第二步：生成 D13 记录（不含附图）、待确认点、强制性核对表、修正痕迹。
    输出 retrieval_migration/v2/：d13_records.json、d13_points.json、d13_mandatory_check.json；
    修正痕迹并入 校对库_v2_修正记录.json（键为 D13 记录 ID，重跑时先清掉 D13 的旧痕迹）。"""
    items, leaks = pdf.all_content()
    if leaks:
        raise ValueError(f"正文带内出现水印文字：{leaks[:3]}")
    recs, info = segment(items)
    if info["条文号重复"]:
        raise ValueError(f"条文号重复（修订前后的条文同时出现？）：{info['条文号重复']}")
    log = {}
    apply_fixes(recs, log)
    rows, bad, meta = mandatory_check(recs, info)
    official, _, ann = mandatory_official()
    labs, check, missing, (code, date, n_abol) = labels(recs, official)
    if missing:
        raise ValueError(f"废止清单中的条文没有切出记录：{missing}")
    revised = set(ann["修订条文"])
    out, pts, stats = {}, [], Counter()
    for r in recs:
        rec = build_record(r, labs[r["id"]], REVISED_DATE if r.get("cid") in revised else None)
        if rec["记录ID"] in out:
            raise ValueError("记录ID 重复：" + rec["记录ID"])
        out[rec["记录ID"]] = rec
    for rec in out.values():
        if rec["表格或公式版面"] == "普通文字":
            pts += cross_check(rec, stats)
    # 待确认清单：① 采用 OCR 写法的修正、补款号；② 仍不一致的 OCR 点；③ 黑体与公告不一致
    review = []
    for rid, xs in log.items():
        for x in xs:
            review.append({"类型": "补款号" if "补款号" in x["类型"] else "文字修正（采用两个 OCR 一致的写法）",
                           "记录ID": rid, "条文号": out[rid]["条文号"], "页码": out[rid]["PDF文件页码"],
                           "文字层": x["修正前"], "采用": x["修正后"], "说明": x["依据"]})
    for p in pts:
        if p["条文号"] in MISSING_ITEM_NO and p["A_norm"] == str(MISSING_ITEM_NO[p["条文号"]]):
            continue  # 补上的款号本来就不在 PDF / OCR 中，已作为"补款号"列入
        review.append({"类型": "文字层与 OCR 不一致（保留文字层）", "记录ID": p["rid"], "条文号": p["条文号"],
                       "页码": p["页码"], "文字层": p["A"], "采用": p["A"], "qwen-vl-ocr": p["C"],
                       "qwen3-vl-plus": p["C2"], "说明": p["依据"] + "；上下文：" + p["上下文"]})
    for b in bad:
        if "公告与黑体不一致" in b["问题"] and b["公告"] is None:
            rid = f"{DOC_ID}.C.{b['条文号']}"
            review.append({"类型": "强制性：黑体与公告不一致", "记录ID": rid, "条文号": b["条文号"],
                           "页码": out[rid]["PDF文件页码"], "文字层": f"黑体：{b['黑体']}", "采用": "非强制性条文（以公告为准）",
                           "说明": NOT_ANNOUNCED_BOLD})
        elif b["条文号"] not in MISSING_ITEM_NO:
            raise ValueError(f"强制性核对出现未处理的不一致：{b}")
    reviewed = student_reviewed()
    for x in review:
        if x["记录ID"] in reviewed:
            x["项目开发者确认"] = reviewed[x["记录ID"]] + REVIEW_CORRECTIONS.get(x["记录ID"], "")
    pending = Counter(x["记录ID"] for x in review if not x["类型"].startswith("强制性") and x["记录ID"] not in reviewed)
    for rid, n in pending.items():
        out[rid]["文字差异待复核"] = f"{n}处"
    V2_DIR.joinpath("d13_records.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    V2_DIR.joinpath("d13_points.json").write_text(json.dumps(review, ensure_ascii=False, indent=1), encoding="utf-8")
    V2_DIR.joinpath("d13_mandatory_check.json").write_text(json.dumps(
        {"三方核对": rows, "废止核对": check, "汇总": {k: v for k, v in meta.items() if k != "公告"},
         "公告": ann, "废止依据": code, "废止日期": date, "废止条目数": n_abol}, ensure_ascii=False, indent=1), encoding="utf-8")
    log_p = V2_DIR / "校对库_v2_修正记录.json"
    all_log = json.loads(log_p.read_text(encoding="utf-8"))
    all_log = {k: v for k, v in all_log.items() if not k.startswith(DOC_ID + ".")}
    all_log.update(log)
    log_p.write_text(json.dumps(all_log, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {"记录数": len(out), "按类型": dict(Counter(r["资料类型"] for r in out.values())),
               "强制性条文条目": len(official), "废止条目": n_abol,
               "废止条目中部分款": sum(1 for c in check if c["废止款"]),
               "按款计的废止数": sum(len(c["废止款"]) if c["废止款"] else max(1, c["本条款数"]) for c in check if c["在GB 55037废止清单"]),
               "OCR核对": dict(stats), "待确认": len(review), "待确认按类型": dict(Counter(x["类型"] for x in review)),
               "修订条文（2018-10-01）": sorted(revised)}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return out, review, summary


# ---------- 第四步：附图与写入规范库 ----------

PAGE_NOTE = ("页码来自非官方版本（网络整理的 Word 导出电子版，PDF 页码比印刷页码大 1），与正式出版物不一致；"
             "界面展示时不显示页码")


def _label_of(it):
    from retrieval.v2tools.figures import LABEL_RE, norm_label
    m = LABEL_RE.search((it.get("编号") or "").replace(" ", ""))
    return (norm_label(m.group(2), m.group(3), m.group(4)), bool(m.group(1))) if m else ("", False)


def make_figures(recs, out_dir):
    """正文中的表格都是嵌入图片：按图片在页面上的准确坐标截图，下边界延伸到紧随其后的表注（10.6 号字）；
    表号、表名与表头取 figure_scan（qwen3-vl-plus）对该页的清点结果，按与图片重叠最多的条目对应。
    返回 {记录ID: 图表清单条目}；截图写入 out_dir（v2/规范库/GB50016-2014/图表/）。"""
    import pymupdf
    from retrieval.v2tools import figure_scan, figures
    doc = pdf.open_pdf()
    for p in out_dir.glob("*.png"):
        p.unlink()
    entries, report = {}, []
    for r in recs:
        if not r["images"]:
            continue
        rid = f"{DOC_ID}.{r['id']}"
        items, seq = OrderedDict(), 0
        for im in r["images"]:
            pg = doc[im.page - 1]
            W, H = pg.rect.width, pg.rect.height
            x0, y0, x1, y1 = im.bbox
            # 表注：同页、紧接图片下方、10.6 号字的连续行
            y_end = y1
            for l in sorted((l for l in r["lines"] if l.page == im.page and l.y0 >= y1 - 2), key=lambda l: l.y0):
                if l.size < 11 and l.y0 - y_end < 30:
                    y_end = max(y_end, l.y1)
                else:
                    break
            clip = pymupdf.Rect(min(x0, 70), y0 - 2, max(x1, 526), y_end + 3) & pg.rect
            seq += 1
            name = f"{rid}_{seq}.png"
            pg.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip).save(out_dir / name)
            # 对应 figure_scan 条目：重叠面积最大的
            best, area = None, 0.0
            for it in figure_scan.scan_page(DOC_ID, im.page):
                bx = [v / 1000 for v in it["bbox_2d"]]
                b = pymupdf.Rect(bx[0] * W, bx[1] * H, bx[2] * W, bx[3] * H)
                a = (b & pymupdf.Rect(im.bbox)).get_area() if b.intersects(pymupdf.Rect(im.bbox)) else 0
                if a > area:
                    best, area = it, a
            lab, cont = _label_of(best) if best else ("", False)
            refs = figures.labels_in(record_text(r))
            if not lab and len(refs) == 1:
                lab = refs[0]           # 清点不到编号（如续页无表题）而正文只引用一张表
            if cont and lab not in items and items:
                lab = next(reversed(items))  # 续表并入前一张表
            it = items.setdefault(lab or f"无编号@p{im.page}", {
                "编号": lab, "名称": ((best or {}).get("名称") or "").strip(), "类型": (best or {}).get("类型", "表格") or "表格",
                "所属条文": r.get("cid", "无"), "列表头": [], "行表头": [], "截图": []})
            for k in ("列表头", "行表头"):
                it[k] = figures.dedup(it[k] + ((best or {}).get(k) or []))
            it["截图"].append({"路径": f"图表/{name}", "页": im.page, "整页": False})
            report.append({"记录ID": rid, "截图": name, "页": im.page, "编号": lab, "名称": it["名称"],
                           "正文引用": refs, "清点到": bool(best)})
        entries[rid] = {"记录ID": rid, "条文号": r.get("cid", "无"), "资料类型": r["type"],
                        "页码": ",".join(map(str, sorted(set(r["pages"])))), "需结合原页": True,
                        "版面": "含表格", "图表": list(items.values())}
    return entries, report


def write_library():
    """把 d13_records.json 写入规范库：GB50016-2014/校对库.txt、图表/、规范清单.json 中的 D13 项、替代对照表.json 中的
    D13 的替代对照条目。重跑会覆盖 D13 目录（D13 的数据源是本脚本）。
    替代对照：对照表中已有的 D13 条目（经 gb50016_review apply 确认的状态与对应条文）原样保留，
    只为表中还没有的废止条目补"待项目开发者确认"（11/07 起；此前重跑会把已确认的条目重置为待确认）。"""
    from retrieval.v2tools import figures, gb50016_review, store
    recs = json.loads((V2_DIR / "d13_records.json").read_text(encoding="utf-8"))
    items, _ = pdf.all_content()
    segs, _ = segment(items)
    apply_fixes(segs, {})
    d = store.LIB / META["目录"]
    (d / "图表").mkdir(parents=True, exist_ok=True)
    figs, fig_report = make_figures(segs, d / "图表")
    existing = {x["原条文号"]: x for x in json.loads(store.REPLACEMENT.read_text(encoding="utf-8"))
                if x["原规范编号"] == gb50016_review.OLD_CODE}
    entries = [existing.get(x["原条文号"], x) for x in gb50016_review.pending_entries()]
    pending = {x["原条文号"]: x for x in entries}
    for rid, r in recs.items():
        r["替代条文"] = gb50016_review.replacement_field(pending[r["条文号"]]) if r["条文号"] in pending else "无"
        if rid in figs:
            r["附图"] = "；".join(s["路径"] for it in figs[rid]["图表"] for s in it["截图"])
            r["表格或公式版面"] = "需结合原页"
            figs[rid]["非表格文字"] = figures.non_table_text(r)
            figs[rid] = {k: figs[rid][k] for k in ("记录ID", "条文号", "资料类型", "页码", "需结合原页", "版面",
                                                    "非表格文字", "图表")}
    (d / "图表" / "图表清单.json").write_text(json.dumps(figs, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "校对库.txt").write_text(store.merged_text(recs), encoding="utf-8")
    code, date, n_abol = abolished_items()[0], abolished_items()[1], len(abolished_items()[2])
    item = {"规范名称": META["规范名称"], "规范编号": META["规范编号"], "记录ID前缀": DOC_ID, "目录": META["目录"],
            "状态": "现行有效", "实施日期": META["实施日期"],
            "废止信息": {"被哪本规范废止": code, "自何日起": date, "范围": "部分强制性条文", "废止条款数": n_abol},
            "是否参与问答检索": True, "页码说明": PAGE_NOTE, "记录数": len(recs), "章节目录": store.toc(recs),
            "版次年份": ["2018"]}
    catalog = [c for c in store.load_catalog() if c["记录ID前缀"] != DOC_ID] + [item]
    store.CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
    table = json.loads(store.REPLACEMENT.read_text(encoding="utf-8"))
    store.REPLACEMENT.write_text(json.dumps(gb50016_review.merge_table(table, entries), ensure_ascii=False, indent=1),
                                 encoding="utf-8")
    (V2_DIR / "d13_figures_report.json").write_text(json.dumps(fig_report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("记录", len(recs), "附图记录", len(figs), "截图", len(fig_report),
          "未清点到编号", [x["截图"] for x in fig_report if not x["编号"]],
          "章", len(item["章节目录"]), "节", sum(len(c["节"]) for c in item["章节目录"]))


def review_sheet(path=None):
    """导出待确认清单表格（在确认列填写）。"""
    import openpyxl
    from openpyxl.styles import Alignment, Font
    from retrieval import config
    rows = json.loads((V2_DIR / "d13_points.json").read_text(encoding="utf-8"))
    path = path or config.ROOT / "eval" / "results" / f"GB50016_待确认清单_{time.strftime('%Y%m%d_%H%M')}.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "待确认"
    cols = ["序号", "类型", "条文号", "记录ID", "PDF页码", "文字层原文", "已采用", "qwen-vl-ocr", "qwen3-vl-plus", "说明",
            "项目开发者确认（同意 / 改为…）", "备注"]
    ws.append(cols)
    for i, x in enumerate(rows, 1):
        ws.append([i, x["类型"], x["条文号"], x["记录ID"], x["页码"], x["文字层"], x["采用"], x.get("qwen-vl-ocr", ""),
                   x.get("qwen3-vl-plus", ""), x["说明"], "", ""])
    for c in ws[1]:
        c.font = Font(bold=True)
    for col, w in zip("ABCDEFGHIJKL", [5, 30, 9, 22, 8, 22, 22, 14, 14, 60, 22, 16]):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    wb.save(path)
    return path, len(rows)


# ---------- 第一步：结构探查 ----------


def probe():
    t0 = time.time()
    items, leaks = pdf.all_content()
    recs, info = segment(items)
    types = Counter(r["type"] for r in recs)
    clauses = [r for r in recs if "cid" in r]
    suffix = [r["cid"] for r in clauses if r["cid"][-1].isalpha()]
    ul = [r["cid"] for r in clauses if any(l.underline > 0.3 for l in r["lines"])]
    bold = {r["cid"]: [round(sum(l.fonts.get("黑", 0) for l in r["lines"]) /
                             max(1, sum(sum(l.fonts.values()) for l in r["lines"])), 2)] for r in clauses}
    n_img = sum(len(r["images"]) for r in recs)
    out = {"耗时秒": round(time.time() - t0, 1), "正文带内的水印文字": leaks, "记录类型": dict(types),
           "条文数": len(clauses), "字母后缀条文": suffix, "带下划线（修订）的条文": ul,
           "正文图片数": n_img, "含图片的记录": sum(1 for r in recs if r["images"]),
           "说明段数": len(info["说明段开头"]),
           "去掉的图示": sum(len(l.removed) for k, l in items if k == "line"),
           **{k: v for k, v in info.items() if k != "说明段开头"},
           "黑体比例": bold}
    return recs, info, out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["write"]:
        write_library()
    if sys.argv[1:2] == ["build"]:
        build()
        print(review_sheet())
    if sys.argv[1:2] == ["probe"]:
        _, _, out = probe()
        print(json.dumps({k: v for k, v in out.items() if k != "黑体比例"}, ensure_ascii=False, indent=1)[:20000])
