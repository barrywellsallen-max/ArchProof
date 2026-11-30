# -*- coding: utf-8 -*-
"""规范库查询层：规范清单、原文记录、替代对照表、附图、相关附录。get_clause、search_clauses 与 regulation_qa 共用。

数据来源（v2，见 docs/检索模块设计.md 第 3 节）：
- 原文记录：config.SOURCE_TXT（build_kb 生成的合并校对库，含已废止规范）；
- 规范清单、替代对照表、各规范 图表/图表清单.json：config.LIB_DIR（默认内部 v2/规范库）。
附图路径一律相对于规范库根目录（如"GB50174-2017/图表/D04.C.7.3.1_1.png"），部署时整个规范库目录作为静态资源发布。
"""
import contextvars
import json
import re
import threading
from functools import cached_property

from retrieval import config, kb

LIB_DIR = config.LIB_DIR
GRADE_EXACT = "自建校验：一致"
GRADE_TEXT = "自建校验：数值一致（文字未逐字校对）"
GRADE_MISMATCH = "自建校验：数值不一致"
GRADES = (GRADE_EXACT, GRADE_TEXT, GRADE_MISMATCH)
SAMPLE_NOTE = "当前为示例规范库，只含《建筑设计防火规范》第 1–3 章，完整使用请按 regulations/README.md 生成规范库"
WIDTH = str.maketrans({chr(i): chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)})
APPENDIX_REF_RE = re.compile(r"(?:按|符合|见)?本(?:规范|标准)\s*附录\s*([A-Z])")

PENDING = "待项目开发者确认"  # 替代对照表条目的状态：项目开发者确认前（见 replacement_state）

_lock = threading.Lock()
_lib = None


def half(s):
    return (s or "").translate(WIDTH).replace("　", " ")


EDITION_RE = re.compile(r"[（(]\s*[0-9]{4}\s*年\s*版\s*[)）]")


def code_key(code):
    """GB 50016-2014 / GB50016 / ＧＢ５００１６ → ('GB50016', '2014' 或 '')。
    局部修订版的写法"GB 50016-2014（2018年版）"去掉版次后同样得到 ('GB50016', '2014')（11/05，D13）。"""
    s = re.sub(r"\s+", "", EDITION_RE.sub("", half(code))).upper()
    m = re.fullmatch(r"([A-Z]+(?:/T)?[0-9]+(?:\.[0-9]+)?)(?:-([0-9]{4}))?", s)
    return (m.group(1), m.group(2) or "") if m else (s, "")


def norm_clause(cid):
    """第６．３．１条 / 6.3.1 / 6．3．1 → 6.3.1；附录条文 A.0.1 保持。"""
    s = re.sub(r"\s+", "", half(cid))
    s = re.sub(r"^第|条$", "", s).replace("。", ".")
    if re.fullmatch(r"[0-9]+(\.[0-9]+)+[a-zA-Z]", s):  # 字母后缀条文号（5.1.3a → 5.1.3A，11/05）
        return s.upper()
    return s.upper() if re.fullmatch(r"[a-zA-Z](\.[0-9]+)+", s) else s


def verification_fields(std, rec):
    """只给自建官方记录加提示；内部与个人库不新增字段。"""
    if not std or std.get("来源") == "个人" or not rec:
        return {}
    grade = rec.get("文字差异待复核")
    if grade == GRADE_TEXT:
        return {"verification_note": "本条文字由机器识别，未逐字校对"}
    if grade == GRADE_MISMATCH:
        page = "" if std.get("页码说明") else rec.get("PDF文件页码", "")
        target = f"PDF 第 {page} 页核对" if page else "PDF 核对"
        return {"verification_warning": f"本条识别结果与校对版的数值或用词不一致，请对照 {target}"}
    return {}


def merged_grade(records):
    """分段合并后保留最弱档位。内部记录缺省与原记录相同。"""
    return max((r.get("文字差异待复核", "") for r in records),
               key=lambda g: {GRADE_MISMATCH: 3, GRADE_TEXT: 2, GRADE_EXACT: 1}.get(g, 0))


def sample_fields(lib, std=None):
    if std and std.get("来源") == "个人":
        return {}
    return {"library_notice": SAMPLE_NOTE} if any(c.get("生成方式") == "示例" for c in lib.catalog) else {}


def missing_clause_message(std, cid):
    """只有公开配方确认存在的条文才解释为本地缺条；内部库不走此路径。"""
    if not std.get("生成方式") or std.get("来源") == "个人":
        return ""
    dirname = std.get("目录") or re.sub(r"\s+", "", std["规范编号"])
    path = config.ROOT / "regulations" / "配方" / f"{dirname}.json"
    if not path.exists():
        return ""
    recipe = json.loads(path.read_text(encoding="utf-8"))
    if not any(e["骨架"]["条文号"] == cid for e in recipe["记录"]):
        return ""
    if std["生成方式"] == "示例":
        return f"示例规范库只含第 1–3 章，未收录第 {cid} 条"
    return (f"本地规范库中没有第 {cid} 条：生成时在你提供的 PDF 中未识别到，"
            "可对照 PDF 在 人工修正.json 中补上后用 --verify-only 重新生成")


class Library:
    def __init__(self):
        if config.LIBRARY_MISSING:
            from agent.mode import library_optional
            if not library_optional():
                raise config.LibraryMissingError(config.LIBRARY_MISSING_MESSAGE)
            self.catalog, self.records, self.by_prefix, self.by_code = [], {}, {}, {}
            self.replacement, self.figures = {}, {}
            return
        self.catalog = json.loads((LIB_DIR / "规范清单.json").read_text(encoding="utf-8"))
        self.records = kb.build_source_records(config.SOURCE_TXT.read_text(encoding="utf-8"))
        self.by_prefix = {c["记录ID前缀"]: c for c in self.catalog}
        self.by_code = {code_key(c["规范编号"])[0]: c for c in self.catalog}
        missing_prefixes = {c["记录ID前缀"] for c in self.catalog if c.get("本地已生成", True) is False}
        self.records = {rid: r for rid, r in self.records.items() if rid.split(".")[0] not in missing_prefixes}
        table = json.loads((LIB_DIR / "替代对照表.json").read_text(encoding="utf-8"))
        self.replacement = {(code_key(x["原规范编号"])[0], x["原条文号"]): x for x in table}
        self.figures = {}
        for c in self.catalog:
            if c.get("本地已生成", True) is False:
                continue
            p = LIB_DIR / c["目录"] / "图表" / "图表清单.json"
            if p.exists():
                for rid, e in json.loads(p.read_text(encoding="utf-8")).items():
                    self.figures[rid] = {**e, "_dir": c["目录"]}

    @cached_property
    def regulations(self):
        """健康检查只给来源与计数，不暴露路径或正文。"""
        source = ("未生成" if config.LIBRARY_MISSING else "示例" if any(c.get("生成方式") == "示例" for c in self.catalog) else
                  "本地生成" if any(c.get("生成方式") == "本地生成" for c in self.catalog) else "内部已校对")
        missing = [c for c in self.catalog if c.get("本地已生成", True) is False]
        return {"source": source, "books_total": len(self.catalog), "books_ready": len(self.catalog) - len(missing),
                "missing": [c["规范编号"] for c in missing],
                "missing_names": [c["规范名称"] for c in missing],
                "grades": {g: sum(r.get("文字差异待复核") == g for r in self.records.values()) for g in GRADES}}

    # ---------- 规范 ----------
    def resolve_standard(self, text):
        """返回 (规范清单项 或 None, 说明)。支持编号（可带可不带年份、空格、全角）或名称。"""
        if config.LIBRARY_MISSING:
            return None, config.LIBRARY_MISSING_MESSAGE
        raw = half(text).strip().strip("《》")
        num, year = code_key(raw)
        if num in self.by_code:
            std = self.by_code[num]
            # "版次年份"：同一版本的其他年份写法，如 GB 50016-2014（2018年版）也常写作 GB 50016-2018
            if year and year != code_key(std["规范编号"])[1] and year not in std.get("版次年份", []):
                return None, f"已收录的是 {std['规范编号']}，未收录 {raw} 这一版本"
            return std, ""
        name = re.sub(r"[《》\s]", "", raw)
        hits = [c for c in self.catalog if name and (name == c["规范名称"] or name in c["规范名称"] or c["规范名称"] in name)]
        if len(hits) == 1:
            return hits[0], ""
        if len(hits) > 1:
            return None, "名称对应多本规范：" + "、".join(f"{c['规范名称']}（{c['规范编号']}）" for c in hits)
        return None, f"规范库未收录“{raw}”"

    # ---------- 条文 ----------
    def clause_record(self, std, cid):
        """返回合并分段后的条文记录（dict）或 None。"""
        if std.get("本地已生成", True) is False:
            return None
        prefix = std["记录ID前缀"]
        rid = f"{prefix}.C.{cid}"
        if rid in self.records:
            return self.records[rid]
        parts = sorted(k for k in self.records if k.startswith(rid + ".PART"))
        if not parts:
            return None
        first = self.records[parts[0]]
        return {**first, "记录ID": rid, "分段": "1/1",
                "文字差异待复核": merged_grade([self.records[k] for k in parts]),
                "原文文字": "\n".join(self.records[k]["原文文字"] for k in parts),
                "PDF文件页码": ",".join(dict.fromkeys(p for k in parts for p in self.records[k]["PDF文件页码"].split(","))),
                "_parts": parts}

    def page_of(self, std, rec):
        """按规范清单的页码说明处理：有说明（如 D12 页码来自非官方版本）时不返回页码。"""
        return "" if std.get("页码说明") else rec.get("PDF文件页码", "")

    # ---------- 废止 ----------
    @staticmethod
    def deprecation(std, rec):
        """废止信息：整本已废止 / 全条废止 / 部分（款）废止 / 未废止。"""
        out = {"deprecated": False, "scope": "", "basis": "", "date": "", "note": ""}
        label = rec.get("强制性标注", "")
        if std["状态"] == "已废止":
            info = std.get("废止信息") or {}
            out.update(deprecated=True, scope="整本规范", basis=info.get("被哪本规范废止", ""),
                       date=info.get("自何日起", ""), note="整本规范已废止，不作为现行有效规范依据")
            return out
        p = re.match(r"第([0-9、]+)款原强制性条文已废止；依据(.+?)，自(\S+?)起", label)
        m = re.match(r"原强制性条文已废止；依据(.+?)，自(\S+?)起", label)
        if p:
            out.update(deprecated=True, scope=f"第{p.group(1)}款", basis=p.group(2), date=p.group(3),
                       note=f"本条第{p.group(1)}款原为强制性条文，已由{p.group(2)}自{p.group(3)}起废止")
            if "其余各款现行有效" in label:  # D13 写法：只有部分款是强条，其余款本来就不是强条（11/05）
                out["note"] += "；其余各款现行有效"
        elif m:
            out.update(deprecated=True, scope="全条", basis=m.group(1), date=m.group(2),
                       note=f"本条原为强制性条文，已由{m.group(1)}自{m.group(2)}起废止")
        return out

    def replacement_state(self, std, cid):
        """替代对照的状态：None（不在对照表中）/ "待项目开发者确认" / "确认无对应" / "有对应条文"。
        10/19 的三组条目没有"状态"字段，按对应条文是否为空认定（均已确认）。"""
        if isinstance(std, str):
            std, _ = self.resolve_standard(std)
        if not std or std.get("来源") == "个人":
            return None
        x = self.replacement.get((code_key(std["规范编号"])[0], norm_clause(cid or "")))
        if not x:
            return None
        if x.get("状态") == PENDING:
            return PENDING
        return "有对应条文" if x["对应条文"] else "确认无对应"

    def replacements(self, std, cid):
        """返回 (替代条文列表, 提示语)。列表项含规范编号、名称、条文号、原文。
        待项目开发者确认的条目（11/05，D13）：不给对应条文，也不给"未找到直接对应条文"的提示。"""
        x = self.replacement.get((code_key(std["规范编号"])[0], cid))
        if not x or x.get("状态") == PENDING:
            return [], ""
        if not x["对应条文"]:
            return [], "该强制性条文已废止，新规范中未找到直接对应条文"
        out = []
        for c in x["对应条文"]:
            new_std, _ = self.resolve_standard(c["规范编号"])
            rec = self.clause_record(new_std, c["条文号"]) if new_std else None
            # 11/07：替代条文的附图随替代条文给出（有附图的替代条文，附图与正常引用该条时一样展示）
            figs = (self.figure_paths(rec["记录ID"]) or [p for k in rec.get("_parts", []) for p in self.figure_paths(k)]) if rec else []
            item = {"standard_code": c["规范编号"], "standard_name": new_std["规范名称"] if new_std else "",
                    "clause_id": c["条文号"], "text": (rec or {}).get("原文文字", ""), "figures": figs,
                    **verification_fields(new_std, rec)}
            if new_std and new_std.get("本地已生成") is False:
                item["unavailable_note"] = (f"本地规范库未包含《{new_std['规范名称']}》（{c['规范编号']}），"
                                            "原文请查阅该规范")
            if c.get("部分对应"):  # 11/07：项目开发者确认为"部分对应"的替代条文（如 GB 50016 第 3.4.1 条 → GB 55037 第 3.1.3 条）
                item["partial"] = True
            out.append(item)
        return out, ""

    def deprecated_standards(self):
        """返回整本已废止规范的名称与编号列表（用于多轮对话原话/改写校验）。"""
        return [{"name": c["规范名称"], "code": c["规范编号"]}
                for c in self.catalog if c.get("状态") == "已废止"]

    def reverse_replacements(self, std, cid):
        """反查：给定现行条文（规范清单项或编号/名称 + 条文号），返回替代对照表中整条替代它的已废止旧条文列表。
        只包含状态已确认（含 10/19 未写状态字段的条目）、全条废止、非"部分对应"的条目；待项目开发者确认与确认无对应的不出。"""
        if isinstance(std, str):
            std, _ = self.resolve_standard(std)
        if not std or std.get("来源") == "个人" or std.get("状态") == "已废止":
            return []
        target_cid = norm_clause(cid or "")
        if not target_cid:
            return []
        target_num, target_year = code_key(std["规范编号"])
        out, seen = [], set()
        for x in self.replacement.values():
            if x.get("状态") not in (None, "", "已确认"):
                continue
            if x.get("废止范围") != "全条" or not x.get("对应条文"):
                continue
            matched = False
            for c in x["对应条文"]:
                if c.get("部分对应"):
                    continue
                c_num, c_year = code_key(c.get("规范编号", ""))
                if c_num != target_num:
                    continue
                if target_year and c_year and c_year != target_year:
                    continue
                if norm_clause(c.get("条文号", "")) == target_cid:
                    matched = True
                    break
            if not matched:
                continue
            old_std, _ = self.resolve_standard(x["原规范编号"])
            old_code = old_std["规范编号"] if old_std else x["原规范编号"]
            old_name = old_std["规范名称"] if old_std else x.get("原规范名称", "")
            old_cid = x["原条文号"]
            key = (code_key(old_code)[0], norm_clause(old_cid))
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "standard_code": old_code,
                "standard_name": old_name,
                "clause_id": old_cid,
                "scope": x.get("废止范围", ""),
                "basis": x.get("废止依据", ""),
                "date": x.get("废止日期", ""),
            })
        return out

    # ---------- 附图与附录 ----------
    def figure_paths(self, rid):
        e = self.figures.get(rid)
        if not e:
            return []
        out = []
        for it in e["图表"]:
            for s in it["截图"]:
                p = f"{e['_dir']}/{s['路径']}"
                if p not in out:
                    out.append(p)
        return out

    @cached_property
    def figure_owner_map(self):
        """截图路径 → 该表 / 图所属的条文号。来自图表清单里每个图表项的"所属条文"字段（数据层判断归属）：
        一条条文可以引用别条条文的表（如 GB 50067 第 4.2.2 条的附图是第 4.2.1 条的表 4.2.1）。"""
        out = {}
        for rid, e in self.figures.items():
            for it in e["图表"]:
                owner = (it.get("所属条文") or "").strip()
                if not owner:
                    continue
                for s in it["截图"]:
                    out.setdefault(f"{e['_dir']}/{s['路径']}", owner)
        return out

    def figure_info(self, std, paths):
        """每张附图的归属与时效：[{path, owner_clause, owner_source, abolished_no_match}]。
        owner_clause 优先取数据里的"所属条文"（owner_source = data）；数据里没有这张图时按附图文件名中的条文号处理（owner_source = filename）；
        都判断不出时 owner_clause 为空、不标注。abolished_no_match：所属条文的原强制性条文已废止且新规范无直接对应条文，表中数值仅供参考。"""
        out = []
        for p in paths:
            owner, src = self.figure_owner_map.get(p, ""), "data"
            if not owner:
                m = re.search(r"\.C\.([0-9A-Za-z]+(?:\.[0-9]+)*)_[0-9]+\.[a-z]+$", p)
                owner, src = (m.group(1), "filename") if m else ("", "")
            flag = False
            if owner and std:
                rec = self.clause_record(std, owner)
                if rec and self.deprecation(std, rec)["deprecated"]:
                    reps, note = self.replacements(std, owner)
                    flag = not reps and bool(note)
            out.append({"path": p, "owner_clause": owner, "owner_source": src, "abolished_no_match": flag})
        return out

    def non_table_text(self, rid):
        e = self.figures.get(rid)
        return e["非表格文字"] if e else None

    def figure_entry(self, rid):
        return self.figures.get(rid)

    def appendix_figures(self, std, letter):
        """附录 X 的全部截图（V0.1 不定位到行）：表号以"表X"开头的表格，或附录条文 X.x.x 的附图。"""
        prefix = std["记录ID前缀"] + "."
        out = []
        for rid, e in self.figures.items():
            if not rid.startswith(prefix):
                continue
            hit = any(re.match(rf"表{letter}(?![0-9A-Za-z])|表{letter}\.", it.get("编号") or "") for it in e["图表"])
            hit = hit or re.match(rf"{re.escape(prefix)}C\.{letter}\.", rid)
            if hit:
                for p in self.figure_paths(rid):
                    if p not in out:
                        out.append(p)
        return out

    def related_appendices(self, std, rec):
        """条文写有"按本规范附录X执行"一类引用时，返回 [{appendix, note, figures}]。"""
        out = []
        for letter in dict.fromkeys(APPENDIX_REF_RE.findall(re.sub(r"\s+", "", rec.get("原文文字", "")))):
            out.append({"appendix": f"附录{letter}", "note": f"相关要求见附录{letter}",
                        "figures": self.appendix_figures(std, letter)})
        return out

    def section_of(self, std, cid):
        """条文所在的节（无节时为章）：返回 (编号, 标题)，如 ("8.1", "一般规定")；附录条文返回附录。"""
        parts = cid.split(".")
        for ch in std["章节目录"]:
            if ch["编号"] == parts[0] or ch["编号"] == f"附录{parts[0]}":
                sec_no = ".".join(parts[:2])
                for sec in ch["节"]:
                    if sec["编号"] == sec_no:
                        return sec_no, sec["标题"]
                return ch["编号"], ch["标题"]
        return ".".join(parts[:2]), ""

    @cached_property
    def toc_entries(self):
        """章节目录展开为条目：[(规范清单项, 章, 节或None)]，供宽泛问题给目录用。"""
        out = []
        for c in self.catalog:
            if c.get("本地已生成", True) is False or not c["是否参与问答检索"]:
                continue
            for ch in c["章节目录"]:
                out.append((c, ch, None))
                for sec in ch["节"]:
                    out.append((c, ch, sec))
        return out


def official_library():
    global _lib
    with _lock:
        if _lib is None:
            _lib = Library()
        return _lib


# 个人规范库（10/28）：一次检索请求中，用户的可用个人库文件参与检索时，由 retrieval.personal.search.use() 设置为
# "官方库 + 该用户个人库"的组合库（retrieval.personal.search.CombinedLibrary）；没有设置时（检索范围为仅官方、用户没有可用文件、
# 或其他任何调用）get_library() 返回官方库本身，行为与个人库上线前完全相同。
_active = contextvars.ContextVar("personal_library", default=None)


def get_library():
    return _active.get() or official_library()


def reverse_notice_item(old, cur_code, cur_name, cur_cid):
    """构造反向废止提示的结构化条目与固定文案（由代码生成，不经模型）。"""
    text = (f"原《{old['standard_name']}》{old['standard_code']} 第 {old['clause_id']} 条已废止"
            f"（依据 {old['basis']}，自 {old['date']} 起），现由 {cur_code} 第 {cur_cid} 条替代。")
    return {
        "kind": "reverse",
        "standard_code": old["standard_code"],
        "standard_name": old["standard_name"],
        "clause_ids": [old["clause_id"]],
        "scope": old.get("scope") or "全条",
        "basis": old.get("basis", ""),
        "date": old.get("date", ""),
        "replacements": [{"standard_code": cur_code, "standard_name": cur_name, "clause_id": cur_cid}],
        "no_direct_match": False,
        "figures": [],
        "replacement_figures": [],
        "text": text,
    }
