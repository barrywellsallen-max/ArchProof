"""评分标准 v1.1–v1.4 的离线核对、降档、依据匹配和计分。"""
import argparse
import copy
import json
import re
import unicodedata
from collections import Counter
from fractions import Fraction
from pathlib import Path

from eval.llm_judge.prepare import ROOT, VERSION, SUPPORTED_VERSIONS, check_paths, digest, read_jsonl, stamp, write_jsonl

COVER = {"覆盖", "部分覆盖", "未覆盖"}
FAITH = {"支持", "部分支持", "不支持", "无法核对"}
PUNCT = str.maketrans({"，": ",", "。": ".", "；": ";", "：": ":", "！": "!", "？": "?",
                       "“": '"', "”": '"', "‘": "'", "’": "'", "、": ",", "（": "(", "）": ")"})


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).translate(PUNCT))


def quote_matches(quote, item, clauses):
    q = normalize(quote)
    return bool(q) and any(c.get("found") and q in normalize(c.get("text", ""))
                           for ref in item["refs"] if (c := clauses.get(ref)))


def clause_root(rid):
    """条级和其款级/分段归同一条；完整边界防止 4.1.1 误配 4.1.10。"""
    m = re.fullmatch(r"(D\d+\.C\.(?:\d+|[A-Z])\.\d+\.\d+)(?:[._](?:\d+|P\d+|PART\d+))*", rid)
    return m[1] if m else rid


def basis_match(point, selected, clauses, acceptable):
    cited = [clauses[ref] for item in selected for ref in item["refs"] if ref in clauses]
    ids = {c.get("record_id", "") for c in cited} - {""}
    basis = set(point["basis_record_ids"])
    if ids & basis:
        return True, "直接命中"
    if any(clause_root(a) == clause_root(b) for a in ids for b in basis):
        return True, "条款级等价"
    for a in acceptable:
        rid = a if isinstance(a, str) else a.get("记录ID", a.get("record_id", ""))
        if rid and rid in ids:
            return True, "可接受引用"
        if rid and any(clause_root(rid) == clause_root(b) for b in ids):
            return True, "可接受引用（条款级等价）"
        if isinstance(a, dict):
            code = a.get("规范编号", a.get("standard_code", ""))
            cid = a.get("条文号", a.get("clause_id", ""))
            if code and cid and any(normalize(code) == normalize(c.get("standard_code", ""))
                                   and normalize(cid) == normalize(c.get("clause_id", "")) for c in cited):
                return True, "可接受引用"
    return False, "依据不符"


def text_flags(text):
    # 规范编号、条号不算实质数值；保留长度、数量、比例、层数等。
    s = unicodedata.normalize("NFKC", text)
    s = re.sub(r"(?:GB|JGJ|GB/T)\s*\d+(?:-\d+)?|(?:第|表)\s*\d+(?:\.\d+)+(?:条)?", "", s)
    number = bool(re.search(r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十百千万两]+)\s*(?:m|mm|cm|hm|h|K|%|米|毫米|厘米|平方米|层|个|部|台|辆|年|小时|分钟|倍|人|:)" , s, re.I))
    time = bool(re.search(r"现行|废止|替代|实施|生效|失效|\d{4}[-年]\d{1,2}[-月]\d{1,2}", s))
    return number, time


def _ids(rows, key):
    return [r[key] for r in rows]


def validate(packet, judgment, standard_version=None):
    """结构无效不冒充语义未覆盖；编号失配和摘录失配另按规定降档。"""
    if not isinstance(judgment, dict):
        return "缺少判定"
    if standard_version and standard_version not in SUPPORTED_VERSIONS:
        return "评分标准版本无效"
    versions = (standard_version,) if standard_version else SUPPORTED_VERSIONS
    if judgment.get("qid") != packet["qid"] or judgment.get("standard_version") not in versions or not judgment.get("judge"):
        return "题号、版本或执行者字段无效"
    for field, enum, key, expected in (
        ("completeness", COVER, "idx", [] if packet["skip"]["completeness"] else _ids(packet["points"], "idx")),
        ("faithfulness", FAITH, "item", [] if packet["skip"]["faithfulness"] else packet["faithfulness_item_ids"]),
    ):
        rows = judgment.get(field)
        if not isinstance(rows, list) or len(rows) != len(expected):
            return f"{field} 条数不符"
        if any(not isinstance(r, dict) or not isinstance(r.get("verdict"), str)
               or r["verdict"] not in enum or key not in r for r in rows):
            return f"{field} 档位或标识无效"
        ids = _ids(rows, key)
        if any(type(i) not in (str, int) for i in ids) or len(set(ids)) != len(ids) or set(ids) != set(expected):
            return f"{field} 标识缺失、重复或不符"
        if any(not isinstance(r.get("reason"), str) or not r["reason"].strip() and r["verdict"] in ("部分覆盖", "部分支持", "无法核对") for r in rows):
            return f"{field} 缺少理由"
        if field == "completeness":
            for r in rows:
                refs = r.get("answer_items")
                if not isinstance(refs, list) or any(type(n) not in (str, int) for n in refs):
                    return "回答条目编号格式无效"
                if r["verdict"] == "未覆盖" and refs:
                    return "未覆盖的条目编号必须为空"
        elif any(not isinstance(r.get("quote"), str) or type(r.get("involves_number")) is not bool
                 or type(r.get("involves_time")) is not bool for r in rows):
            return "忠实度摘录或布尔字段无效"
    return ""


def verify(packet, judgment, standard_version=None):
    error = validate(packet, judgment, standard_version)
    if error:
        return {"qid": packet["qid"], "valid": False, "error": error}
    out = copy.deepcopy(judgment)
    out.update(valid=True, downgrades=[], basis=[])
    items = {i["n"]: i for i in packet["answer_items"]}
    final_ids = set(packet["completeness_item_ids"])
    points = {p["idx"]: p for p in packet["points"]}
    for row in out["completeness"]:
        row["original_verdict"] = row["verdict"]
        if row["verdict"] != "未覆盖" and (not row["answer_items"] or any(n not in final_ids or n not in items for n in row["answer_items"])):
            out["downgrades"].append({"dimension": "完整性", "id": row["idx"], "from": row["verdict"], "to": "未覆盖", "reason": "条目编号无效"})
            row["verdict"] = "未覆盖"
        point = points[row["idx"]]
        if row["verdict"] != "未覆盖" and point["basis_record_ids"]:
            ok, kind = basis_match(point, [items[n] for n in row["answer_items"]], packet["clauses"], packet.get("acceptable_citations", []))
            out["basis"].append({"idx": row["idx"], "correct": ok, "match": kind, "verdict": row["verdict"]})
    for row in out["faithfulness"]:
        row["original_verdict"] = row["verdict"]
        item = items[row["item"]]
        if row["verdict"] in ("支持", "部分支持") and not quote_matches(row["quote"], item, packet["clauses"]):
            target = "部分支持" if row["verdict"] == "支持" else "不支持"
            out["downgrades"].append({"dimension": "忠实度", "id": row["item"], "from": row["verdict"], "to": target, "reason": "摘录不符"})
            row["verdict"] = target
        number, time = text_flags(item["text"])
        row["effective_number"] = number or row["involves_number"]
        row["effective_time"] = time or row["involves_time"]
        row["bottom_line"] = row["verdict"] == "不支持" and (row["effective_number"] or row["effective_time"])
    return out


def ratio(n, d):
    return float(Fraction(n, d)) if d else None


def score(packets, judgments, standard_version=None):
    if not packets or len({p["qid"] for p in packets}) != len(packets):
        raise ValueError("输入包为空或题号重复")
    counts = Counter(j.get("qid") for j in judgments)
    extras = set(counts) - {p["qid"] for p in packets}
    if extras:
        raise ValueError(f"判定文件包含范围外题号：{sorted(extras)}")
    mapping = {j["qid"]: j for j in judgments}
    checked = [verify(p, mapping.get(p["qid"]) if counts[p["qid"]] == 1 else None, standard_version) for p in packets]
    invalid = [r for r in checked if not r["valid"]]
    valid = [r for r in checked if r["valid"]]
    topic_scores = []
    for r in valid:
        c = Counter(x["verdict"] for x in r["completeness"])
        if r["completeness"]:
            value = Fraction(2 * c["覆盖"] + c["部分覆盖"], 2 * len(r["completeness"]))
            topic_scores.append(value)
            r["completeness_score"] = float(value)
        else:
            r["completeness_score"] = None
    basis = [b for r in valid for b in r["basis"]]
    faith = [f for r in valid for f in r["faithfulness"]]
    fc = Counter(f["verdict"] for f in faith)
    den = len(faith) - fc["无法核对"]
    summary = {"run_valid": len(invalid) / len(packets) <= .05, "total_questions": len(packets), "invalid_questions": len(invalid),
               "completeness": float(sum(topic_scores) / len(topic_scores)) if topic_scores else None,
               "completeness_questions": len(topic_scores), "fully_covered_questions": sum(x == 1 for x in topic_scores),
               "fully_covered_ratio": ratio(sum(x == 1 for x in topic_scores), len(topic_scores)),
               "basis_correct": ratio(sum(x["correct"] for x in basis), len(basis)),
               "basis_numerator": sum(x["correct"] for x in basis), "basis_denominator": len(basis),
               "basis_questions": sum(bool(r["basis"]) for r in valid),
               "clause_part_matches": sum("条款级等价" in x["match"] for x in basis),
               "faithfulness": ratio(fc["支持"], den), "faithfulness_wide": ratio(2 * fc["支持"] + fc["部分支持"], 2 * den),
               "faithfulness_questions": sum(bool(r["faithfulness"]) for r in valid),
               "faithfulness_denominator": den, "faithfulness_counts": dict(fc), "unverifiable_ratio": ratio(fc["无法核对"], len(faith)),
               "bottom_line_count": sum(f["bottom_line"] for f in faith), "downgrade_count": sum(len(r["downgrades"]) for r in valid)}
    return summary, checked


def pct(value):
    return "N/A（分母为0）" if value is None else f"{value:.2%}"


def render_report(packets, checked, summary, meta):
    lines = ["# LLM 评分报告：离线核对计分", "", f"- 评分标准：{meta.get('standard_version', VERSION)}",
             f"- 执行者：{meta['judge']}", f"- 原始回答：{meta['raw']}",
             f"- 输入包：{meta['input']}", f"- 原始判定：{meta['judgments']}",
             f"- 原始判定 SHA256：`{meta['judgment_sha256']}`", f"- 输入包 SHA256：`{meta['input_sha256']}`",
             "- JSON/JSONL哈希按LF换行规范化计算，避免Git在Windows转换换行造成误报。",
             "- 本次只评指定输入包，不计算另一运行及两次平均，不更新基线。",
             "- 原始判定先完整落盘，再运行核对计分；核对结果另存，原始判定不覆写。",
             "- 本工具不读取人工标注；评分员是否盲评应由对应评分任务如实记录。",
             ("- 只按输入包回答条目评分；v1.4 废止说明与替代原文参与完整性，CLARIFY 不参与。" if meta.get("standard_version", VERSION) == VERSION else "- 只按输入包的回答条目评分；v1.3 查询题使用编号为“原文”的查询返回正文。"),
             ("- v1.4 新增废止类条目不参与忠实度；各题适用范围见下列跳过原因。" if meta.get("standard_version", VERSION) == VERSION else "- 废止提示等代码模板文字已在准备输入时排除；各题适用范围见下列跳过原因。"), "",
             f"评分有效性：{'有效' if summary['run_valid'] else '作废：无效判定超过5%，下列仅为诊断值，须重判'}；无效判定 {summary['invalid_questions']}/{summary['total_questions']}。", "",
             "| 指标 | 数值 | 分母及参与题数 |", "|---|---:|---|",
             f"| 要点完整性（逐题等权） | {pct(summary['completeness'])} | {summary['completeness_questions']}题 |",
             f"| 全部覆盖题占比 | {pct(summary['fully_covered_ratio'])} | {summary['fully_covered_questions']}/{summary['completeness_questions']}题 |",
             f"| 依据正确 | {pct(summary['basis_correct'])} | {summary['basis_numerator']}/{summary['basis_denominator']}要点，{summary['basis_questions']}题 |",
             f"| 忠实度（严格） | {pct(summary['faithfulness'])} | {summary['faithfulness_counts'].get('支持',0)}/{summary['faithfulness_denominator']}条，{summary['faithfulness_questions']}题 |",
             f"| 忠实度（宽口径） | {pct(summary['faithfulness_wide'])} | 同上分母 |",
             f"| 无法核对占比 | {pct(summary['unverifiable_ratio'])} | 全部忠实度条目 |", "",
             f"条款级等价命中：{summary['clause_part_matches']}；数值/时效不支持：{summary['bottom_line_count']}；自动降档：{summary['downgrade_count']}。", "",
             "## 跳过与无效判定", ""]
    for p, r in zip(packets, checked):
        if not r["valid"]:
            lines.append(f"- {p['qid']}：判定无效，{r['error']}")
        elif any(p["skip"][k] for k in ("completeness", "faithfulness")):
            lines.append(f"- {p['qid']}：{p['skip']['reason']}")
    for title, field, wanted in [("部分覆盖与未覆盖", "completeness", {"部分覆盖", "未覆盖"}),
                                  ("部分支持、不支持与无法核对", "faithfulness", {"部分支持", "不支持", "无法核对"})]:
        lines += ["", f"## {title}", ""]
        found = False
        for r in checked:
            if not r["valid"]:
                continue
            for row in r[field]:
                if row["verdict"] in wanted:
                    found = True
                    key = row.get("idx", row.get("item"))
                    lines.append(f"- {r['qid']} {'要点' if field == 'completeness' else '条目'} {key}：**{row['verdict']}**。{row['reason']}"
                                 + (f"（原判{row['original_verdict']}，自动降档见下。）" if row['original_verdict'] != row['verdict'] else ""))
        if not found:
            lines.append("无。")
    lines += ["", "## 依据不符、底线项与全部降档", ""]
    alerts = []
    for r in checked:
        if not r["valid"]:
            continue
        for b in r["basis"]:
            if not b["correct"]:
                alerts.append(f"- {r['qid']} 要点 {b['idx']}：{b['verdict']}但依据不符。")
        for f in r["faithfulness"]:
            if f["bottom_line"]:
                alerts.append(f"- {r['qid']} 条目 {f['item']}：数值/时效不支持；{f['reason']}")
        for d in r["downgrades"]:
            alerts.append(f"- {r['qid']} {d['dimension']} {d['id']}：{d['from']} → {d['to']}；{d['reason']}。")
    lines += alerts or ["无依据不符、无数值/时效不支持、无自动降档。"]
    lines += ["", "## 逐题完整性", "", "| 题号 | 得分 |", "|---|---:|"]
    for r in checked:
        lines.append(f"| {r['qid']} | {pct(r.get('completeness_score')) if r['valid'] else '判定无效'} |")
    return "\n".join(lines) + "\n"


def write_excel(path, packets, checked, summary):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = "汇总"
    ws.append(["字段", "值"])
    for k, v in summary.items():
        ws.append([k, json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v])
    comp = wb.create_sheet("要点明细")
    comp.append(["题号", "要点", "参考要点", "原判定", "核对后", "回答条目", "理由", "依据正确", "匹配方式"])
    faith = wb.create_sheet("忠实度明细")
    faith.append(["题号", "条目", "回答", "原判定", "核对后", "原文摘录", "理由", "涉及数值", "涉及时效", "底线项"])
    down = wb.create_sheet("降档与无效")
    down.append(["题号", "类型", "标识", "原判", "核对后", "原因"])
    for p, r in zip(packets, checked):
        if not r["valid"]:
            down.append([p["qid"], "判定无效", "", "", "", r["error"]])
            continue
        points, items = {x["idx"]: x for x in p["points"]}, {x["n"]: x for x in p["answer_items"]}
        bases = {b["idx"]: b for b in r["basis"]}
        for c in r["completeness"]:
            b = bases.get(c["idx"], {})
            comp.append([p["qid"], c["idx"], points[c["idx"]]["text"], c["original_verdict"], c["verdict"],
                         json.dumps(c["answer_items"], ensure_ascii=False), c["reason"], b.get("correct"), b.get("match", "不参与")])
        for f in r["faithfulness"]:
            faith.append([p["qid"], f["item"], items[f["item"]]["text"], f["original_verdict"], f["verdict"], f["quote"], f["reason"],
                          f["effective_number"], f["effective_time"], f["bottom_line"]])
        for d in r["downgrades"]:
            down.append([p["qid"], d["dimension"], d["id"], d["from"], d["to"], d["reason"]])
    for sheet in wb:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="24476A")
        for col in range(1, sheet.max_column + 1):
            sheet.column_dimensions[get_column_letter(col)].width = 58 if col in (3, 6, 7) else 22
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if isinstance(cell.value, str) and cell.value.startswith(("=", "+", "-", "@")):
                    cell.data_type = "s"
        sheet.sheet_view.zoomScale = 85
    wb.save(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, required=True)
    ap.add_argument("--judgments", type=Path, required=True)
    ap.add_argument("--output-dir", type=Path, default=ROOT / "eval/results")
    ap.add_argument("--test-set", action="store_true", help="独立测试集评分会话；输入与输出必须在仓库外")
    a = ap.parse_args()
    check_paths(a.input, a.input.with_suffix(".meta.json"), a.judgments, a.output_dir, test_set=a.test_set)
    packets, judgments = read_jsonl(a.input, test_set=a.test_set), read_jsonl(a.judgments, test_set=a.test_set)
    source = json.loads(a.input.with_suffix(".meta.json").read_text(encoding="utf-8"))
    if source.get("set_kind") == "test" and not a.test_set:
        raise ValueError("测试集输入包必须显式使用 --test-set")
    if source["input_sha256"] != digest(a.input):
        raise ValueError("输入包哈希与准备记录不符")
    if source["standard_version"] not in SUPPORTED_VERSIONS:
        raise ValueError("输入包评分标准版本无效")
    summary, checked = score(packets, judgments, source["standard_version"])
    meta = {"judge": "；".join(sorted({j["judge"] for j in judgments if j.get("judge")})), "raw": source["raw"],
            "input": a.input.name, "judgments": a.judgments.name, "judgment_sha256": digest(a.judgments), "input_sha256": digest(a.input),
            "standard_version": source["standard_version"]}
    meta["set_kind"] = source.get("set_kind", "dev")
    meta["run"] = source.get("run")
    suffix = f"{a.input.stem}_{stamp()}"
    a.output_dir.mkdir(parents=True, exist_ok=True)
    report = a.output_dir / f"LLM评分报告_{suffix}.md"
    report.write_text(render_report(packets, checked, summary, meta), encoding="utf-8")
    checked_path = a.output_dir / f"LLM评分核对_{suffix}.jsonl"
    write_jsonl(checked_path, checked, test_set=a.test_set)
    meta["checked_sha256"] = digest(checked_path)
    write_excel(a.output_dir / f"LLM评分明细_{suffix}.xlsx", packets, checked, summary)
    (a.output_dir / f"LLM评分汇总_{suffix}.json").write_text(json.dumps({"metadata": meta, "metrics": summary}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(report)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
