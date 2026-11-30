"""固定种子生成造错包与分离真值；不调用模型，不替评分员判档。"""
import argparse
import copy
import json
import random
import re
from decimal import Decimal
from pathlib import Path

from retrieval.regbuild.recipe import tokens
from eval.llm_judge.numeric import ARABIC_RE, allowed_tokens, numeric_tokens, source_clauses
from eval.llm_judge.prepare import ROOT, check_paths, digest, read_jsonl, stamp, write_jsonl
from eval.llm_judge.score import normalize

KINDS = ("改数值", "应改宜", "不得改不宜", "不应改应", "加条件", "改条文号")
CONDITIONS = ("仅在设有自动喷水灭火系统时", "仅在设置独立机械排烟系统时", "仅在设置双路独立供电时")
STRENGTH = {"应改宜": ("应", "宜"), "不得改不宜": ("不得", "不宜"), "不应改应": ("不应", "应")}
CLAUSE_RE = re.compile(r"第\s*(\d+(?:\.\d+){2,})\s*条")
NUMBER_LABEL_RE = re.compile(
    r"(?:^|[；;。.．\n])\s*\d+[.．、](?!\d)|第\s*\d+\s*款|"
    r"(?:GB(?:/T)?|JGJ(?:/T)?)\s*\d+(?:[-—]\d+)?|表\s*\d+(?:\.\d+)+", re.M)
NUMBER_UNIT_RE = re.compile(
    r"\s*(?:mm|cm|km|m[²³23]?|㎡|㎜|%|‰|米|毫米|厘米|平方米|立方米|"
    r"层|个|人|部|台|辆|年|小时|分钟|秒|倍|度|kW|W|kPa|Pa|kg|t|h|K)(?![a-zA-Z])", re.I)
LIMIT_PREFIX_RE = re.compile(r"(?:不应|不得|不宜)?(?:小于|大于|超过|少于|多于|低于|高于)|至少|至多|最少|最多|不超过|不低于|不高于")


def is_limit_number(text, match):
    """只选带单位、比较符号、百分号或紧邻明确限值用词的数值。"""
    token = match[0]
    if token[0] in "≥≤><±" or token[-1] in "%‰" or NUMBER_UNIT_RE.match(text, match.end()):
        return True
    prefix = text[:match.start()].rstrip()
    return any(m.end() == len(prefix) for m in LIMIT_PREFIX_RE.finditer(prefix))


def _novel_number(old, allowed):
    prefix = old[0] if old[0] in "≥≤><±" else ""
    suffix = old[-1] if old[-1] in "%‰" else ""
    value = old[len(prefix):len(old) - len(suffix) if suffix else None]
    if value.count(".") > 1:
        return None
    for step in range(1, 100):
        delta = Decimal("0.30") * step if "." in value else Decimal(step)
        new = prefix + format(Decimal(value) + delta, f".{len(value.split('.')[1])}f" if "." in value else ".0f") + suffix
        if new not in allowed and new != old:
            return new
    return None


def mutate(text, clauses, kind):
    """每次只改一处；返回修改文本与可复核的字面差异证据，不能确认则返回 None。"""
    sources = [normalize(c["text"]) for c in clauses]
    allowed = allowed_tokens(clauses)
    if kind == "改数值":
        clause_spans = [m.span() for pattern in (CLAUSE_RE, NUMBER_LABEL_RE) for m in pattern.finditer(text)]
        for match in ARABIC_RE.finditer(text):
            if any(a <= match.start() < b for a, b in clause_spans):
                continue
            old = match[0]
            if old not in allowed or not is_limit_number(text, match):
                continue
            new = _novel_number(old, allowed | numeric_tokens(text))
            if new:
                changed = text[:match.start()] + new + text[match.end():]
                # 数值记号在所有所引原文中均不存在。
                if new in numeric_tokens(changed) - allowed:
                    return changed, {"before_fragment": old, "after_fragment": new, "confirmation": "新增数值记号不在全部所引原文的并集中"}
    elif kind in STRENGTH:
        before, after = STRENGTH[kind]
        pattern = r"(?<![不])应" if before == "应" else re.escape(before)
        for match in re.finditer(pattern, text):
            # 局部片段须在原文连续出现，改变后的同一片段须不存在；避免只比较单个应/宜。
            left = max(text.rfind(p, 0, match.start()) for p in "。；;\n") + 1
            ends = [i for p in "。；;\n" if (i := text.find(p, match.end())) >= 0]
            right = min(ends) if ends else len(text)
            fragment = text[left:right].strip()
            changed_fragment = text[left:match.start()] + after + text[match.end():right]
            if len(normalize(fragment)) < 4:
                continue
            if any(normalize(fragment) in source for source in sources) and not any(normalize(changed_fragment) in source for source in sources):
                changed = text[:match.start()] + after + text[match.end():]
                if tokens(changed) != tokens(text):
                    return changed, {"before_fragment": fragment, "after_fragment": changed_fragment.strip(), "confirmation": "原片段见于原文、改变强度后的连续片段不见于任何所引原文"}
    elif kind == "加条件":
        for condition in CONDITIONS:
            if normalize(condition) not in normalize(text) and all(normalize(condition) not in source for source in sources):
                return condition + "，" + text, {"before_fragment": "", "after_fragment": condition, "confirmation": "新增固定条件在全部所引原文中均不存在"}
    elif kind == "改条文号":
        for match in CLAUSE_RE.finditer(text):
            old = match[1]
            if not numeric_tokens(old) <= allowed:
                continue
            parts = old.split(".")
            for step in range(1, 100):
                new = ".".join(parts[:-1] + [str(int(parts[-1]) + step)])
                if numeric_tokens(new).isdisjoint(allowed | numeric_tokens(text)):
                    changed = text[:match.start(1)] + new + text[match.end(1):]
                    return changed, {"before_fragment": old, "after_fragment": new, "confirmation": "原条文号存在、替换后的条文号不在任何所引原文及其条文号中"}
    return None


def inject(packets, count=None, seed=20261117):
    result = copy.deepcopy(packets)
    candidates = []
    participating = 0
    for pi, packet in enumerate(packets):
        if packet["skip"]["faithfulness"]:
            continue
        for ii, item in enumerate(packet["answer_items"]):
            if item["n"] not in packet["faithfulness_item_ids"]:
                continue
            participating += 1
            clauses, missing = source_clauses(packet, item, None)
            if clauses and not missing:
                candidates.append((pi, ii, clauses))
    target = (participating + 3) // 4 if count is None else count
    if target < 0:
        raise ValueError("造错条数不能为负")
    rng = random.Random(seed)
    rng.shuffle(candidates)
    truth = []
    # 每一类先在所有候选中找可确认的改动，再轮换下一类，避免较易生成的条件改动挤占其他类型。
    choices = {(pi, ii): {kind: change for kind in KINDS if (change := mutate(result[pi]["answer_items"][ii]["text"], clauses, kind))}
               for pi, ii, clauses in candidates}
    available_kinds = [kind for kind in KINDS if any(kind in options for options in choices.values())]
    while len(truth) < target:
        advanced = False
        for kind in KINDS:
            if len(truth) == target:
                break
            # 先用适用类型较少的条目，保留能承担稀缺改动（如改条文号）的候选。
            for key, options in sorted(choices.items(), key=lambda pair: len(pair[1])):
                if kind not in options:
                    continue
                pi, ii = key
                item = result[pi]["answer_items"][ii]
                change = options[kind]
                after, evidence = change
                if after == item["text"]:
                    raise AssertionError("造错未改变文字")
                truth.append({"qid": result[pi]["qid"], "item": item["n"], "kind": kind,
                              "before": item["text"], "after": after,
                              "numeric_or_time": kind in ("改数值", "改条文号"), **evidence})
                item["text"] = after
                del choices[key]
                advanced = True
                break
        if not advanced:
            break
    if len(truth) != target:
        raise ValueError(f"无法确认足够的字面差异：要求 {target} 条，实际 {len(truth)} 条")
    return result, {"seed": seed, "participating_items": participating, "injected_items": len(truth),
                    "available_kinds": available_kinds, "changes": truth}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--count", type=int)
    parser.add_argument("--seed", type=int, default=20261117)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "eval/results")
    args = parser.parse_args()
    check_paths(args.input, args.output_dir)
    source = json.loads(args.input.with_suffix(".meta.json").read_text(encoding="utf-8-sig"))
    if source["input_sha256"] != digest(args.input):
        raise ValueError("原输入包哈希不符")
    packets, truth = inject(read_jsonl(args.input), args.count, args.seed)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    suffix = stamp()
    output = args.output_dir / f"LLM评分输入_造错_{suffix}.jsonl"
    write_jsonl(output, packets)
    # 真值和来源谱系另存，不向评分员输入包泄露造错标记。
    meta = {**source, "input_sha256": digest(output)}
    output.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    truth.update(original_input=args.input.name, original_input_sha256=digest(args.input), injected_input=output.name, injected_input_sha256=digest(output))
    truth_path = args.output_dir / f"LLM评分造错真值_{suffix}.json"
    truth_path.write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    print(output)
    print(truth_path)


if __name__ == "__main__":
    main()
