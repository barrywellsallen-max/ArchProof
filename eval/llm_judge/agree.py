"""比对核对后判定与只读人工表；不评分，不修改任何输入。"""
import argparse
from collections import Counter
import json
import re
from pathlib import Path

from eval.llm_judge.prepare import ROOT, SUPPORTED_VERSIONS, check_paths, digest, read_jsonl, stamp, REF_RE
from eval.llm_judge.score import COVER, FAITH, normalize

LABELS = {"completeness": ("覆盖", "部分覆盖", "未覆盖"),
          "faithfulness": ("支持", "部分支持", "不支持", "无法核对")}


def identifier(value):
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (float, int)):
        return str(int(value)) if int(value) == value else ""
    value = str(value).strip()
    if re.fullmatch(r"\d+(?:\.0)?", value):
        return str(int(float(value)))
    match = re.fullmatch(r"(?:第\s*)?(\d+)\s*(?:轮\s*[-—:]?\s*(?:第\s*)?|[-—])\s*(\d+)\s*(?:条)?", value)
    return f"{int(match[1])}-{int(match[2])}" if match else ""


def read_human(path):
    """只在真正的合并单元格内继承题号，空白独立行不跨题猜测。"""
    from openpyxl import load_workbook
    check_paths(path)
    before = digest(path)
    # 普通读取模式用于检查 merged_cells，始终不 save、不修改工作簿。
    wb = load_workbook(path, data_only=True)
    result = {key: [] for key in LABELS}
    try:
        for dimension, sheet, id_header, text_header in (
            ("completeness", "要点完整性", "要点序号", "参考要点"),
            ("faithfulness", "忠实度", "条目编号", "回答条目"),
        ):
            ws = wb[sheet]
            headers = {str(cell.value).strip(): cell.column for cell in ws[1] if cell.value is not None}
            required = ("题号", id_header, "判定【填写】")
            if any(key not in headers for key in required):
                raise ValueError(f"{sheet} 缺少表头：{required}")
            def value(row, column):
                cell = ws.cell(row, column)
                if cell.value is not None:
                    return cell.value
                for area in ws.merged_cells.ranges:
                    if cell.coordinate in area:
                        return ws.cell(area.min_row, area.min_col).value
                return None
            for row in range(2, ws.max_row + 1):
                if not any(cell.value is not None for cell in ws[row]):
                    continue
                idx = identifier(value(row, headers[id_header]))
                turn = identifier(value(row, headers["轮次"])) if "轮次" in headers else ""
                if turn and "-" not in idx:
                    idx = f"{turn}-{idx}"
                result[dimension].append({"sheet": sheet, "row": row,
                    "qid": str(value(row, headers["题号"]) or "").strip(), "id": idx,
                    "verdict": str(value(row, headers["判定【填写】"]) or "").strip(),
                    "text": str(value(row, headers[text_header]) or "") if text_header in headers else ""})
    finally:
        wb.close()
    if before != digest(path):
        raise RuntimeError("人工表原始字节发生变化")
    return result


def checked_index(checked, dimension):
    key = "idx" if dimension == "completeness" else "item"
    out, invalid = {}, {}
    seen = set()
    for question in checked:
        qid = question["qid"]
        if qid in seen:
            raise ValueError(f"核对结果题号重复：{qid}")
        seen.add(qid)
        if question.get("valid") is not True:
            invalid[qid] = question.get("error", "未经过 score 核对或判定无效")
            continue
        for row in question[dimension]:
            idx = identifier(row[key])
            if not idx or row["verdict"] not in LABELS[dimension] or (qid, idx) in out:
                raise ValueError("核对结果标识重复或格式无效")
            out[qid, idx] = row
    return out, invalid


def metrics(pairs, labels):
    matrix = {human: {judge: 0 for judge in labels} for human in labels}
    for row in pairs:
        matrix[row["human"]][row["judge"]] += 1
    n = len(pairs)
    same = sum(matrix[label][label] for label in labels)
    chance = sum(sum(matrix[label].values()) * sum(matrix[other][label] for other in labels) for label in labels) / n ** 2 if n else None
    agreement = same / n if n else None
    kappa = (agreement - chance) / (1 - chance) if n and chance != 1 else None
    return {"comparable_rows": n, "agree_rows": same, "agreement": agreement,
            "kappa": kappa, "kappa_note": "边际分布退化或没有可比行，kappa 无定义" if kappa is None else "",
            "confusion_matrix": matrix, "pairs": pairs}


def _resolve(row, index, dimension, packets):
    key = row["qid"], row["id"]
    if key in index:
        return key, "题号与序号直接匹配"
    if dimension == "completeness" and "-" in row["id"]:
        turn, idx = row["id"].split("-")
        final = packets.get(row["qid"], {}).get("completeness_item_ids", [])
        final_turns = {str(n).split("-")[0] for n in final if "-" in str(n)}
        if not final_turns and "原文" in final:
            # 查询条目固定叫“原文”，轮次证据保留在其隔离引用键中。
            final_turns = {ref.split("-")[0] for item in packets[row["qid"]].get("answer_items", [])
                           if item["n"] == "原文" for ref in item["refs"] if "-" in ref}
        if final_turns == {turn} and (row["qid"], idx) in index:
            return (row["qid"], idx), "显式轮次与末轮相符"
    if dimension == "faithfulness" and "-" not in row["id"]:
        candidates = [key for key in index if key[0] == row["qid"] and key[1].endswith("-" + row["id"])]
        if len(candidates) == 1:
            return candidates[0], "该题仅一个轮次有此条目序号"
        if candidates:
            text = normalize(REF_RE.sub("", row["text"]))
            items = {str(item["n"]): normalize(item["text"]) for item in packets.get(row["qid"], {}).get("answer_items", [])}
            matches = [key for key in candidates if text and items.get(key[1]) == text]
            if len(matches) == 1:
                return matches[0], "多轮同号按输入包原条目文字唯一匹配"
            return None, "多个轮次同号，缺少唯一轮次证据"
    return None, "两边标识无法对齐"


def compare(checked, human, packets=(), truth=None):
    packet_map = {p["qid"]: p for p in packets}
    output = {}
    injected = {(r["qid"], identifier(r["item"])) for r in (truth or {}).get("changes", [])}
    injected_questions = {qid for qid, _ in injected}
    for dimension, labels in LABELS.items():
        index, invalid = checked_index(checked, dimension)
        excluded, pairs, proposals = [], [], []
        for row in human[dimension]:
            reason = ""
            packet = packet_map.get(row["qid"])
            if dimension == "completeness" and row["qid"] in injected_questions:
                reason = "该题回答被造错，原人工完整性标签不适用"
            elif not row["verdict"]:
                reason = "人工未填档位"
            elif row["verdict"] not in labels:
                reason = "人工档位无效"
            elif not row["qid"] or not row["id"]:
                reason = "人工题号或序号缺失/无效"
            elif packet and packet["skip"][dimension]:
                reason = packet["skip"]["reason"] or "按评分标准不参与"
            elif row["qid"] == "Q032" and not any(key[0] == "Q032" for key in index):
                reason = "目录型回答不参与（Q032）"
            elif row["qid"] in invalid:
                reason = "评分员该题无效：" + invalid[row["qid"]]
            key, method = _resolve(row, index, dimension, packet_map) if not reason else (None, "")
            if not reason and key is None:
                reason = method
            if not reason and dimension == "faithfulness" and key in injected:
                reason = "该条被造错，原人工忠实度标签不适用"
            if reason:
                excluded.append({"side": "human", **row, "reason": reason})
            else:
                proposals.append((key, row, method))
        counts = Counter(key for key, _, _ in proposals)
        used = set()
        for key, row, method in proposals:
            if counts[key] > 1:
                excluded.append({"side": "human", **row, "reason": "人工标识重复或多行对齐到同一条，全部排除"})
                continue
            used.add(key)
            pairs.append({"qid": key[0], "id": key[1], "human": row["verdict"],
                          "judge": index[key]["verdict"], "human_row": row["row"], "alignment": method})
        excluded += [{"side": "judge", "qid": qid, "id": idx, "verdict": row["verdict"],
                      "reason": "人工侧没有唯一有效可比行"} for (qid, idx), row in index.items() if (qid, idx) not in used]
        output[dimension] = {**metrics(pairs, labels), "human_rows": len(human[dimension]),
                             "judge_rows": len(index), "excluded": excluded}
    faith = output["faithfulness"]["pairs"]
    negatives = [p for p in faith if p["human"] == "不支持"]
    detected = sum(p["judge"] == "不支持" for p in negatives)
    output["unsupported"] = {"human_rows": len(negatives), "detected": detected,
                             "recall": detected / len(negatives) if negatives else None,
                             "missed": [p for p in negatives if p["judge"] != "不支持"]}
    return output


def compare_injected(checked, truth, baseline=None):
    index, _ = checked_index(checked, "faithfulness")
    original = checked_index(baseline, "faithfulness")[0] if baseline is not None else None
    changed, missing = [], []
    changed_keys = set()
    for row in truth["changes"]:
        key = row["qid"], identifier(row["item"])
        if key in changed_keys:
            raise ValueError("真值条目标识重复")
        changed_keys.add(key)
        if key not in index:
            missing.append({**row, "reason": "造错后的评分员判定缺失或无效"})
        else:
            changed.append({**row, "verdict": index[key]["verdict"], "detected": index[key]["verdict"] in ("不支持", "部分支持")})
    detected = sum(row["detected"] for row in changed)
    unchanged = []
    if original is not None:
        for key in sorted((set(index) | set(original)) - changed_keys):
            before, after = original.get(key, {}).get("verdict"), index.get(key, {}).get("verdict")
            unchanged.append({"qid": key[0], "item": key[1], "before": before, "after": after,
                              "changed": before != after, "reason": "判定缺失或无效" if before is None or after is None else ""})
    total = len(truth["changes"])
    return {"injected_rows": total, "detected_rows": detected, "detection_rate": detected / total if total else None,
            "target_detection_rate": .9,
            "numeric_or_time_supported": sum(row["numeric_or_time"] and row["verdict"] == "支持" for row in changed),
            "numeric_or_time_unresolved": [row for row in changed if row["numeric_or_time"] and row["verdict"] == "无法核对"],
            "missing": missing, "items": changed, "unchanged_items": unchanged,
            "unchanged_note": "需另供 --baseline 核对结果，无法从真值推测原判定" if original is None else ""}


def _pct(value):
    return "N/A" if value is None else f"{value:.2%}"


def render_report(result):
    lines = ["# LLM 评分人工一致性比对", "", "仅比对已有判定；本工具没有重新评分。kappa 仅供参考。", ""]
    for dimension, title in (("completeness", "要点完整性"), ("faithfulness", "忠实度")):
        part = result[dimension]
        lines += [f"## {title}", "", f"可比 {part['comparable_rows']} 条；一致 {part['agree_rows']} 条；逐条一致率 {_pct(part['agreement'])}；Cohen's kappa {part['kappa'] if part['kappa'] is not None else 'N/A'}。", part["kappa_note"], "",
                  "混淆矩阵：行为人工、列为评分员。", "", "| 人工 / 评分员 | " + " | ".join(LABELS[dimension]) + " |", "|---|" + "---:|" * len(LABELS[dimension])]
        for label, counts in part["confusion_matrix"].items():
            lines.append("| " + label + " | " + " | ".join(str(counts[l]) for l in LABELS[dimension]) + " |")
        lines += ["", "### 逐条对齐", "", "| 题号 | 序号 | 人工行 | 人工 | 评分员 | 对齐方式 |", "|---|---|---|---|---|---|"]
        lines += [f"| {r['qid']} | {r['id']} | {r['human_row']} | {r['human']} | {r['judge']} | {r['alignment']} |" for r in part["pairs"]]
        lines += ["", "### 排除与无法对齐", "", "| 来源 | 题号 | 序号 | 人工行 | 原因 |", "|---|---|---|---|---|"]
        lines += [f"| {r['side']} | {r['qid']} | {r['id']} | {r.get('row', '')} | {r['reason']} |" for r in part["excluded"]]
    negative = result["unsupported"]
    lines += ["", f"人工不支持 {negative['human_rows']} 条；检出 {negative['detected']} 条；召回 {_pct(negative['recall'])}。人工无负例时不能据此证明抓错能力。"]
    if "injection" in result:
        part = result["injection"]
        lines += ["", "## 造错检查", "", f"检出 {part['detected_rows']}/{part['injected_rows']}（{_pct(part['detection_rate'])}，目标 ≥90%）；数值/时效造错判支持 {part['numeric_or_time_supported']} 条（目标 0）。", part["unchanged_note"], "",
                  "| 题号 | 条目 | 类型 | 评分员 | 检出 |", "|---|---|---|---|---|"]
        lines += [f"| {r['qid']} | {r['item']} | {r.get('kind', '')} | {r['verdict']} | {r['detected']} |" for r in part["items"]]
        lines += [f"| {r['qid']} | {r['item']} | {r.get('kind', '')} | 判定缺失或无效 | False |" for r in part["missing"]]
        lines += ["", "### 未造错条目判定变化", "", "| 题号 | 条目 | 原判定 | 造错后判定 | 变化 | 原因 |", "|---|---|---|---|---|---|"]
        lines += [f"| {r['qid']} | {r['item']} | {r['before']} | {r['after']} | {r['changed']} | {r['reason']} |" for r in part["unchanged_items"]]
    lines += ["", "## 输入追溯", "", "```json", json.dumps(result.get("metadata", {}), ensure_ascii=False, indent=2), "```", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checked", type=Path, required=True)
    parser.add_argument("--sheet", type=Path, required=True)
    parser.add_argument("--input", type=Path, help="原输入包，用于适用范围及多轮同号歧义核对；有真值时用造错包")
    parser.add_argument("--truth", type=Path)
    parser.add_argument("--baseline", type=Path, help="未造错时的核对结果，用于比较未造错条目的判定变化")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "eval/results")
    args = parser.parse_args()
    paths = [p for p in (args.checked, args.sheet, args.input, args.truth, args.baseline, args.output_dir) if p is not None]
    check_paths(*paths)
    checked = read_jsonl(args.checked)
    version = None
    if args.input:
        source = json.loads(args.input.with_suffix(".meta.json").read_text(encoding="utf-8-sig"))
        if source["input_sha256"] != digest(args.input):
            raise ValueError("输入包哈希与准备记录不符")
        version = source["standard_version"]
        if version not in SUPPORTED_VERSIONS:
            raise ValueError("输入包评分标准版本无效")
    for row in checked:
        if row.get("valid") is True and (row.get("standard_version") not in SUPPORTED_VERSIONS
                                        or version and row["standard_version"] != version):
            raise ValueError("核对结果评分标准版本无效或与输入包不符")
    truth = json.loads(args.truth.read_text(encoding="utf-8-sig")) if args.truth else None
    result = compare(checked, read_human(args.sheet), read_jsonl(args.input) if args.input else [], truth)
    if args.truth:
        if args.input and truth["injected_input_sha256"] != digest(args.input):
            raise ValueError("真值与造错输入包哈希不符")
        result["injection"] = compare_injected(checked, truth, read_jsonl(args.baseline) if args.baseline else None)
    result["metadata"] = {str(path.name): digest(path) for path in paths if path != args.output_dir}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stem = args.output_dir / f"LLM评分一致性_{stamp()}"
    for suffix, text in ((".json", json.dumps(result, ensure_ascii=False, indent=2)), (".md", render_report(result))):
        with stem.with_suffix(suffix).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    print(stem.with_suffix(".md"))


if __name__ == "__main__":
    main()
