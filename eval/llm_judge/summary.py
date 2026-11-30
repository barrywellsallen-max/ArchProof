"""核验每次评分的版本与哈希，汇总四项指标；测试集只交回白名单汇总字段。"""
import argparse
import copy
import json
from fractions import Fraction
from pathlib import Path

from eval.llm_judge import numeric, score
from eval.llm_judge.prepare import ROOT, SUPPORTED_VERSIONS, check_paths, digest, read_jsonl, stamp

LABELS = {
    "accuracy": "准确率（要点完整性）", "fully_covered": "全部覆盖题占比",
    "basis_correct": "依据正确", "faithfulness_strict": "忠实度（严格）",
    "faithfulness_wide": "忠实度（宽口径）", "unverifiable": "忠实度无法核对占比",
    "numeric": "数值忠实检查通过率",
}


def metric(numerator, denominator, questions):
    return {"numerator": numerator, "denominator": denominator, "questions": questions,
            "value": numerator / denominator if denominator else None}


def load_run(packet_path, checked_path, scores_path, numeric_path, *, test_set=False):
    check_paths(packet_path, packet_path.with_suffix(".meta.json"), checked_path, scores_path,
                numeric_path, test_set=test_set)
    source = json.loads(packet_path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    scored = json.loads(scores_path.read_text(encoding="utf-8"))
    numbers = json.loads(numeric_path.read_text(encoding="utf-8"))
    meta, nm = scored["metadata"], numbers["metadata"]
    version = source["standard_version"]
    if version not in SUPPORTED_VERSIONS or meta.get("standard_version") != version or nm.get("standard_version") != version:
        raise ValueError("评分标准版本不一致")
    packet_hash = digest(packet_path)
    if any(m.get("input_sha256") != packet_hash for m in (source, meta, nm)):
        raise ValueError("输入包哈希不一致")
    if meta.get("checked_sha256") != digest(checked_path):
        raise ValueError("核对结果哈希不一致，请用现行 score.py 重新核对")
    kinds = {m.get("set_kind", "dev") for m in (source, meta, nm)}
    if len(kinds) != 1 or ("test" in kinds and not test_set):
        raise ValueError("测试集必须使用 --aggregate-only，且全部文件在仓库外")
    packets = read_jsonl(packet_path, test_set=test_set)
    checked = read_jsonl(checked_path, test_set=test_set)
    if len(checked) != len(packets) or [r["qid"] for r in checked] != [p["qid"] for p in packets]:
        raise ValueError("核对结果与输入包不对应")
    # 从核对文件保存的原档位重新核算，防止拿另一份汇总或再次降档。
    judgments = []
    for row in checked:
        if not row["valid"]:
            continue
        judgment = copy.deepcopy(row)
        for field in ("completeness", "faithfulness"):
            for item in judgment[field]:
                item["verdict"] = item["original_verdict"]
        judgments.append(judgment)
    metrics, recalculated = score.score(packets, judgments, version)
    if metrics != scored["metrics"] or any(a != b for a, b in zip(checked, recalculated) if a["valid"]):
        raise ValueError("评分汇总或核对内容与输入包不一致")
    if not metrics["run_valid"]:
        raise ValueError("无效判定超过5%，本次评分作废，不能纳入平均")
    judges = sorted({r["judge"] for r in judgments})
    if not judges or meta.get("judge") != "；".join(judges):
        raise ValueError("评分员记录不一致或缺失")
    expected = {(p["qid"], item) for p in packets if not p["skip"]["faithfulness"] for item in p["faithfulness_item_ids"]}
    rows = numbers["items"]
    if len(rows) != len(expected) or {(r["qid"], r["item"]) for r in rows} != expected:
        raise ValueError("数值检查条目不对应")
    if any(r["status"] not in ("通过", "不通过", "无法核对") for r in rows):
        raise ValueError("数值检查状态无效")
    passed = sum(r["status"] == "通过" for r in rows)
    unknown = sum(r["status"] == "无法核对" for r in rows)
    for key, expected_value in {"passed_items": passed, "participating_items": len(rows), "unverifiable_items": unknown,
                                "checked_items": len(rows) - unknown, "ratio": passed / len(rows) if rows else None}.items():
        if numbers[key] != expected_value:
            raise ValueError("数值检查汇总与明细不一致")
    if nm.get("source") == "输入包 get_clause 快照" and numeric.check(packets, None, version == "评分标准 v1.4")["items"] != rows:
        raise ValueError("数值检查快照与输入包不一致")
    valid = [r for r in recalculated if r["valid"]]
    topic_scores = [Fraction(2 * sum(x["verdict"] == "覆盖" for x in r["completeness"]) +
                             sum(x["verdict"] == "部分覆盖" for x in r["completeness"]), 2 * len(r["completeness"]))
                    for r in valid if r["completeness"]]
    fc, den = metrics["faithfulness_counts"], metrics["faithfulness_denominator"]
    faith_questions = metrics["faithfulness_questions"]
    values = {
        "accuracy": metric(float(sum(topic_scores)), len(topic_scores), len(topic_scores)),
        "fully_covered": metric(metrics["fully_covered_questions"], len(topic_scores), len(topic_scores)),
        "basis_correct": metric(metrics["basis_numerator"], metrics["basis_denominator"], metrics["basis_questions"]),
        "faithfulness_strict": metric(fc.get("支持", 0), den, faith_questions),
        "faithfulness_wide": metric(fc.get("支持", 0) + .5 * fc.get("部分支持", 0), den, faith_questions),
        "unverifiable": metric(fc.get("无法核对", 0), sum(fc.values()), faith_questions),
        "numeric": metric(passed, len(rows), len({r["qid"] for r in rows})),
    }
    public = {"standard_version": version, "judges": judges, "input_sha256": packet_hash,
              "total_questions": len(packets), "invalid_questions": metrics["invalid_questions"],
              "metrics": values, "number_or_time_unsupported": metrics["bottom_line_count"],
              "numeric_unverifiable_items": unknown, "numeric_checked_items": len(rows) - unknown}
    private = {"packets": packets, "checked": checked, "numeric_items": rows}
    return public, private, source.get("devset_sha256"), source.get("set_kind", "dev")


def summarize(runs, *, aggregate_only=False):
    if len({tuple(Path(p).resolve() for p in paths) for paths in runs}) != len(runs):
        raise ValueError("不能把同一次评分重复当作多次运行")
    loaded = [load_run(*paths, test_set=aggregate_only) for paths in runs]
    if not loaded:
        raise ValueError("至少提供一次运行")
    if len({r[0]["standard_version"] for r in loaded}) != 1 or len({r[2] for r in loaded}) != 1 or len({r[3] for r in loaded}) != 1:
        raise ValueError("各次运行的评分版本、题库哈希或题集类型不一致")
    if not loaded[0][2]:
        raise ValueError("缺少题库哈希")
    public = [r[0] for r in loaded]
    average = {}
    for key in LABELS:
        values = [r["metrics"][key]["value"] for r in public]
        average[key] = sum(values) / len(values) if all(v is not None for v in values) else None
    result = {"standard_version": public[0]["standard_version"], "runs": public, "average": average,
              "run_count": len(public), "aggregate_only": aggregate_only,
              "average_policy": "各次比例等权平均，不合并分母；任一次无分母则平均为N/A；准确率分子为逐题得分之和"}
    if not aggregate_only:
        result["details"] = [r[1] for r in loaded]
    return result


def render(result):
    lines = ["# 准确率与忠实度汇总", "", result["standard_version"], "", result["average_policy"], "",
             "| 运行 | 指标 | 分子 / 分母 | 参与题数 | 比例 |", "|---|---|---|---|---|"]
    for i, run in enumerate(result["runs"], 1):
        for key, label in LABELS.items():
            m = run["metrics"][key]
            lines.append(f"| {i} | {label} | {m['numerator']}/{m['denominator']} | {m['questions']} | {score.pct(m['value'])} |")
        lines += ["", f"运行 {i}：评分员 {'；'.join(run['judges'])}；输入包 SHA256 `{run['input_sha256']}`；"
                  f"参与 {run['total_questions']} 题，无效 {run['invalid_questions']} 题；涉及数值或时效的不支持 {run['number_or_time_unsupported']} 条；"
                  f"数值检查无法核对 {run['numeric_unverifiable_items']} 条，可核对 {run['numeric_checked_items']} 条。", ""]
    lines += ["| 指标 | 各次平均 |", "|---|---|"]
    lines += [f"| {label} | {score.pct(result['average'][key])} |" for key, label in LABELS.items()]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("input", "checked", "scores", "numeric"):
        parser.add_argument("--" + flag, type=Path, action="append", required=True, help="按相同顺序重复给出每次运行的文件")
    parser.add_argument("--aggregate-only", action="store_true", help="只交回汇总，全部输入输出在仓库外；不输出题号、题目或逐题判定")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    paths = [args.input, args.checked, args.scores, args.numeric]
    if len({len(p) for p in paths}) != 1:
        parser.error("四组文件数量必须相同，并按运行顺序对应")
    try:
        check_paths(args.output_dir, test_set=args.aggregate_only)
        result = summarize(list(zip(*paths)), aggregate_only=args.aggregate_only)
    except (ValueError, KeyError, TypeError, OSError):
        if args.aggregate_only:
            # 不把 JSON 解析错误上下文或包含题号的底层异常传出评分会话。
            parser.exit(2, "汇总失败：版本、哈希、路径、核对内容或文件格式不一致；请在独立评分会话内检查。\n")
        raise
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stem = args.output_dir / f"准确率与忠实度汇总_{stamp()}"
    for suffix, content in ((".json", json.dumps(result, ensure_ascii=False, indent=2)), (".md", render(result))):
        with stem.with_suffix(suffix).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    # 不输出路径，目录名可能含题号或题目；仅打印固定完成信息。
    print("已写入准确率与忠实度汇总（JSON、Markdown）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
