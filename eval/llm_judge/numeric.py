"""阿拉伯数字忠实检查；只找回答有、所引原文没有的记号，不判语义。"""
import argparse
import json
import re
from pathlib import Path

from retrieval.clause_tools import get_clause
from retrieval.regbuild.recipe import TOKEN_RE, tokens
from eval.llm_judge.prepare import ROOT, SUPPORTED_VERSIONS, clean_templates, digest, read_jsonl, stamp, check_paths

# 与配方共用数值分支；过滤中文数字、类别字和规范用词。
ARABIC_RE = re.compile(TOKEN_RE.pattern.split("|", 1)[0])


def numeric_tokens(text, v14=True):
    if v14:
        # 排除身份标签和明确的时效日期，保留要求数值。
        text = re.sub(r"(?:GB(?:/T)?|JGJ(?:/T)?|CJJ(?:/T)?|DB\d+(?:/T)?)\s*\d+[—–-]\d{4}", "", text, flags=re.I)
        text = re.sub(r"第\s*(?:[A-Z]|\d+)(?:\.\d+[A-Z]?)*\s*条|(?<![\d.])(?:\d+\.){2,}\d+[A-Z]?(?![\d.])", "", text)
        text = re.sub(r"自\s*\d{4}(?:[-/年])\d{1,2}(?:[-/月])\d{1,2}日?\s*起", "", text)
    return set(t for t in tokens(text) if ARABIC_RE.fullmatch(t))


def source_clauses(packet, item, getter=get_clause):
    """缺任一来源时不能确认全部所引原文，保守记无法核对。"""
    clauses, missing = [], []
    for ref in item["refs"]:
        source = packet["clauses"].get(ref, {})
        if getter is None or not source.get("found"):
            clause = source
        elif source.get("standard_code") and source.get("clause_id"):
            try:
                result = getter(source["standard_code"], source["clause_id"]) or {}
            except Exception:
                # 原文不可读仅影响本条，不把异常文字（可能含本机信息）写入报告。
                result = {}
            clause = {**source, "found": result.get("status") == "找到", "text": result.get("text", "")}
        else:
            clause = {}
        if not clause.get("found") or not clause.get("text"):
            missing.append(ref)
        else:
            clauses.append(clause)
    return clauses, missing


def allowed_tokens(clauses, v14=True):
    allowed = set()
    for clause in clauses:
        allowed |= numeric_tokens(clause["text"], v14)
        # get_clause 的 text 可能不含标题；被引条文号本身仍视为来源中有。
        allowed |= numeric_tokens(clause.get("clause_id", ""), v14)
    return allowed


def check_packet(packet, getter=get_clause, v14=True):
    if packet["skip"]["faithfulness"]:
        return []
    items = {item["n"]: item for item in packet["answer_items"]}
    out = []
    for number in packet["faithfulness_item_ids"]:
        item = items[number]
        clauses, missing = source_clauses(packet, item, getter)
        answer = numeric_tokens(clean_templates(item["text"]), v14)
        extra = sorted(answer - allowed_tokens(clauses, v14))
        unknown = bool(missing or not item["refs"])
        out.append({"qid": packet["qid"], "item": number,
                    "status": "无法核对" if unknown else "不通过" if extra else "通过",
                    "extra_tokens": extra if not unknown else [], "answer_tokens": sorted(answer),
                    "missing_refs": missing, "reason": "缺少引用或取不到全部原文" if unknown else ""})
    return out


def check(packets, getter=get_clause, v14=True):
    rows = [row for packet in packets for row in check_packet(packet, getter, v14)]
    passed = sum(row["status"] == "通过" for row in rows)
    unknown = sum(row["status"] == "无法核对" for row in rows)
    return {"passed_items": passed, "participating_items": len(rows), "unverifiable_items": unknown,
            "checked_items": len(rows) - unknown, "ratio": passed / len(rows) if rows else None,
            "items": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "eval/results")
    parser.add_argument("--snapshot", action="store_true", help="复查输入包中已由 get_clause 取得的原文，不刷新本机规范库")
    parser.add_argument("--test-set", action="store_true", help="独立测试集评分会话；输入与输出必须在仓库外")
    args = parser.parse_args()
    check_paths(args.input, args.input.with_suffix(".meta.json"), args.output_dir, test_set=args.test_set)
    source = json.loads(args.input.with_suffix(".meta.json").read_text(encoding="utf-8"))
    if source["input_sha256"] != digest(args.input) or source["standard_version"] not in SUPPORTED_VERSIONS:
        raise ValueError("输入包版本或哈希不符")
    if source.get("set_kind") == "test" and not args.test_set:
        raise ValueError("测试集输入包必须显式使用 --test-set")
    result = check(read_jsonl(args.input, test_set=args.test_set), None if args.snapshot else get_clause, source["standard_version"] == "评分标准 v1.4")
    result["metadata"] = {"input": args.input.name, "input_sha256": digest(args.input),
                          "source": "输入包 get_clause 快照" if args.snapshot else "retrieval.clause_tools.get_clause",
                          "standard_version": source["standard_version"], "set_kind": source.get("set_kind", "dev")}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stem = args.output_dir / f"LLM评分数值忠实_{args.input.stem}_{stamp()}"
    with stem.with_suffix(".json").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2))
    lines = ["# 数值忠实检查", "", f"通过条目 / 参与条目：{result['passed_items']}/{result['participating_items']}；无法核对 {result['unverifiable_items']} 条。", "",
             "只比较阿拉伯数字记号的集合，不证明单位、语义、适用条件或时效正确。", "", "| 题号 | 条目 | 结果 | 多出记号 / 原因 |", "|---|---|---|---|"]
    lines += [f"| {r['qid']} | {r['item']} | {r['status']} | {', '.join(r['extra_tokens']) or r['reason']} |" for r in result["items"]]
    with stem.with_suffix(".md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines) + "\n")
    print(stem.with_suffix(".md"))


if __name__ == "__main__":
    main()
