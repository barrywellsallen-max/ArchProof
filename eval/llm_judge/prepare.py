"""离线准备开发集评分输入；旧校准包可用 --legacy 原样重建。"""
import argparse
import hashlib
import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

from eval.evalkit import turn_failed
from retrieval.clause_tools import get_clause

ROOT = Path(__file__).resolve().parents[2]
VERSION = "评分标准 v1.4"
V13_VERSION = "评分标准 v1.3"
LEGACY_VERSION = "评分标准 v1.1"
SUPPORTED_VERSIONS = (LEGACY_VERSION, "评分标准 v1.2", V13_VERSION, VERSION)
ITEM_RE = re.compile(r"^\s*(\d+)\.\s+(.+)$", re.M)
REF_RE = re.compile(r"\[(c[0-9]+)\]")


def stamp():
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d_%H%M%S")


def read_jsonl(path, *, test_set=False):
    check_paths(path, test_set=test_set)
    return [json.loads(s) for s in Path(path).read_text(encoding="utf-8-sig").splitlines() if s.strip()]


def write_jsonl(path, rows, *, test_set=False):
    check_paths(path, test_set=test_set)
    if Path(path).exists():
        raise FileExistsError(f"不覆盖已有文件：{path}")
    Path(path).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8", newline="\n")


def digest(path):
    """JSON文本按LF规范化后哈希，兼容Git的Windows换行转换；二进制按原字节。"""
    path = Path(path)
    data = path.read_bytes()
    if path.suffix.lower() in (".json", ".jsonl"):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def check_paths(*paths, test_set=False):
    """读取前检查原路径与解析路径，不访问测试集。"""
    for path in paths:
        p = Path(path)
        if test_set:
            if p.resolve().is_relative_to(ROOT.resolve()):
                raise ValueError("测试集评分的全部输入与输出必须位于仓库外")
        elif any(part.lower() == "testset" for part in (*p.parts, *p.resolve().parts)):
            raise ValueError("禁止读取测试集")


def select_raw(rows, run=None):
    """run_eval 每行是 run/id/time/rec；其他两种 raw 每行就是 rec。"""
    wrapped = ["run" in row and "rec" in row for row in rows]
    if any(wrapped):
        if not all(wrapped):
            raise ValueError("原始结果混用了两种格式")
        available = {row["run"] for row in rows}
        if run is None:
            if len(available) != 1:
                raise ValueError("run_eval 的多次运行必须用 --run 分开准备和评分")
            run = next(iter(available))
        if run not in available:
            raise ValueError("指定运行不在 raw 中")
        rows = [row["rec"] for row in rows if row["run"] == run]
    elif run is not None:
        raise ValueError("--run 仅用于 run_eval raw")
    raw = {r["id"]: r for r in rows}
    if not raw or len(raw) != len(rows):
        raise ValueError("原始结果为空或题号重复")
    return raw, run


TEMPLATE_TEXTS = (
    "本条文字由机器识别，未逐字校对",
    "依据为你上传的文件，未经校对，请核对原文",
    "待验证：部分依据未通过校对",
    "待验证：要点中的数值未见于条文的非表格文字，请对照附图核对",
)
TEMPLATE_FIELDS = {"verification_note", "verification_warning", "library_notice", "unavailable_note"}


def template_texts(result):
    """只收集已知代码提示字段，绝不把 quote / text 当模板。"""
    out = []
    if isinstance(result, dict):
        for key, value in result.items():
            if key in TEMPLATE_FIELDS and isinstance(value, str) and value:
                out.append(value)
            elif isinstance(value, (dict, list)):
                out.extend(template_texts(value))
    elif isinstance(result, list):
        for value in result:
            out.extend(template_texts(value))
    return out


def clean_templates(text, extra=()):
    for value in (*TEMPLATE_TEXTS, *extra):
        text = text.replace(value, "")
    # 早期轮次只有渲染文字，没有这些结构化字段；固定文案仍可准确识别。
    text = re.sub(r"本条识别结果与校对版的数值或用词不一致，请对照 PDF(?: 第 [\d,，、–—\- ]+ 页)?\s*核对", "", text)
    text = re.sub(r"当前为示例规范库，只含《建筑设计防火规范》第 1[–—-]3 章，完整使用请按 regulations/README\.md 生成规范库", "", text)
    text = re.sub(r"本地规范库未包含《[^》]+》（[^）]+），[^\n。]*[。]?", "", text)
    return re.sub(r"（[；;\s]*）", "", text).strip()


def split_items(answer, extra_templates=(), legacy=False):
    """只取编号正文；不把代码模板提示算作陈述，保留其余全部措辞。"""
    body = (answer or "").split("【规范依据】", 1)[0]
    body = re.sub(r"【废止提示】.*?(?=【|\Z)", "", body, flags=re.S)
    if not legacy:
        body = clean_templates(body, extra_templates)
    items = []
    for m in ITEM_RE.finditer(body):
        text = m[2].strip()
        if text.startswith(("附图：", "附图:", "相关要求见附录", "【")):
            continue
        text = re.sub(r"（所引\[c\d+\].*?为已废止的原强制性条文，见废止提示）", "", text)
        refs = list(dict.fromkeys(REF_RE.findall(text)))
        text = REF_RE.sub("", text).strip()
        if text:
            items.append({"n": int(m[1]), "text": text, "refs": refs})
    return items


def fetch_clause(citation, getter, allow_deprecated=False):
    code, cid = citation.get("standard_code", ""), citation.get("clause_id", "")
    # 离线包没有上传者身份；不能用同编号的官方条文冒充个人库来源。
    r = {} if citation.get("tier") == "personal" else getter(code, cid)
    found = r.get("status") == "找到" or (allow_deprecated and r.get("status") == "整本规范已废止")
    return {"standard_code": code, "clause_id": cid, "record_id": r.get("record_id", ""),
            "found": found, "text": r.get("text", "") if found else ""}


# 只解析回答明确写出的规范编号和条号，不按名称猜测。
IDENTITY_RE = re.compile(r"((?:GB(?:/T)?|JGJ(?:/T)?|CJJ(?:/T)?|DB[0-9]+(?:/T)?)\s*\d+[—–-]\d{4})\s*(?:[）)]\s*)?第\s*([A-Z0-9.、，,\s]+?)\s*条")


def v14_items(result, answer, tool, mode, add_ref, getter):
    """新增代码渲染条目仅用于完整性和依据正确。"""
    out = []
    def refs_for(text, identities=()):
        refs = list(dict.fromkeys(REF_RE.findall(text)))
        pairs = list(identities)
        for code, ids in IDENTITY_RE.findall(text):
            pairs.extend((code, cid.strip()) for cid in re.split(r"[、，,]", ids) if cid.strip())
        for code, cid in pairs:
            if code and cid:
                ref = add_ref({"standard_code": code, "clause_id": cid})
                if ref not in refs:
                    refs.append(ref)
        return refs
    def append(text, identities=(), number=None):
        if text and text.strip():
            out.append({"n": number or f"废止-{len(out)+1}", "text": REF_RE.sub("", text).strip(),
                        "refs": refs_for(text, identities)})
    if tool == "get_clause":
        if result.get("status") not in ("找到", "整本规范已废止"):
            return []
        identities = [(result.get("standard_code"), result.get("clause_id"))]
        dep = result.get("deprecation") or {}
        reps = result.get("replacements") or []
        if result.get("message") and (dep.get("deprecated") or result.get("status") == "整本规范已废止"):
            append(result["message"], identities)
        if dep.get("deprecated") and dep.get("scope") != "整本规范":
            scope = dep.get("scope", "")
            text = f"本条{scope if scope != '全条' else ''}原强制性条文已由 {dep.get('basis', '')} 自 {dep.get('date', '')} 起废止"
            text += ("，现行条文为 " + "、".join(f"{x['standard_code']} 第 {x['clause_id']} 条" + ("（部分对应）" if x.get("partial") else "") for x in reps) + "，结论以现行条文为准。" if reps else ("；" + result["replacement_note"] + "。" if result.get("replacement_note") else "。"))
            append(text, identities + [(x.get("standard_code"), x.get("clause_id")) for x in reps])
            for i, rep in enumerate(reps, 1):
                if rep.get("unavailable_note") or not rep.get("text"):
                    continue
                # 替代正文按任务要求经 get_clause 获取。
                source = getter(rep.get("standard_code", ""), rep.get("clause_id", ""))
                if source.get("status") == "找到" and source.get("text"):
                    append(source["text"], [(rep.get("standard_code"), rep.get("clause_id"))], f"替代原文-{i}")
    elif mode == "DEPRECATED":
        text = clean_templates(re.sub(r"【[^】]+】", "", answer).strip(), template_texts(result))
        append(text, [(c.get("standard_code"), c.get("clause_id")) for c in result.get("citations", [])])
    else:
        block = re.search(r"【废止提示】(.*?)(?=【|\Z)", answer, re.S)
        if block:
            notices = result.get("deprecation_notices") or []
            for line in block[1].splitlines():
                text = line.strip().lstrip("- ").strip()
                if not text or text.startswith(("附表截图", "附图")) or (text.startswith("现行条文 ") and "附图：" in text):
                    continue
                pairs = []
                for notice in notices:
                    if notice.get("text") == text:
                        if notice.get("tier") != "personal":
                            pairs += [(notice.get("standard_code"), cid) for cid in notice.get("clause_ids", [])]
                            pairs += [(x.get("standard_code"), x.get("clause_id")) for x in notice.get("replacements", [])]
                append(text, pairs)
    return out


def make_packet(q, rec, getter=get_clause, legacy=False, standard=VERSION):
    v14 = not legacy and standard == VERSION
    turns = rec.get("turns") or [{"answer": rec.get("result", {}).get("answer", ""),
                                 "tool": rec.get("tool", ""), "mode": rec.get("mode", "")}]
    multi = len(turns) > 1
    items, clauses, faithful, final_ids, notes = [], {}, [], [], []
    failed = False
    for i, t in enumerate(turns, 1):
        last = i == len(turns)
        result = (rec.get("result") or t.get("result") or {}) if last else (t.get("result") or {})
        if v14:
            result = {**{k: t[k] for k in ("citations", "standard_code", "clause_id") if k in t}, **result}
        # 普通回答严格取 result.answer；v1.3 查询题另取本次返回的原文。
        answer = result.get("answer", "") if last else result.get("answer", t.get("answer", ""))
        tool = t.get("tool", rec.get("tool", ""))
        mode = t.get("mode", result.get("answer_mode", ""))
        if v14:
            mode = mode or rec.get("mode", "") or result.get("answer_mode", "")
        failed |= (turn_failed(t) or mode == "ERROR" or result.get("answer_mode") == "ERROR"
                   or bool(result.get("error")) or bool(re.search("预算|超时", answer)))
        part = split_items(answer, template_texts(result), legacy=legacy)
        # 旧 raw 的早期轮次没有 citations；不从别轮借用 cN，也不猜测引用。
        for c in result.get("citations", []):
            ref = c["citation_id"]
            key = f"{i}-{ref}" if multi else ref
            clauses[key] = fetch_clause(c, getter, allow_deprecated=v14)
        if not legacy and tool == "get_clause":
            # 只评末轮查询的原文，不从渲染文字、替代条文或当前库重建历史回答。
            part = []
            if last:
                text = result.get("text")
                if (result.get("status") == "找到" or (v14 and result.get("status") == "整本规范已废止")) and isinstance(text, str) and text.strip():
                    refs = []
                    if result.get("standard_code") and result.get("clause_id"):
                        number = 1
                        while (f"{i}-c{number}" if multi else f"c{number}") in clauses:
                            number += 1
                        ref = f"c{number}"
                        key = f"{i}-{ref}" if multi else ref
                        clauses[key] = fetch_clause(result, getter, allow_deprecated=v14)
                        refs.append(ref)
                    else:
                        notes.append("get_clause 原文缺少规范编号或条文号，无法建立依据映射")
                    part = [{"n": "原文", "text": text, "refs": refs}]
                else:
                    notes.append("get_clause 未返回找到状态的非空 result.text，不生成原文回答条目")
        extra_ids = set()
        if v14:
            def add_ref(citation):
                for key, clause in clauses.items():
                    if multi and not key.startswith(f"{i}-"):
                        continue
                    if all(clause.get(k) == citation.get(k) for k in ("standard_code", "clause_id")):
                        return key.split("-", 1)[1] if multi else key
                number = 1
                while (f"{i}-c{number}" if multi else f"c{number}") in clauses:
                    number += 1
                ref = f"c{number}"
                # 个人库身份不能以同号官方条文代替。
                private = [c for c in result.get("citations", []) if c.get("tier") == "personal"]
                if result.get("tier") == "personal":
                    private.append(result)
                private += [n for n in result.get("deprecation_notices", []) if n.get("tier") == "personal"]
                if any(c.get("standard_code") == citation.get("standard_code") for c in private):
                    citation = {**citation, "tier": "personal"}
                clause = fetch_clause(citation, getter, allow_deprecated=True)
                clauses[f"{i}-{ref}" if multi else ref] = clause
                return ref
            extras = v14_items(result, answer, tool, mode, add_ref, getter) if last or tool != "get_clause" else []
            extra_ids = {x["n"] for x in extras}
            for extra in extras:
                if not extra["refs"]:
                    notes.append(f"{extra['n']} 未提供具体条文身份，无法建立依据映射")
            if mode == "DEPRECATED" and tool != "get_clause":
                part = []
            part += extras
        for item in part:
            is_extra = item["n"] in extra_ids
            if multi:
                if item["n"] != "原文":
                    item["n"] = f"{i}-{item['n']}"
                item["refs"] = [f"{i}-{r}" for r in item["refs"]]
            for ref in item["refs"]:
                if ref not in clauses:
                    clauses[ref] = {"standard_code": "", "clause_id": "", "record_id": "", "found": False, "text": ""}
                    notes.append(f"{ref} 缺少结构化引用映射，无法取原文")
            if last:
                final_ids.append(item["n"])
            if not is_extra and tool not in ("get_clause", "search_clauses") and mode != "OUTLINE":
                faithful.append(item["n"])
            items.append(item)
    outline = turns[-1].get("mode", rec.get("mode")) == "OUTLINE"
    clarify = v14 and (turns[-1].get("mode") or rec.get("mode") or rec.get("result", {}).get("answer_mode")) == "CLARIFY"
    skip_c = failed or clarify or outline or bool(q.get("should_refuse"))
    skip_f = failed or not faithful
    reasons = []
    if failed:
        reasons.append("运行失败，整题跳过")
    if outline:
        reasons.append("最后一轮为目录型回答，不参与完整性与依据正确")
    if clarify:
        reasons.append("最后一轮为追问 CLARIFY，不参与完整性与依据正确")
    if q.get("should_refuse"):
        reasons.append("拒答题不参与完整性与依据正确")
    if not faithful:
        reasons.append("无待评陈述或属于照录/列表/目录，不评忠实度")
    return {"qid": q["id"], "skip": {"completeness": skip_c, "faithfulness": skip_f, "reason": "；".join(reasons)},
            "question": " ／ ".join(rec.get("messages") or [q.get("question", "")]),
            "answer_items": items,
            "completeness_item_ids": final_ids, "faithfulness_item_ids": faithful,
            "points": [{"idx": i, "text": p["要点"], "basis_record_ids": [b["记录ID"] for b in p.get("依据", []) if b.get("记录ID")]}
                       for i, p in enumerate(q.get("answer_points", []), 1)],
            "acceptable_citations": q.get("acceptable_citations", []), "clauses": clauses, "preparation_notes": notes}


def calibration_ids(path):
    check_paths(path)
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ids = [r[0] for r in wb["题目清单"].iter_rows(values_only=True) if r and isinstance(r[0], str) and re.fullmatch(r"Q\d+", r[0])]
    finally:
        wb.close()
    if len(ids) != 20 or len(set(ids)) != 20:
        raise ValueError("校准集必须为 20 个不同题号")
    return ids


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sheet", type=Path, help="只读取题目清单页；省略时处理 raw 中的全部开发题")
    ap.add_argument("--raw", type=Path, default=ROOT / "eval/results/agent_eval_raw_20261020_1549.jsonl")
    ap.add_argument("--devset", type=Path, default=ROOT / "tests/devset/devset_v2.2.json")
    ap.add_argument("--legacy", action="store_true", help="以 v1.1 模板和元数据格式重建旧包，需指定 v2.0 与空白表")
    ap.add_argument("--standard", choices=("v1.3", "v1.4"), default="v1.4", help="旧产物用 v1.3 重建")
    ap.add_argument("--only", help="可选逗号分隔题号")
    ap.add_argument("--output", type=Path)
    ap.add_argument("--run", help="run_eval raw 中的一次运行，如 qa、agent1、agent2，不混合评分")
    ap.add_argument("--test-set", action="store_true", help="仅供独立测试集评分会话；全部输入输出必须在仓库外")
    a = ap.parse_args()
    output = a.output or ROOT / "eval/results" / f"LLM评分输入_{a.raw.stem}_{stamp()}.jsonl"
    check_paths(a.raw, a.devset, output, output.with_suffix(".meta.json"), *([a.sheet] if a.sheet else []), test_set=a.test_set)
    if a.test_set and (a.sheet or a.legacy or a.only):
        ap.error("测试集评分必须处理整次运行，不使用校准表、legacy 或 only")
    if a.legacy and not a.sheet:
        ap.error("--legacy 必须指定空白表 --sheet")
    questions = {q["id"]: q for q in json.loads(a.devset.read_text(encoding="utf-8-sig"))["questions"]}
    raw, run = select_raw(read_jsonl(a.raw, test_set=a.test_set), a.run)
    ids = calibration_ids(a.sheet) if a.sheet else list(raw)
    if a.only:
        selected = a.only.split(",")
        if set(selected) - set(ids):
            raise ValueError("--only 含范围外题号")
        ids = [qid for qid in ids if qid in selected]
    packets = [make_packet(questions[qid], raw[qid], legacy=a.legacy, standard="评分标准 " + a.standard) for qid in ids]
    if output.with_suffix(".meta.json").exists():
        raise FileExistsError("元数据文件已存在")
    output.parent.mkdir(parents=True, exist_ok=True)
    write_jsonl(output, packets, test_set=a.test_set)
    meta = {"standard_version": LEGACY_VERSION if a.legacy else "评分标准 " + a.standard, "raw": a.raw.name, "raw_sha256": digest(a.raw),
            "devset_sha256": digest(a.devset), "sheet_sha256": digest(a.sheet) if a.sheet else None, "qids": ids,
            "input_sha256": digest(output), "clause_source": "retrieval.clause_tools.get_clause",
            "说明": "只读取空白表题目清单；不读取人工判定，不计算分数；多轮引用键以轮号隔离。"}
    meta["hash_policy"] = "JSON/JSONL按LF规范化后计算SHA256；xlsx按原始字节"
    if not a.legacy:
        meta["说明"] = "只准备指定开发题，不读取人工判定；完整性仅末轮、忠实度逐轮；不借用其他轮次的引用。"
        meta.update(run=run, set_kind="test" if a.test_set else "dev")
    output.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    print(output)


if __name__ == "__main__":
    main()
