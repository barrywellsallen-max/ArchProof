# -*- coding: utf-8 -*-
"""规范库：按规范分目录存储校对库 + 规范清单 + 替代对照表。

目录结构（retrieval_migration/v2/规范库/）：
  规范清单.json            每本规范一项（名称、编号、记录 ID 前缀、状态、废止信息、是否参与检索、页码说明、章节目录）
  替代对照表.json
  <去空格规范编号>/校对库.txt     记录格式与原校对库一致（字段 + 原文文字，<<<CLAUSE>>> 分隔）
  <去空格规范编号>/图表/          附图截图与 图表清单.json
不再手工维护合并版校对库；需要合并文件时由 build_kb.py 自动生成。

本模块两个用途：
- python -m retrieval.v2tools.store：由 reviewed_records.json（审核写回结果）首次生成规范库。
  规范库建立后它就是唯一数据源（之后的修正如 fix_20261020 直接改规范库），重跑会覆盖这些修正，
  因此规范库已存在时拒绝运行，确需重建时加 --force；
- load_library()：读规范清单与各目录，供 build_kb.py 与其他代码使用。
"""
import json
import re
import shutil

from retrieval import kb
from retrieval.v2tools import common, mandatory
from retrieval.v2tools.ocr import V2_DIR

LIB = V2_DIR / "规范库"
CATALOG = LIB / "规范清单.json"
REPLACEMENT = LIB / "替代对照表.json"


def dir_name(code):
    return re.sub(r"\s+", "", code)


def std_dir(code, lib=None):
    return (lib or LIB) / dir_name(code)


def std_path(std, lib=None):
    """规范清单项对应的目录：取清单的"目录"字段（D13 的规范编号带"（2018年版）"，目录是 GB50016-2014）。
    其余规范的"目录"都等于 dir_name(规范编号)，结果与 std_dir 相同。"""
    return (lib or LIB) / (std.get("目录") or dir_name(std["规范编号"]))


# ---------- 读 ----------

def load_catalog(lib=None):
    return json.loads(((lib or LIB) / "规范清单.json").read_text(encoding="utf-8"))


def load_library(only_searchable=False, lib=None):
    """返回 (规范清单, 有序记录字典)。记录按清单顺序、目录内顺序排列。lib：规范库根目录，默认 v2/规范库。"""
    catalog = load_catalog(lib)
    records = {}
    for std in catalog:
        if std.get("本地已生成", True) is False:
            continue
        if only_searchable and not std["是否参与问答检索"]:
            continue
        text = (std_path(std, lib) / "校对库.txt").read_text(encoding="utf-8")
        for rid, rec in kb.build_source_records(text).items():
            if rid in records:
                raise ValueError(f"记录ID 重复：{rid}")
            records[rid] = rec
    return catalog, records


def merged_text(records):
    return "\n<<<CLAUSE>>>\n\n".join(common.serialize_record(r) for r in records.values())


def write_std(code, recs):
    d = std_dir(code)
    d.mkdir(parents=True, exist_ok=True)
    (d / "校对库.txt").write_text(merged_text(recs), encoding="utf-8")


# ---------- 章节目录 ----------

def headings(recs):
    """按顺序解析有效的章、节标题，返回 [(记录ID, 级别, 编号, 标题)]。
    编号须连续：章号只能比当前章大 1–2（允许个别章标题缺失）；节号须属于当前章。
    这样可排除被误标为标题的表格行（如 GB 50352 的"7 月平均相对湿度＜50%…"）。"""
    out, chapter = [], 0
    for rid, r in recs.items():
        text = r["原文文字"].strip()
        first = text.splitlines()[0].strip() if text else ""
        a = re.match(r"(附录\s*[A-Z])\s*(\S.*)", first)
        if r["资料类型"] == "附录或文后资料":
            if a and not any(x[2] == a.group(1).replace(" ", "") for x in out):
                out.append((rid, "章", a.group(1).replace(" ", ""), a.group(2).strip()))
            continue
        if r["资料类型"] != "章节标题":
            continue
        if a:
            out.append((rid, "章", a.group(1).replace(" ", ""), a.group(2).strip()))
            chapter = 10 ** 6  # 进入附录后不再接受数字章
            continue
        m = re.fullmatch(r"([0-9]+)(?:\.([0-9]+))?\s*([一-鿿].*)", first)
        if not m or re.search(r"[0-9.]{3,}\s*[0-9]|[%＜＞<>]", m.group(3)):
            continue
        n = int(m.group(1))
        if m.group(2) is None and chapter < n <= chapter + 2:
            chapter = n
            out.append((rid, "章", str(n), m.group(3).strip()))
        elif m.group(2) is not None and n == chapter:
            out.append((rid, "节", f"{n}.{m.group(2)}", m.group(3).strip()))
    return out


def toc(recs):
    """章、节两级目录：编号 + 标题。"""
    tree = []
    for rid, level, num, title in headings(recs):
        if level == "章":
            tree.append({"编号": num, "标题": title, "记录ID": rid, "节": []})
        elif tree:
            tree[-1]["节"].append({"编号": num, "标题": title, "记录ID": rid})
    return tree


SUBHEAD_RE = re.compile(r"[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\s*[一-鿿、]{2,15}")
TAIL_SUBHEAD_RE = re.compile(r"[。；]\s*((?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|IX|IV|V?I{1,3}|V|X)\s*[一-鿿、]{2,15})$")


def split_subheadings(records, log):
    """条文记录末尾混入的罗马数字小节标题（如 GB 55021"Ⅱ置换混凝土法"）移出为章节标题记录（拆标题规则，已认可）。"""
    out, n = {}, 0
    for rid, r in records.items():
        out[rid] = r
        if r["资料类型"] not in ("规范条文", "附录条文"):
            continue
        text = r["原文文字"].rstrip()
        lines = text.splitlines()
        tail = TAIL_SUBHEAD_RE.search(text)  # 同一行句号后紧跟的小节标题（罗马数字可能被识别为半角 IV、V）
        if len(lines) > 1 and SUBHEAD_RE.fullmatch(lines[-1].strip()):
            sub = lines[-1].strip()
            r["原文文字"] = "\n".join(lines[:-1])
        elif tail:
            sub = tail.group(1).strip()
            r["原文文字"] = text[:tail.start(1)].rstrip()
        else:
            continue
        if True:
            page = re.findall(r"\d+", r["PDF文件页码"])[-1]
            hid = f"{rid[:3]}.HEADING.{rid[:3]}_{int(page):03d}_SUB{n + 1}"
            out[hid] = {**r, "记录ID": hid, "资料类型": "章节标题", "条文号": "无", "PDF文件页码": page,
                        "分段": "1/1", "表格或公式版面": "普通文字", "强制性标注": "非编号条文，不单独认定强制性",
                        "替代条文": "无", "附图": "无", "原文文字": sub}
            log.setdefault(rid, []).append({"修正前": sub, "修正后": "", "依据": "拆标题规则（小节标题独占一行）",
                                            "类型": ["混入小节标题"]})
            log.setdefault(hid, []).append({"修正前": "", "修正后": sub, "依据": "拆标题规则（小节标题独占一行）",
                                            "类型": ["从上一条记录末尾拆出的小节标题"]})
            n += 1
    return out, n


# ---------- 首次生成 ----------

def abolish_info():
    """各规范被通用规范部分废止强制性条文的信息（据所附 docx）。"""
    out = {}
    for code in ("GB50096-2011", "GB50352-2019", "GB50067-2014"):
        new_code, date, items = mandatory.abolished_list(code)
        out[code] = {"被哪本规范废止": new_code, "自何日起": date, "范围": "部分强制性条文",
                     "废止条款数": len(items)}
    return out


def main():
    import sys
    if CATALOG.exists() and "--force" not in sys.argv:
        raise SystemExit("规范库已存在，它是唯一数据源；重跑会覆盖之后在规范库中做的修正。确需从 reviewed_records.json 重建请加 --force")
    records = json.loads((V2_DIR / "reviewed_records.json").read_text(encoding="utf-8"))
    log_p = V2_DIR / "校对库_v2_修正记录.json"
    log = json.loads(log_p.read_text(encoding="utf-8"))
    log = {k: [x for x in v if "拆标题规则" not in x["依据"]] for k, v in log.items()}  # 重跑时不重复记录
    log = {k: v for k, v in log.items() if v}
    records, n_sub = split_subheadings(records, log)
    log_p.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    print("拆出小节标题", n_sub)
    abol = abolish_info()
    by_doc = {}
    for rid, r in records.items():
        r["原文文字"] = common.unify_std_codes(r["原文文字"])
        by_doc.setdefault(rid[:3], {})[rid] = r
    if LIB.exists():
        for p in LIB.glob("*/校对库.txt"):
            p.unlink()
    catalog = []
    for doc in sorted(by_doc):
        recs = by_doc[doc]
        first = next(iter(recs.values()))
        code = first["规范编号"]
        write_std(code, recs)
        abolished = first["源文件状态"].startswith("已废止")
        item = {"规范名称": first["规范名称"], "规范编号": code, "记录ID前缀": doc, "目录": dir_name(code),
                "状态": "已废止" if abolished else "现行有效", "实施日期": first["实施日期"],
                "废止信息": None, "是否参与问答检索": not abolished, "页码说明": "",
                "记录数": len(recs), "章节目录": toc(recs)}
        if abolished:
            item["废止信息"] = {"被哪本规范废止": "所附Word未注明", "自何日起": "所附Word未注明", "范围": "整本",
                            "说明": "版本时效性校验样本；不参与问答检索，仍可通过条文精确查询查到"}
        elif dir_name(code) in abol:
            item["废止信息"] = abol[dir_name(code)]
        if doc == "D12":
            item["页码说明"] = "页码来自非官方版本（PDF 页眉为“Page x of 50”，由网页阅读器打印生成），与正式出版物不一致；界面展示时不显示页码"
        catalog.append(item)
    LIB.mkdir(parents=True, exist_ok=True)
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.copyfile(V2_DIR / "替代对照表.json", REPLACEMENT)
    for c in catalog:
        print(c["记录ID前缀"], c["目录"], c["状态"], c["是否参与问答检索"], c["记录数"],
              "章", len(c["章节目录"]), "节", sum(len(x["节"]) for x in c["章节目录"]))


if __name__ == "__main__":
    main()
