# -*- coding: utf-8 -*-
"""开发集评测（tests/devset/ 下的 v2.0 格式）。默认使用 devset_v2.2.json（11/27 起，118 题），报告另按 v2.0 / v2.0.1 / v2.1 / v2.1.1 标注计分；修订稿仅保留备查。

适配的新格式（见题库 format 字段）：
- expect_tool：regulation_qa / get_clause。get_clause 题从问题中解析规范与条文号后直接调用 get_clause，
  档位记为 GET_CLAUSE（整本已废止规范记为 DEPRECATED）；问题中没有条文号的，按 regulation_qa 处理；
- expect_routes 可多选，空列表表示不考核路由；expect_modes 可多选，含新增档位 OUTLINE、GET_CLAUSE；
- required_citation_groups：多组必须命中的标注，召回率取各组最高值（与 v1.1 口径相同，按检索命中计）；
  acceptable_citations：引用这些条文不算错，但不计入召回分母；引用了两者之外条文的，计为"标注外引用"（仅参考）；
- involves_abolished / expect_figure / expect_appendix_hint / expect_outline：逐题检查对应输出；
- dialog（多轮对话）题本步跳过，第 4 步再测。
不读取 tests/testset/。

用法（项目根目录）：.venv\\Scripts\\python -m eval.devset_eval [--file tests/devset/devset_v2.0.json] [--concurrency 5]
输出：评测结果目录下的报告与明细文件
"""
import argparse
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from retrieval import config
from retrieval.clause_tools import get_clause
from retrieval.qa.pipeline import regulation_qa

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = ROOT / "tests" / "devset" / "devset_v2.2.json"  # 11/27 起默认 v2.2（v2.1.1 + 审核通过的 S01–S24）
# 同一次运行另按这些版本的标注计分，便于与历史结果对比（v2.0：项目开发者 10/20 审核的正式版；v2.0.1：补 GB 50016 可接受条文；
# v2.1：v2.0.1 + G01–G16，11/07 定稿；v2.1.1：项目开发者 11/08 标注决定，94 题）
LABEL_VERSIONS = [ROOT / "tests" / "devset" / f"devset_v{v}.json" for v in ("2.0", "2.0.1", "2.1", "2.1.1")]
OUT = ROOT / "eval" / "results"
CODE_RE = re.compile(r"(GB(?:/T)?\s*[0-9]{5}(?:\s*-\s*[0-9]{4})?)")
NAME_RE = re.compile(r"《([^》]+)》")
CLAUSE_RE = re.compile(r"第?\s*([0-9]+(?:\.[0-9]+){2,}[A-Z]?)\s*条")  # 字母后缀（GB 50016 的 5.4.4B，11/05）


def ncode(code):
    return re.sub(r"\s+", "", code or "").split("-")[0].upper()


def key(c):
    return (ncode(c["规范编号"]), c["条文号"])


def parse_clause_query(text):
    """问题中的规范（编号优先，其次书名号中的名称）与条文号；没有条文号返回 None。"""
    m = CLAUSE_RE.search(text or "")
    if not m:
        return None
    code = CODE_RE.search(text)
    name = NAME_RE.search(text)
    std = code.group(1) if code else (name.group(1) if name else "")
    return (std, m.group(1)) if std else None


def outline_expect(items):
    """expect_outline 如 ["GB 55037 第2章 基本规定", "第3章 …", "第9–10章 暖通与电气", "附录A …"] → {(规范, 章号)}。"""
    out, cur = set(), ""
    for s in items or []:
        c = re.match(r"\s*(GB\s*[0-9]{5})", s)
        if c:
            cur = ncode(c.group(1))
        r = re.search(r"第\s*([0-9]+)\s*(?:[–\-~～至]\s*([0-9]+))?\s*章", s)
        if r and cur:
            a, b = int(r.group(1)), int(r.group(2) or r.group(1))
            out |= {(cur, str(n)) for n in range(a, b + 1)}
        ap = re.search(r"附录\s*([A-Z])", s)
        if ap and cur:
            out.add((cur, "附录" + ap.group(1)))
    return out


def outline_got(outline):
    return {(ncode(g["standard_code"]), g["chapter"].split(" ", 1)[0]) for g in outline}


def run_one(q):
    t0 = time.time()
    rec = {"id": q["id"], "type": q["type"], "question": q["question"], "expect_tool": q["expect_tool"]}
    parsed = parse_clause_query(q["question"]) if q["expect_tool"] == "get_clause" else None
    if parsed:
        r = get_clause(*parsed)
        mode = "DEPRECATED" if r["status"] == "整本规范已废止" else "GET_CLAUSE" if r["status"] == "找到" else "FALLBACK"
        rec.update(tool="get_clause", args=list(parsed), route="", mode=mode, ok=True, hits=[], cited=[],
                   deprecation=bool(r["deprecation"]["deprecated"]), replacements=len(r["replacements"]) or bool(r["replacement_note"]),
                   figures=bool(r["figures"]), appendix_hint=bool(r["related_appendices"]), outline=[], pending=0,
                   result=r)
    else:
        rec.update(qa_record(regulation_qa(q["question"])))
    rec["seconds"] = round(time.time() - t0, 2)
    return rec


def qa_record(r):
    """regulation_qa 结果 → 评测记录。Agent 评测（eval/agent_eval.py）也用它。
    条件考核（10/20 口径）：只看回答正文中实际展示的引用（[cN] 出现在正文里），
    引用了已废止 / 含图表 / 引用附录的条文时，才检查废止提示 / 附图 / 附录提示。"""
    t = r["trace"]
    used = [c for c in r["citations"] if c["used"]]
    shown_ids = set(re.findall(r"\[(c[0-9]+)\]", r["answer"].split("【规范依据】")[0]))
    shown = [c for c in used if c["citation_id"] in shown_ids]
    a = t.get("citation_audit") or {}
    total = a.get("item_passed_count") or 0
    cat_ev = t.get("evidence_catalog")
    out_rec = dict(tool="regulation_qa", route=r["route"], mode=r["answer_mode"], ok=r["status"] == "ok",
                   hits=sorted({(ncode(e.get("standard_code")), str(e.get("clause_id") or "").strip())
                                for e in t.get("retrieved_evidence") or []}),
                   cited=sorted({(ncode(c["standard_code"]), c["clause_id"]) for c in used}),
                   cited_abolished=any(c["deprecation"]["deprecated"] for c in shown),
                   cited_figure=any(c["figures"] for c in shown),
                   cited_appendix=any(c.get("related_appendices") for c in shown),
                   deprecation=bool(r["deprecation_notices"]), replacements=any(n["replacements"] or n["no_direct_match"]
                                                                               for n in r["deprecation_notices"]),
                   figures="\n附图：" in r["answer"], appendix_hint="相关要求见附录" in r["answer"],
                   abolished_table_figure=any(n.get("figures") for n in r["deprecation_notices"]),
                   outline=r["outline"], pending=a.get("item_pending_count") or 0,
                   items_total=total, items_shown=total - len(r.get("folded_items") or []),
                   result={k: r[k] for k in ("answer", "citations", "outline", "deprecation_notices", "folded_items",
                                             "folded_groups", "error")})
    if cat_ev is not None:
        out_rec["judge_hits"] = sorted({(ncode(e.get("standard_code")), str(e.get("clause_id") or "").strip())
                                        for e in cat_ev})
    return out_rec


_PARENT_MAP = None


def _parent_expansion_maps():
    """懒加载知识库子块 → 父块条文及废止强条替代条文映射，供旧 raw 文件离线重算送证据判定召回。"""
    global _PARENT_MAP
    if _PARENT_MAP is not None:
        return _PARENT_MAP
    try:
        from retrieval import kb
        from retrieval.library import get_library
        data = kb.load_chunks()
        lib = get_library()
        parents = data["parents"]
        children = data["children"]
        p_clauses = {p["id"]: {(ncode(children[i]["standard_code"]), str(children[i]["clause_id"]).strip())
                               for i in p["child_ids"]} for p in parents}
        c_to_pids = {}
        reps_map = {}
        for c in children:
            k = (ncode(c["standard_code"]), str(c["clause_id"]).strip())
            c_to_pids.setdefault(k, set()).add(c["parent_id"])
            if "强制性条文已废止" in (c.get("status") or "") and k not in reps_map:
                std, _ = lib.resolve_standard(c["standard_code"])
                reps, _ = lib.replacements(std, c["clause_id"]) if std else ([], "")
                reps_map[k] = {(ncode(rp["standard_code"]), str(rp["clause_id"]).strip()) for rp in reps}
        _PARENT_MAP = (c_to_pids, p_clauses, reps_map)
    except Exception:
        _PARENT_MAP = ({}, {}, {})
    return _PARENT_MAP


def judge_catalog_hits(r):
    """送给证据判定的证据目录条文集合 {(规范编号, 条文号)}（节点 18 的 evidence_catalog，含父块与补入的替代条文）。
    新评测记录直接取 judge_hits；旧 raw 文件据 hits 按父块与替代对照表重算。"""
    if r.get("judge_hits") is not None:
        return set(map(tuple, r["judge_hits"]))
    hits = set(map(tuple, r.get("hits") or []))
    if not hits:
        return set()
    c_to_pids, p_clauses, reps_map = _parent_expansion_maps()
    if not c_to_pids:
        return hits
    out = set(hits)
    for h in hits:
        for pid in c_to_pids.get(h, ()):
            out |= p_clauses.get(pid, set())
    for cl in list(out):
        out |= reps_map.get(cl, set())
    return out


def basis_cited(r):
    """回答【规范依据】实际列出的条文 {(规范编号, 条文号)}（引用召回用，验收整改 10/20）。旧的 raw 文件也能据 result 重算。"""
    res = r.get("result") or {}
    answer = res.get("answer") or ""
    if "【规范依据】" not in answer:
        return set()
    ids = set(re.findall(r"^\[(c[0-9]+)\]", answer.split("【规范依据】", 1)[1], re.M))
    return {(ncode(c["standard_code"]), c["clause_id"]) for c in res.get("citations") or [] if c.get("citation_id") in ids}


def score(q, r):
    s = {"route_ok": None if not q["expect_routes"] or r["tool"] == "get_clause" else r["route"] in q["expect_routes"],
         "mode_ok": r["mode"] in q["expect_modes"]}
    groups = [{key(c) for c in g} for g in q["required_citation_groups"] or [] if g]
    if groups and "OUTLINE" not in q["expect_routes"] and r["tool"] == "regulation_qa":
        hits = set(map(tuple, r["hits"]))
        s["recall"] = max(len(g & hits) / len(g) for g in groups)          # 检索召回：检索命中（原口径）
        jhits = judge_catalog_hits(r)
        s["judge_recall"] = max(len(g & jhits) / len(g) for g in groups)   # 送证据判定召回：进入节点 18 evidence_catalog（辅助指标）
        basis = basis_cited(r)
        s["cite_recall"] = max(len(g & basis) / len(g) for g in groups)    # 引用召回：【规范依据】实际引用
        allowed = set().union(*groups) | {key(c) for c in q["acceptable_citations"] or []}
        s["off_label_cites"] = len([c for c in map(tuple, r["cited"]) if c not in allowed])
    # 条件考核（10/20）：回答实际引用了已废止 / 含图表 / 引用附录的条文时才检查，未引用记为"不适用"（None），不算失败
    if q["involves_abolished"]:
        if r["mode"] == "DEPRECATED":   # 整本已废止规范：DEPRECATED 档位本身即为废止提示
            s["abolished_ok"] = True
        elif r.get("cited_abolished") or (r["tool"] == "get_clause" and r["deprecation"]):
            s["abolished_ok"] = bool(r["deprecation"] and r["replacements"])
        else:
            s["abolished_ok"] = None
    if q["expect_figure"]:
        s["figure_ok"] = bool(r["figures"]) if (r.get("cited_figure") or r["tool"] == "get_clause") else None
    if q["expect_appendix_hint"]:
        s["appendix_ok"] = bool(r["appendix_hint"]) if (r.get("cited_appendix") or r["tool"] == "get_clause") else None
    if q.get("expect_outline"):
        exp = outline_expect(q["expect_outline"])
        got = outline_got(r["outline"])
        s["outline_coverage"] = len(exp & got) / len(exp) if exp else None
        s["outline_missing"] = sorted(f"{a} {b}" for a, b in exp - got)
    return s


def version_lines(rows, scorer):
    """同一次运行按 LABEL_VERSIONS 中各版标注重新计分（只算该版题库中的题），返回报告行（11/07）。"""
    out = ["## 按其他版本标注计分（同一次运行）", "",
           "| 标注版本 | 题数 | 路由 | 档位 | 检索召回 | 送证据判定召回 | 引用召回 | 标注外引用（合计） |", "|---|---|---|---|---|---|---|---|"]
    for p in LABEL_VERSIONS:
        if not p.exists():
            continue
        qs = {q["id"]: q for q in json.loads(p.read_text(encoding="utf-8"))["questions"]}
        S = [scorer(qs[r["id"]], r) for r in rows if r["id"] in qs]

        def m(k):
            v = [s[k] for s in S if s.get(k) is not None]
            return f"{sum(v) / len(v):.1%}（{len(v)}）" if v else "—"
        out.append(f"| {p.name} | {len(S)} | {m('route_ok')} | {m('mode_ok')} | {m('recall')} | {m('judge_recall')} | {m('cite_recall')} | "
                   f"{sum(int(s.get('off_label_cites') or 0) for s in S)} |")
    return out + [""]


def model_line():
    """报告开头写出实际使用的模型（取自运行时配置，不写死文字；11/14 调度对比时报告第一行是写死的文字，造成误读）。"""
    m = config.model_summary()
    return f"- 实际模型（运行时配置）：嵌入 {m['embed']}；重排序 {m['rerank']}；检索流程对话节点（路由、证据判定） {m['llm_nodes']}"


def pct(a, b):
    return f"{a / b:.1%}（{a}/{b}）" if b else "—"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(DEFAULT))
    ap.add_argument("--concurrency", type=int, default=5)
    a = ap.parse_args()
    doc = json.loads(Path(a.file).read_text(encoding="utf-8"))
    qs = doc["questions"]
    single = [q for q in qs if not q.get("dialog")]
    skipped = [q["id"] for q in qs if q.get("dialog")]
    with ThreadPoolExecutor(a.concurrency) as ex:
        rows = list(ex.map(run_one, single))
    for q, r in zip(single, rows):
        r["score"] = score(q, r)
        print(r["id"], r["tool"], r["route"], r["mode"], r["score"], flush=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M") + "_" + doc.get("version", "devset").replace(".", "")
    with open(OUT / f"devset_eval_raw_{stamp}.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    S = [r["score"] for r in rows]

    def med(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else "—"

    def agg(k):
        vals = [s[k] for s in S if s.get(k) is not None]
        return vals
    rec = agg("recall")
    jrec = agg("judge_recall")
    crec = agg("cite_recall")
    L = [f"# 开发集评测（{doc.get('version')}，{doc.get('status', '')}）", "",
         model_line(),
         f"- 时间：{datetime.now():%Y-%m-%d %H:%M}；数据 {config.DATA_VERSION}；提示词 {config.PROMPT_VERSIONS}；检索 {config.RETRIEVAL_MODE}/{config.VECTOR_CANDIDATES}",
         f"- 题数：{len(qs)}；本次评测单轮题 {len(single)}；跳过多轮对话题 {len(skipped)}（{'、'.join(skipped)}，第 4 步再测）",
         f"- 题库状态：{doc.get('status', '')}", "",
         "| 指标 | 结果 |", "|---|---|",
         f"| 成功率（regulation_qa） | {pct(sum(r['ok'] for r in rows), len(rows))} |",
         f"| route 与预期一致（不含不考核路由的题） | {pct(sum(v for v in agg('route_ok')), len(agg('route_ok')))} |",
         f"| answer_mode 与预期一致 | {pct(sum(agg('mode_ok')), len(agg('mode_ok')))} |",
         f"| 检索召回（必须命中标注被检索到，取最佳组；不含 OUTLINE 题） | {sum(rec) / len(rec):.1%}（{len(rec)} 题；全中 {sum(v == 1 for v in rec)}，零中 {sum(v == 0 for v in rec)}） |",
         f"| 送证据判定召回（必须命中标注进入证据目录，取最佳组；辅助指标） | {sum(jrec) / len(jrec):.1%}（{len(jrec)} 题；全中 {sum(v == 1 for v in jrec)}，零中 {sum(v == 0 for v in jrec)}） |",
         f"| 引用召回（必须命中标注出现在【规范依据】中，取最佳组） | {sum(crec) / len(crec):.1%}（{len(crec)} 题；全中 {sum(v == 1 for v in crec)}，零中 {sum(v == 0 for v in crec)}） |",
         f"| 标注外引用（引用了必须命中与可接受条文之外的条文，仅参考） | 共 {sum(agg('off_label_cites'))} 条，涉及 {sum(1 for v in agg('off_label_cites') if v)} 题 |",
         f"| 已废止条文：附废止提示与替代条文（或无直接对应）（条件考核） | {pct(sum(agg('abolished_ok')), len(agg('abolished_ok')))}；不适用 {sum(1 for x in S if 'abolished_ok' in x and x['abolished_ok'] is None)} 题 |",
         f"| 含表格：附截图（条件考核） | {pct(sum(agg('figure_ok')), len(agg('figure_ok')))}；不适用 {sum(1 for x in S if 'figure_ok' in x and x['figure_ok'] is None)} 题 |",
         f"| 引用附录：提示相关附录（条件考核） | {pct(sum(agg('appendix_ok')), len(agg('appendix_ok')))}；不适用 {sum(1 for x in S if 'appendix_ok' in x and x['appendix_ok'] is None)} 题 |",
         f"| 要点数（FULL/LIMITED 回答）：折叠前中位数 / 最大值 | {med([r['items_total'] for r in rows if r.get('items_total')])} / {max([r.get('items_total') or 0 for r in rows])} |",
         f"| 要点数：折叠后（展示）中位数 / 最大值；发生折叠的题数 | {med([r['items_shown'] for r in rows if r.get('items_total')])} / {max([r.get('items_shown') or 0 for r in rows])}；{sum(1 for r in rows if (r.get('items_total') or 0) > (r.get('items_shown') or 0))} 题 |",
         f"| OUTLINE 目录覆盖预期章节（平均） | {sum(agg('outline_coverage')) / max(1, len(agg('outline_coverage'))):.1%}（{len(agg('outline_coverage'))} 题） |",
         f"| 待验证要点数 | {sum(r['pending'] for r in rows)} |",
         f"| answer_mode 分布 | {dict(Counter(r['mode'] for r in rows).most_common())} |",
         f"| 耗时中位数（秒，新加坡测得，仅供参考） | {sorted(r['seconds'] for r in rows)[len(rows) // 2]} |", ""]         + version_lines(rows, score) + [
         "## 逐题", "", "| 题号 | 类型 | 工具 | 预期路由 | 实际 | 预期档位 | 实际 | 检索召回 | 送证据判定召回 | 引用召回 | 其他检查 |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    by = {q["id"]: q for q in qs}
    for r in rows:
        q, s = by[r["id"]], r["score"]
        other = "；".join(f"{k}={v}" for k, v in s.items() if k not in ("route_ok", "mode_ok", "recall", "judge_recall", "cite_recall") and v not in (None, 0, []))
        flag = lambda ok: "" if ok in (None, True) else " ✗"
        L.append(f"| {r['id']} | {r['type']} | {r['tool']} | {'/'.join(q['expect_routes']) or '—'} | {r['route'] or '—'}{flag(s['route_ok'])} "
                 f"| {'/'.join(q['expect_modes'])} | {r['mode']}{flag(s['mode_ok'])} | "
                 f"{'' if s.get('recall') is None else f'{s['recall']:.0%}'} | "
                 f"{'' if s.get('judge_recall') is None else f'{s['judge_recall']:.0%}'} | "
                 f"{'' if s.get('cite_recall') is None else f'{s['cite_recall']:.0%}'} | {other} |")
    path = OUT / f"devset_eval_report_{stamp}.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
