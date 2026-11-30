# -*- coding: utf-8 -*-
"""Agent 全量开发集评测（第 4 步）：每题新开一个会话，单轮题发一条消息，多轮题（dialog）按顺序发送，以最后一轮计分。

考核：
- 工具选择：最后一轮实际调用的工具 vs expect_tool；
- 路由、档位、召回、条件考核（废止 / 附图 / 附录）、OUTLINE 覆盖：与 eval/devset_eval.py 同一套打分（score、qa_record）；
- 多轮：首轮路由 / 档位 vs first_turn_route / first_turn_mode；最后一轮改写 vs expect_rewrite（全文列出，人工抽查）；
  项目信息 vs expect_project_info（只比本系统支持的字段，其余字段列为"不支持"）；
- 两种召回（验收整改 10/20）：检索召回（检索命中，原口径）与引用召回（【规范依据】实际引用），退化判断以引用召回为准；
- 逐题对比：与上一次 Agent 评测（--compare）、与 regulation_qa 基线（--baseline，单轮题）；路由、档位对→错或引用召回下降记为退化；
- 耗时：整轮与各阶段的 P50 / P90 / 最大值，首轮预执行命中率（新加坡测得，仅供参考）。
不读取 tests/testset/。

用法（项目根目录）：.venv\\Scripts\\python -m eval.agent_eval [--baseline …] [--compare <raw.jsonl>] [--from-raw …] [--concurrency 4] [--only Q047,Q068]
输出：评测结果目录下的报告与明细文件
"""
import argparse
import json
import os
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "eval" / "results"
os.environ.setdefault("AGENT_DB", str(ROOT / "agent_data" / "agent_eval.db"))   # 评测会话单独存库，不混入线上日志

from retrieval import config  # noqa: E402
from retrieval.qa.project_context import FIELDS  # noqa: E402

from agent import core, glm, tools  # noqa: E402
from eval.devset_eval import DEFAULT, model_line, qa_record, score, pct, version_lines  # noqa: E402

BASELINE = OUT / "devset_eval_raw_20261020_1509_20.jsonl"   # 正式版 78 题、路由 v4 的 regulation_qa 基线
PREV_AGENT = OUT / "agent_eval_raw_20261020_1528.jsonl"     # 第 4 步验收时的 Agent 评测（验收整改后逐题对比）
# 工具原始结果从 core._last_raw 读取（首轮预执行在线程池中运行，不能用线程局部变量捕获）


def clause_record(r):
    mode = "DEPRECATED" if r["status"] == "整本规范已废止" else "GET_CLAUSE" if r["status"] == "找到" else "NOT_FOUND"
    return dict(tool="get_clause", route="", mode=mode, ok=True, hits=[], cited=[],
                deprecation=bool(r["deprecation"]["deprecated"]), replacements=len(r["replacements"]) or bool(r["replacement_note"]),
                figures=bool(r["figures"]), appendix_hint=bool(r["related_appendices"]), outline=[], pending=0, result=r)


def tool_record(name, r, out):
    if name == "regulation_qa":
        return qa_record(r)
    if name == "get_clause":
        return clause_record(r)
    if name == "search_clauses":
        return dict(tool="search_clauses", route="", mode="SEARCH", ok=True, hits=[], cited=[], deprecation=False,
                    replacements=False, figures=False, appendix_hint=False, outline=[], pending=0, result={})
    return dict(tool="", route="", mode=out["answer_mode"], ok=False, hits=[], cited=[], deprecation=False,
                replacements=False, figures=False, appendix_hint=False, outline=[], pending=0, result={})


def run_one(q):
    msgs = q["dialog"] or [q["question"]]
    sid = "eval-" + q["id"] + "-" + uuid.uuid4().hex[:8]
    turns = []
    t0 = time.time()
    for m in msgs:
        core._last_raw.pop(sid, None)
        try:
            out = core.chat(sid, m)
        except Exception as e:   # 记录后继续，不中断整批
            out = {"answer_mode": "ERROR", "answer": f"{type(e).__name__}: {e}"[:300], "tools": [], "route": "",
                   "rewritten_question": "", "project_info": {}, "timings": {}, "degraded": [], "project_updates": []}
        name, r = core._last_raw.pop(sid, (None, None))
        turns.append({"message": m, "tool": name if r is not None else "", "out": out, "raw": (name, r)})
    last = turns[-1]
    name, r = last["raw"]
    rec = tool_record(name if r is not None else None, r, last["out"])
    rec.update(id=q["id"], type=q["type"], messages=msgs, seconds=round(time.time() - t0, 1),
               agent_tool=rec["tool"], answer=last["out"]["answer"], rewritten=last["out"].get("rewritten_question", ""),
               project_info=last["out"].get("project_info") or {}, degraded=last["out"].get("degraded") or [],
               timings=[t["out"].get("timings", {}) for t in turns],
               turns=[{"message": t["message"], "tool": t["tool"], "mode": t["out"]["answer_mode"],
                       "route": t["out"].get("route", ""), "rewritten": t["out"].get("rewritten_question", ""),
                       "project_info": t["out"].get("project_info"), "project_updates": t["out"].get("project_updates"),
                       "tools": t["out"].get("tools"), "prefetch": t["out"].get("prefetch"),
                       "degraded": t["out"].get("degraded") or [], "fallback_from": t["out"].get("fallback_from") or "",
                       "answer": t["out"]["answer"],
                       "citations": (t["raw"][1] or {}).get("citations", []),
                       "standard_code": (t["raw"][1] or {}).get("standard_code", ""),
                       "clause_id": (t["raw"][1] or {}).get("clause_id", "")} for t in turns])
    return rec


def agent_score(q, r):
    s = score(q, r)
    s["tool_ok"] = r["agent_tool"] == q["expect_tool"]
    if q["dialog"]:
        if q.get("first_turn_route"):
            s["first_route_ok"] = r["turns"][0]["route"] == q["first_turn_route"]
        if q.get("first_turn_mode"):
            s["first_mode_ok"] = r["turns"][0]["mode"] == q["first_turn_mode"]
    exp = q.get("expect_project_info")
    if exp:
        sup = {k: v for k, v in exp.items() if k in FIELDS}
        got = r["project_info"]
        s["project_ok"] = all(str(got.get(k)) == str(v) for k, v in sup.items())
        s["project_unsupported"] = sorted(k for k in exp if k not in FIELDS)
    return s


def load_rows(path, qs_by_id, agent=False):
    """读已有 raw（regulation_qa 基线或上一次 Agent 评测），用当前题库与当前打分口径重新计分。"""
    out = {}
    if path and Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            q = qs_by_id.get(d["id"])
            if q is None:
                continue
            d["score"] = agent_score(q, d) if agent else score(q, d)
            out[d["id"]] = d
    return out


def med(xs):
    xs = sorted(x for x in xs if x is not None)
    return xs[len(xs) // 2] if xs else "—"


def quantile(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return "—"
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))]


def rate(rows, k):
    vals = [r["score"][k] for r in rows if r["score"].get(k) is not None]
    return (sum(vals) / len(vals) if vals else None), len(vals)


def fmt_rate(rows, k, ratio=False):
    v, n = rate(rows, k)
    if v is None:
        return "—"
    if ratio:
        return f"{v:.1%}（{n} 题）"
    return f"{v:.1%}（{round(v * n)}/{n}）"


def diff_rows(cur, prev):
    """逐题对比：路由对→错、档位对→错、引用召回下降记为退化（验收整改：退化以引用召回为准）。"""
    out = []
    for r in cur:
        b = prev.get(r["id"])
        if not b:
            continue
        bs, s = b["score"], r["score"]
        bad, better = [], []
        if bs.get("route_ok") and s.get("route_ok") is False:
            bad.append(f"路由 {b['route']} → {r['route']}")
        if not bs.get("route_ok") and bs.get("route_ok") is not None and s.get("route_ok"):
            better.append(f"路由 {b['route']} → {r['route']}")
        if bs.get("mode_ok") and not s.get("mode_ok"):
            bad.append(f"档位 {b['mode']} → {r['mode']}")
        if not bs.get("mode_ok") and s.get("mode_ok"):
            better.append(f"档位 {b['mode']} → {r['mode']}")
        bc, sc = bs.get("cite_recall"), s.get("cite_recall")
        if bc is not None and sc is not None and sc < bc:
            bad.append(f"引用召回 {bc:.0%} → {sc:.0%}")
        if bc is not None and sc is not None and sc > bc:
            better.append(f"引用召回 {bc:.0%} → {sc:.0%}")
        if bad or better:
            out.append((r["id"], "；".join(bad), "；".join(better), r.get("rewritten", "")))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(DEFAULT))
    ap.add_argument("--baseline", default=str(BASELINE), help="regulation_qa 直接调用的基线 raw（单轮题）")
    ap.add_argument("--compare", default=str(PREV_AGENT), help="上一次 Agent 评测的 raw，逐题对比")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--only", default="")
    ap.add_argument("--from-raw", default="", help="不重跑，读已有 agent_eval_raw_*.jsonl 重新计分出报告")
    a = ap.parse_args()
    doc = json.loads(Path(a.file).read_text(encoding="utf-8"))
    qs = doc["questions"]
    if a.only:
        keep = set(a.only.split(","))
        qs = [q for q in qs if q["id"] in keep]
    if a.from_raw:
        got = {d["id"]: d for d in map(json.loads, Path(a.from_raw).read_text(encoding="utf-8").splitlines())}
        qs = [q for q in qs if q["id"] in got]
        rows = [got[q["id"]] for q in qs]
    else:
        with ThreadPoolExecutor(a.concurrency) as ex:
            rows = list(ex.map(run_one, qs))
    for q, r in zip(qs, rows):
        r["score"] = agent_score(q, r)
        print(r["id"], r["agent_tool"], r["route"], r["mode"], r["score"], flush=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    if a.from_raw:
        stamp = Path(a.from_raw).stem.replace("agent_eval_raw_", "") + "_rescored"
    else:
        with open(OUT / f"agent_eval_raw_{stamp}.jsonl", "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, default=list) + "\n")

    by = {q["id"]: q for q in qs}
    base = load_rows(a.baseline, by)
    prev = load_rows(a.compare, by, agent=True) if a.compare != a.from_raw else {}
    single = [r for r in rows if not by[r["id"]]["dialog"]]
    multi = [r for r in rows if by[r["id"]]["dialog"]]
    prev_rows = [prev[r["id"]] for r in rows if r["id"] in prev]
    base_rows = [base[r["id"]] for r in single if r["id"] in base]
    S = [r["score"] for r in rows]
    cmp_prev = diff_rows(rows, prev)
    cmp_base = diff_rows(single, base)
    reg_prev = [i for i, b, _, _ in cmp_prev if b]
    reg_base = [i for i, b, _, _ in cmp_base if b]

    def na(k):
        return sum(1 for x in S if k in x and x[k] is None)

    prev_name = Path(a.compare).name if prev else "—"
    L = [f"# Agent 开发集评测（{doc.get('version')}，{doc.get('status', '')}）", "",
         model_line() + f"；调度模型 {glm.LABEL} {glm.MODEL}（agent/glm.py，AGENT_LLM={glm.PROVIDER}）",
         f"- 时间：{datetime.now():%Y-%m-%d %H:%M}；数据 {config.DATA_VERSION}；提示词 {config.PROMPT_VERSIONS}",
         f"- 题数：{len(rows)}（单轮 {len(single)}，多轮 {len(multi)}）",
         f"- 对比：上一次 Agent 评测 {prev_name}；regulation_qa 基线 {Path(a.baseline).name}（单轮题）。两者都用当前题库与当前口径重新计分",
         f"- 调度模型失败或超预算兜底的题：{[r['id'] for r in rows if r['degraded']] or '无'}", "",
         "## 汇总", "", "| 指标 | 本次 Agent | 上一次 Agent（同题） | regulation_qa 基线（单轮题） |", "|---|---|---|---|",
         f"| 工具选择与 expect_tool 一致 | {fmt_rate(rows, 'tool_ok')} | {fmt_rate(prev_rows, 'tool_ok') if prev_rows else '—'} | — |",
         f"| route 与预期一致 | {fmt_rate(rows, 'route_ok')} | {fmt_rate(prev_rows, 'route_ok') if prev_rows else '—'} | {fmt_rate(base_rows, 'route_ok')} |",
         f"| answer_mode 与预期一致 | {fmt_rate(rows, 'mode_ok')} | {fmt_rate(prev_rows, 'mode_ok') if prev_rows else '—'} | {fmt_rate(base_rows, 'mode_ok')} |",
         f"| answer_mode 一致（仅单轮题） | {fmt_rate(single, 'mode_ok')} | — | 同上 |",
         f"| 检索召回（检索命中，原口径） | {fmt_rate(rows, 'recall', True)} | {fmt_rate(prev_rows, 'recall', True) if prev_rows else '—'} | {fmt_rate(base_rows, 'recall', True)} |",
         f"| 引用召回（【规范依据】实际引用） | {fmt_rate(rows, 'cite_recall', True)} | {fmt_rate(prev_rows, 'cite_recall', True) if prev_rows else '—'} | {fmt_rate(base_rows, 'cite_recall', True)} |",
         f"| 引用召回（仅单轮题） | {fmt_rate(single, 'cite_recall', True)} | — | 同上 |",
         f"| 已废止条文（条件考核） | {fmt_rate(rows, 'abolished_ok')}；不适用 {na('abolished_ok')} | — | — |",
         f"| 含表格附截图（条件考核） | {fmt_rate(rows, 'figure_ok')}；不适用 {na('figure_ok')} | — | — |",
         f"| 附录提示（条件考核） | {fmt_rate(rows, 'appendix_ok')}；不适用 {na('appendix_ok')} | — | — |",
         f"| OUTLINE 目录覆盖 | {fmt_rate(rows, 'outline_coverage', True)} | — | — |",
         f"| 多轮：首轮路由 / 档位一致 | {fmt_rate(rows, 'first_route_ok')} / {fmt_rate(rows, 'first_mode_ok')} | — | — |",
         f"| 多轮：项目信息一致（只比支持的字段） | {fmt_rate(rows, 'project_ok')} | — | — |",
         f"| 相对上一次 Agent 退化（路由、档位对→错，引用召回下降） | {len(reg_prev)} 题：{'、'.join(reg_prev) or '无'} | — | — |",
         f"| 相对 regulation_qa 基线退化（单轮题） | {len(reg_base)} 题：{'、'.join(reg_base) or '无'} | — | — |",
         f"| answer_mode 分布 | {dict(Counter(r['mode'] for r in rows).most_common())} | — | — |", ""]
    # 耗时：每轮的各阶段与整轮 P50 / P90 / 最大值；与上一次 Agent 评测对比
    T = [t for r in rows for t in r["timings"] if t]
    PT = [t for r in prev_rows for t in r.get("timings") or [] if t]
    pf = [t.get("prefetch") for r in rows for t in r.get("turns") or [] if t.get("prefetch")]
    L += ["## 耗时（每轮，毫秒；新加坡测得，仅供参考）", "",
          f"- 首轮预执行：{len(pf)} 轮触发，命中 {pf.count('hit')} 轮，未命中（模型选了其他工具或闲聊）{pf.count('miss')} 轮", "",
          "| 阶段 | 本次 P50 | 本次 P90 | 本次最大 | 上一次 P50 | 上一次 P90 | 上一次最大 |", "|---|---|---|---|---|---|---|"]
    for k, label in (("total_ms", "整轮"), ("agent_ms", "Agent 调度（GLM 选工具与改写）"),
                     ("project_ms", "项目信息提取（与调度并行）"), ("tool_ms", "工具执行（预执行命中时为预执行耗时）"),
                     ("render_ms", "渲染与引用校对")):
        v = [t.get(k) for t in T]
        pv = [t.get(k) for t in PT]
        L.append(f"| {label} | {quantile(v, .5)} | {quantile(v, .9)} | {max([x for x in v if x is not None], default='—')} | "
                 f"{quantile(pv, .5)} | {quantile(pv, .9)} | {max([x for x in pv if x is not None], default='—')} |")
    for title, rows_cmp in (("与上一次 Agent 评测的逐题差异", cmp_prev), ("与 regulation_qa 基线的逐题差异（单轮题）", cmp_base)):
        L += ["", f"## {title}", "", "| 题号 | 退化 | 改善 | 传给工具的问题 |", "|---|---|---|---|"]
        L += [f"| {i} | {b or '—'} | {g or '—'} | {w} |" for i, b, g, w in rows_cmp] or ["| — | 无差异 | | |"]
    L += ["", "## 多轮对话题（改写全文，人工抽查）", ""]
    for r in multi:
        q, s = by[r["id"]], r["score"]
        L.append(f"### {r['id']} {q['type']}")
        L.append("")
        for i, t in enumerate(r["turns"], 1):
            L.append(f"- 第 {i} 轮：{t['message']} → 工具 {t['tool'] or '无'}，路由 {t['route'] or '—'}，档位 {t['mode']}；改写：{t['rewritten'] or '—'}；项目信息 {t['project_info'] or '{}'}")
        L.append(f"- 预期改写：{q['expect_rewrite']}；预期项目信息：{q['expect_project_info']}")
        L.append(f"- 得分：{ {k: v for k, v in s.items() if v not in (None, [])} }")
        L.append("")
    L += version_lines(rows, agent_score)  # 同一次运行另按 v2.0 / v2.0.1 / v2.1 标注计分（11/07；v2.1 自 11/08）
    L += ["## 逐题", "", "| 题号 | 类型 | 预期工具 | 实际 | 预期路由 | 实际 | 预期档位 | 实际 | 检索召回 | 引用召回 | 其他 |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    flag = lambda ok: "" if ok in (None, True) else " ✗"
    pc_ = lambda v: "" if v is None else f"{v:.0%}"
    for r in rows:
        q, s = by[r["id"]], r["score"]
        other = "；".join(f"{k}={v}" for k, v in s.items()
                         if k not in ("route_ok", "mode_ok", "recall", "cite_recall", "tool_ok") and v not in (None, 0, []))
        L.append(f"| {r['id']} | {r['type']} | {q['expect_tool']} | {r['agent_tool'] or '无'}{flag(s['tool_ok'])} | "
                 f"{'/'.join(q['expect_routes']) or '—'} | {r['route'] or '—'}{flag(s['route_ok'])} | "
                 f"{'/'.join(q['expect_modes'])} | {r['mode']}{flag(s['mode_ok'])} | "
                 f"{pc_(s.get('recall'))} | {pc_(s.get('cite_recall'))} | {other} |")
    path = OUT / f"agent_eval_report_{stamp}.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
