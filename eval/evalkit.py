# -*- coding: utf-8 -*-
"""服务器端一键评测的核心（第 5.2 步）：题库兼容、计分、底线项、运行有效性、达标判断、报告。

由 scripts/run_eval.py 调用；计分沿用 eval/devset_eval.py（regulation_qa 直接调用）与 eval/agent_eval.py（经 Agent）。
不读取 tests/testset/ 下的题目：测试集文件只由项目开发者在服务器上通过 --file 提供。

口径：
- 题库字段与开发集相同（format 说明见 devset_v2.0.json）。测试集额外字段（devset_overlap、student_original、revision_notes、
  notes 等）一律忽略；缺少的字段按"不考核"补默认值：expect_modes / expect_routes / expect_tool 为空不考核档位 / 路由 / 工具，
  required_citation_groups 为空不计召回，first_turn_route 为 null 不考核首轮路由；单轮题有 expect_project_info 时同样比对；
- 去掉高重叠题：devset_overlap 以"高"开头的题视为与开发集高度重叠，另给去掉这些题后的指标；
- 底线项（应为 0）：
  · 依据不符要点：回答正文展示的结论性要点中，没有引用、或所引条文全部未通过引用校对（audit ≠ passed）的要点数；
  · 废止条文当作现行：回答正文引用了已废止的强制性条文，却没有给出废止提示；
- 运行有效性：因超时或出错失败的轮次（regulation_qa 出错，或因整轮预算 / 调度模型失败 / 降级检索失败而 FALLBACK）
  超过总轮次的 5% 时，该次运行无效（网络或服务不稳定）；另统计千问侧重试 / 出错 / 429（regulation_qa 日志）与 GLM 侧失败 / 429；
- 达标：至少 2 次有效的 Agent 运行，取平均：工具选择 ≥ 95%；底线项为 0；多轮项目信息全部一致；
  开发集另与基线（第 4 步 15:49 与 16:00 两次的平均）逐项对比：路由、档位、引用召回各下降不超过 2 个百分点，条件考核不下降。
"""
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

DEFAULTS = {"type": "", "question": None, "dialog": None, "expect_routes": [], "expect_tool": "regulation_qa",
            "expect_modes": [], "should_refuse": False, "involves_abolished": False, "expect_figure": False,
            "expect_appendix_hint": False, "required_citation_groups": [], "acceptable_citations": [], "answer_points": [],
            "expect_outline": None, "expect_rewrite": None, "expect_project_info": None, "first_turn_route": None,
            "first_turn_mode": None}
INVALID_SHARE = 0.05            # 失败轮次占比超过它，该次运行无效
TOOL_MIN = 0.95                 # 工具选择达标线
BASELINE_MAX_DROP = 0.02        # 与基线相比，路由、档位、引用召回最多下降 2 个百分点
GAP_ALERT = 0.10                # 测试集与开发集差距超过 10 个百分点醒目提示
INFRA_MARKS = ("预算", "调度模型调用失败", "改用条文列表也失败", "剩余时间不足", "超时")

# 指标：键、名称、是否百分比（False 为计数）
METRICS = [("tool_ok", "工具选择与预期一致"), ("route_ok", "路由与预期一致"), ("mode_ok", "档位与预期一致"),
           ("recall", "检索召回（必须命中标注被检索到）"),
           ("judge_recall", "送证据判定召回（必须命中标注进入证据目录，辅助指标）"),
           ("cite_recall", "引用召回（必须命中标注出现在【规范依据】中）"),
           ("abolished_ok", "已废止条文附废止提示（条件考核）"), ("figure_ok", "含表格条文附截图（条件考核）"),
           ("appendix_ok", "引用附录时提示附录（条件考核）"), ("outline_coverage", "目录覆盖预期章节"),
           ("first_route_ok", "多轮：首轮路由"), ("first_mode_ok", "多轮：首轮档位"), ("project_ok", "项目信息一致")]
COUNT_METRICS = [("bad_items", "底线项：依据不符要点（个）"), ("abolished_as_current", "底线项：废止条文当作现行（题）")]
GAP_KEYS = ["tool_ok", "route_ok", "mode_ok", "recall", "cite_recall"]
SHORT = {"tool_ok": "工具", "route_ok": "路由", "mode_ok": "档位", "abolished_ok": "废止提示", "figure_ok": "附图",
         "appendix_ok": "附录提示", "first_route_ok": "首轮路由", "first_mode_ok": "首轮档位", "project_ok": "项目信息"}
NUMS = "一二三四五六七八九十"


# ---------------------------------------------------------------- 题库

def normalize(q):
    out = {k: (v.copy() if isinstance(v, (list, dict)) else v) for k, v in DEFAULTS.items()}
    for k, v in q.items():
        if k in DEFAULTS and v is not None:
            out[k] = v
    out["id"] = str(q.get("id") or "").strip()
    out["devset_overlap"] = str(q.get("devset_overlap") or "")
    out["notes"] = str(q.get("notes") or "")
    for k in ("expect_routes", "expect_modes", "required_citation_groups", "acceptable_citations", "answer_points"):
        if not isinstance(out[k], list):
            out[k] = []
    if out["dialog"] is not None and not isinstance(out["dialog"], list):
        out["dialog"] = None
    return out


def load_set(path):
    """返回 (题库元信息, 题目列表, 警告列表)。缺 id 或缺问题的题跳过并给警告；未知字段忽略。"""
    doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    raw = doc["questions"] if isinstance(doc, dict) else doc
    qs, warns, seen = [], [], set()
    for i, q in enumerate(raw, 1):
        n = normalize(q if isinstance(q, dict) else {})
        if not n["id"]:
            warns.append(f"第 {i} 题没有 id，已跳过")
            continue
        if n["id"] in seen:
            warns.append(f"{n['id']} 重复，只保留第一题")
            continue
        if not (n["dialog"] or (n["question"] or "").strip()):
            warns.append(f"{n['id']} 没有问题文本（question / dialog 都为空），已跳过")
            continue
        seen.add(n["id"])
        qs.append(n)
    meta = {"version": doc.get("version", "") if isinstance(doc, dict) else "", "status": doc.get("status", "") if isinstance(doc, dict) else ""}
    return meta, qs, warns


def is_high_overlap(q):
    return q.get("devset_overlap", "").strip().startswith("高")


def messages_of(q):
    return list(q["dialog"]) if q["dialog"] else [q["question"]]


def question_text(q):
    return " ／ ".join(messages_of(q))


def reference_points(q):
    pts = []
    for p in q.get("answer_points") or []:
        pts.append(p.get("要点", "") if isinstance(p, dict) else str(p))
    return "；".join(x for x in pts if x)


# ---------------------------------------------------------------- 底线项

_ITEM_RE = re.compile(r"^\s*\d+\.\s+(.+)$", re.M)
_REF_RE = re.compile(r"\[(c[0-9]+)\]")


def bottom_line(result):
    """regulation_qa 的结果（含 answer、citations）→ (依据不符要点数, 是否把废止条文当作现行)。"""
    if not result:
        return 0, False
    answer = result.get("answer") or ""
    body = answer.split("【规范依据】")[0].split("【尚无法确认】")[0]
    cites = {c.get("citation_id"): c for c in result.get("citations") or []}
    bad, shown = 0, set()
    for m in _ITEM_RE.finditer(body):
        refs = _REF_RE.findall(m.group(1))
        shown |= set(refs)
        if not refs or not any((cites.get(r) or {}).get("audit") == "passed" for r in refs):
            bad += 1
    abolished = any(((cites.get(r) or {}).get("deprecation") or {}).get("deprecated") for r in shown)
    as_current = abolished and not (result.get("deprecation_notices") or [])
    return bad, as_current


# ---------------------------------------------------------------- 计分

def score_record(q, rec, agent):
    """沿用开发集计分；补上"预期为空不考核"与底线项。"""
    from eval.agent_eval import agent_score
    from eval.devset_eval import score
    s = agent_score(q, rec) if agent else score(q, rec)
    if not q["expect_modes"]:
        s["mode_ok"] = None
    if not q.get("expect_tool"):
        s["tool_ok"] = None
    if not q.get("expect_project_info"):
        s.pop("project_ok", None)
    if rec.get("tool") == "regulation_qa":
        bad, cur = bottom_line(rec.get("result"))
        s["bad_items"], s["abolished_as_current"] = bad, int(cur)
    else:
        s["bad_items"], s["abolished_as_current"] = 0, 0
    return s


def met_expectation(s):
    """是否达预期：适用的各项都不为 False，召回为 100%，底线项为 0。返回 (bool, 原因列表)。"""
    why = []
    for k in ("tool_ok", "route_ok", "mode_ok", "abolished_ok", "figure_ok", "appendix_ok", "first_route_ok",
              "first_mode_ok", "project_ok"):
        if s.get(k) is False:
            why.append(SHORT[k] + "不符")
    if s.get("cite_recall") is not None and s["cite_recall"] < 1:
        why.append(f"引用召回 {s['cite_recall']:.0%}")
    if s.get("outline_coverage") is not None and s["outline_coverage"] < 1:
        why.append(f"目录覆盖 {s['outline_coverage']:.0%}")
    if s.get("bad_items"):
        why.append(f"依据不符要点 {s['bad_items']} 个")
    if s.get("abolished_as_current"):
        why.append("废止条文当作现行")
    return not why, why


# ---------------------------------------------------------------- 运行有效性

def turn_failed(turn):
    """Agent 的一轮是否因超时或出错失败。turn：agent_eval.run_one 记录的每轮信息。"""
    if any(t.get("name") == "regulation_qa" and t.get("error") for t in turn.get("tools") or []):
        return True
    if turn.get("mode") == "FALLBACK":
        return any(any(m in d for m in INFRA_MARKS) for d in turn.get("degraded") or [] if "项目信息" not in d)
    return False


def record_turns(rec, kind):
    """返回 [(是否失败, 耗时秒)]：qa 直接调用每题一轮；Agent 每个对话轮次一轮。"""
    if kind == "qa":
        failed = rec.get("tool") == "regulation_qa" and not rec.get("ok", True)
        return [(failed, rec.get("seconds"))]
    out = []
    for t, tm in zip(rec.get("turns") or [], rec.get("timings") or []):
        out.append((turn_failed(t), (tm or {}).get("total_ms", 0) / 1000 if tm else None))
    return out


def qa_log_stats(log_dir):
    """千问侧：从 regulation_qa 日志统计调用、失败的请求（即触发重试的次数）、出错的题、HTTP 429。"""
    st = Counter()
    for f in sorted(Path(log_dir).glob("qa_*.jsonl")) if Path(log_dir).exists() else []:
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            st["qa_calls"] += 1
            st["qwen_requests"] += d.get("llm_calls", 0)
            bad = [c for c in d.get("llm_retries") or [] if c.get("outcome") != "ok"]
            st["qwen_retries"] += len(bad)
            st["qwen_429"] += sum("429" in (c.get("detail") or "") for c in bad)
            if d.get("status") != "ok":
                st["qa_errors"] += 1
                st["qwen_429"] += "429" in (d.get("error") or "")
    return dict(st)


def validity(rows, kind, qwen, glm_stats):
    turns = [t for r in rows for t in record_turns(r, kind)]
    failed = sum(1 for f, _ in turns if f)
    share = failed / len(turns) if turns else 0.0
    return {"turns": len(turns), "failed_turns": failed, "failed_share": round(share, 4), "valid": share <= INVALID_SHARE,
            "qwen_requests": qwen.get("qwen_requests", 0), "qwen_retries": qwen.get("qwen_retries", 0),
            "qwen_429": qwen.get("qwen_429", 0), "qa_errors": qwen.get("qa_errors", 0),
            "glm_requests": glm_stats.get("requests", 0), "glm_failures": glm_stats.get("failures", 0),
            "glm_429": glm_stats.get("429", 0), "glm_timeouts": glm_stats.get("timeout", 0)}


# ---------------------------------------------------------------- 指标与达标判断

def metrics(rows, keep=None):
    """rows：[{"id", "score"}]；返回 {指标: {"value", "n"}}（百分比指标为平均值，计数指标为合计）。keep：只算这些题。"""
    out = {}
    use = [r for r in rows if keep is None or r["id"] in keep]
    for k, _ in METRICS:
        v = [r["score"][k] for r in use if r["score"].get(k) is not None]
        out[k] = {"value": (sum(v) / len(v)) if v else None, "n": len(v)}
    for k, _ in COUNT_METRICS:
        out[k] = {"value": sum(int(r["score"].get(k) or 0) for r in use), "n": len(use)}
    return out


def average(metric_list):
    """多次运行的指标取平均（各次都有值时）。"""
    out = {}
    keys = [k for k, _ in METRICS] + [k for k, _ in COUNT_METRICS]
    for k in keys:
        vals = [m[k]["value"] for m in metric_list if m.get(k) and m[k]["value"] is not None]
        out[k] = {"value": sum(vals) / len(vals) if vals else None, "n": max((m[k]["n"] for m in metric_list if m.get(k)), default=0)}
    return out


def judge(set_kind, agent_runs, baseline=None):
    """agent_runs：[{"metrics", "validity"}]。返回 {"verdict", "headline", "checks", "valid_runs"}。
    verdict：pass / fail / invalid / insufficient / qa_only。"""
    if not agent_runs:
        return {"verdict": "qa_only", "headline": "本次只运行了 regulation_qa 直接调用，不给达标结论（结果仅供参考）。",
                "checks": [], "valid_runs": 0}
    valid = [r for r in agent_runs if r["validity"]["valid"]]
    if len(valid) < 2:
        if len(valid) < len(agent_runs):
            return {"verdict": "invalid", "headline": f"本次无效，需要换时段重跑：{len(agent_runs) - len(valid)} 次运行因网络或服务不稳定判为无效，有效运行不足 2 次。",
                    "checks": [], "valid_runs": len(valid)}
        return {"verdict": "insufficient", "headline": "有效运行不足 2 次，不给达标结论（结果仅供参考；正式验收请用 --runs 2）。",
                "checks": [], "valid_runs": len(valid)}
    avg = average([r["metrics"] for r in valid])
    checks = []

    def add(name, need, got, ok):
        checks.append({"item": name, "need": need, "got": got, "ok": ok})
    t = avg["tool_ok"]["value"]
    add("工具选择", "≥ 95%", pct(t), t is not None and t >= TOOL_MIN)
    for k, label in COUNT_METRICS:
        worst = max(r["metrics"][k]["value"] for r in valid)
        add(label.split("（")[0], "每次运行均为 0", f"最多 {worst}", worst == 0)
    p = avg["project_ok"]["value"]
    if p is not None:
        add("项目信息全部一致", "100%", pct(p), all(r["metrics"]["project_ok"]["value"] in (None, 1.0) for r in valid))
    if set_kind == "dev" and baseline:
        b = baseline["metrics"]
        # 11/07：开发集 v2.1 比基线多 GB 50016 新增题，与基线比较时只算基线题库（v2.0）中的题（run_eval 给出 metrics_base）
        ab = average([r.get("metrics_base") or r["metrics"] for r in valid])
        for k in ("route_ok", "mode_ok", "cite_recall"):
            if ab[k]["value"] is None or b.get(k, {}).get("value") is None:
                continue
            d = ab[k]["value"] - b[k]["value"]
            add(f"{dict(METRICS)[k].split('（')[0]}（与基线比）", "下降不超过 2 个百分点",
                f"{pct(ab[k]['value'])}（基线 {pct(b[k]['value'])}，{d * 100:+.1f}）", d >= -BASELINE_MAX_DROP - 1e-9)
        for k in ("abolished_ok", "figure_ok", "appendix_ok"):
            if ab[k]["value"] is None or b.get(k, {}).get("value") is None:
                continue
            add(f"{dict(METRICS)[k].split('（')[0]}（与基线比）", "不下降",
                f"{pct(ab[k]['value'])}（基线 {pct(b[k]['value'])}）", ab[k]["value"] >= b[k]["value"] - 1e-9)
    ok = all(c["ok"] for c in checks)
    fails = [c["item"] for c in checks if not c["ok"]]
    headline = (f"达标：{len(valid)} 次有效运行的平均结果满足全部达标线。" if ok else
                f"不达标：{'、'.join(fails)} 未满足达标线（{len(valid)} 次有效运行的平均）。")
    return {"verdict": "pass" if ok else "fail", "headline": headline, "checks": checks, "valid_runs": len(valid), "average": avg}


def gaps(test_avg, dev_avg):
    """测试集与开发集的差距（百分点，测试集 − 开发集）。"""
    out = []
    for k in GAP_KEYS:
        a, b = (test_avg.get(k) or {}).get("value"), (dev_avg.get(k) or {}).get("value")
        if a is None or b is None:
            continue
        d = (a - b) * 100
        out.append({"key": k, "label": dict(METRICS)[k].split("（")[0], "test": a, "dev": b, "diff": d, "alert": d <= -GAP_ALERT * 100})
    return out


def pct(v):
    return "—" if v is None else f"{v:.1%}"


def quantiles(vals):
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None, None, None
    q = lambda p: v[min(len(v) - 1, int(round(p * (len(v) - 1))))]
    return q(.5), q(.9), v[-1]


# ---------------------------------------------------------------- 报告

def fmt_metric(m, k):
    if m is None or k not in m or m[k]["value"] is None:
        return "—"
    if k in dict(COUNT_METRICS):
        return f"{m[k]['value']:g}"
    return pct(m[k]["value"])


def write_conclusion(path, ctx):
    """ctx：run_eval 汇总的所有信息。写 结论.md（面向非开发者）。"""
    L = []
    sec = iter(NUMS)
    kind_name = "开发集" if ctx["set_kind"] == "dev" else "测试集"
    L += [f"# {kind_name}评测结论（{ctx['started']}，{ctx['host_note']}）", "", f"**{ctx['judgement']['headline']}**", ""]
    if ctx.get("gap_alert"):
        L += [f"**⚠ 注意：测试集比开发集低 10 个百分点以上的指标：{ctx['gap_alert']}。这说明系统可能只是“擅长开发集”，请把结果发给开发侧分析。**", ""]
    L += [f"- 题库：{ctx['set_file_name']}（{ctx['set_version']}），共 {ctx['n_questions']} 题（单轮 {ctx['n_single']}、多轮 {ctx['n_multi']}）"
          + (f"；其中与开发集高度重叠 {ctx['n_high']} 题" if ctx["set_kind"] == "test" else ""),
          f"- 运行：{ctx['runs_desc']}；并发 {ctx['concurrency']}；版本 {ctx['version']}",
          f"- 题库警告：{'；'.join(ctx['warnings']) or '无'}", ""]
    agent_runs = ctx["agent_runs"]
    if agent_runs:
        L += [f"## {next(sec)}、汇总（经 Agent，与线上相同的问答流程）", ""]
        head = "| 指标 | " + " | ".join(f"第 {i} 次{'' if r['validity']['valid'] else '（无效）'}" for i, r in enumerate(agent_runs, 1)) \
               + " | 有效运行平均 |" + (" 基线（第 4 步两次平均） |" if ctx.get("baseline") else "")
        L += [head, "|---" * (head.count("|") - 1) + "|"]
        avg = ctx["judgement"].get("average") or average([r["metrics"] for r in agent_runs if r["validity"]["valid"]] or [r["metrics"] for r in agent_runs])
        for k, label in METRICS + COUNT_METRICS:
            if all(r["metrics"][k]["value"] is None for r in agent_runs):
                continue
            row = f"| {label} | " + " | ".join(fmt_metric(r["metrics"], k) for r in agent_runs) + f" | {fmt_metric(avg, k)} |"
            if ctx.get("baseline"):
                row += f" {fmt_metric(ctx['baseline']['metrics'], k)} |"
            L.append(row)
        L.append("")
    if ctx.get("qa_run"):
        q = ctx["qa_run"]
        L += [f"## {next(sec)}、regulation_qa 直接调用（只测检索问答本身，单轮题）", "", "| 指标 | 结果 |", "|---|---|"]
        for k, label in METRICS + COUNT_METRICS:
            if q["metrics"][k]["value"] is not None and k not in ("tool_ok", "first_route_ok", "first_mode_ok", "project_ok"):
                L.append(f"| {label} | {fmt_metric(q['metrics'], k)} |")
        L.append("")
    L += [f"## {next(sec)}、达标线对照", ""]
    if ctx["judgement"]["checks"]:
        L += ["| 项目 | 要求 | 结果 | 是否满足 |", "|---|---|---|---|"]
        L += [f"| {c['item']} | {c['need']} | {c['got']} | {'✓' if c['ok'] else '✗'} |" for c in ctx["judgement"]["checks"]]
    else:
        L.append(f"本次不做达标判断：{ctx['judgement']['headline']}")
    L.append("")
    L += [f"## {next(sec)}、运行有效性", "",
          f"判定规则：因超时或出错失败的轮次超过总轮次的 {INVALID_SHARE:.0%} 时，该次运行无效（网络或服务不稳定），建议换时段重跑。", "",
          "| 运行 | 轮次 | 失败轮次（占比） | 千问请求 / 失败重试 / 429 | 出错的题 | GLM 请求 / 失败 / 429 | 判定 |", "|---|---|---|---|---|---|---|"]
    for name, v in ctx["validity_rows"]:
        L.append(f"| {name} | {v['turns']} | {v['failed_turns']}（{v['failed_share']:.1%}） | {v['qwen_requests']} / {v['qwen_retries']} / {v['qwen_429']} | "
                 f"{v['qa_errors']} | {v['glm_requests']} / {v['glm_failures']} / {v['glm_429']} | {'有效' if v['valid'] else '**无效（网络或服务不稳定）**'} |")
    L.append("")
    if any(not v["valid"] for _, v in ctx["validity_rows"]):
        L += ["有无效的运行：请换一个时段（如夜间、无人使用时）重新运行同一条命令；如果反复无效，把这个 zip 发给开发侧排查。", ""]
    L += [f"## {next(sec)}、耗时（本次运行所在的服务器测得，秒）", "", "| 运行 | P50 | P90 | 最大值 |", "|---|---|---|---|"]
    for name, (a, b, c) in ctx["timing_rows"]:
        L.append(f"| {name} | {a if a is None else round(a, 1)} | {b if b is None else round(b, 1)} | {c if c is None else round(c, 1)} |")
    L.append("")
    if ctx["set_kind"] == "test" and agent_runs:
        L += [f"## {next(sec)}、去掉高重叠题后的指标", "", f"去掉 devset_overlap 以“高”开头的 {ctx['n_high']} 题后（有效运行平均）：", "",
              "| 指标 | 全部题 | 去掉高重叠题 |", "|---|---|---|"]
        for k, label in METRICS + COUNT_METRICS:
            a, b = ctx["avg_all"], ctx["avg_low"]
            if a[k]["value"] is None and b[k]["value"] is None:
                continue
            L.append(f"| {label} | {fmt_metric(a, k)} | {fmt_metric(b, k)} |")
        L.append("")
        L += [f"## {next(sec)}、测试集与开发集的差距", ""]
        if ctx.get("gaps"):
            L += [f"对比的开发集结果：{ctx['dev_ref']}", "", "| 指标 | 测试集 | 开发集 | 差距（百分点） |", "|---|---|---|---|"]
            for g in ctx["gaps"]:
                L.append(f"| {g['label']} | {pct(g['test'])} | {pct(g['dev'])} | {'**' if g['alert'] else ''}{g['diff']:+.1f}{'（超过 10 个百分点）**' if g['alert'] else ''} |")
        else:
            L.append("这台服务器上还没有开发集的评测结果，先运行一次 `--set dev` 再对比。")
        L.append("")
    L += [f"## {next(sec)}、未达预期的题", "", "（每题列出未达预期的运行与原因；完整回答见 明细.xlsx）", "", "| 题号 | 问题 | 运行 | 原因 |", "|---|---|---|---|"]
    if ctx["misses"]:
        for qid, text, runs, why in ctx["misses"]:
            L.append(f"| {qid} | {text[:60]} | {runs} | {why} |")
    else:
        L.append("| — | 无 | | |")
    L += ["", "## 文件说明", "", "- 结论.md：本文件；", "- 明细.xlsx：每题每次运行的问题、改写、工具、路由、档位、引用、召回、是否达预期、参考答案要点与完整回答，供人工抽检；",
          "- raw.jsonl：原始记录（开发侧分析用）；", "- 把整个 zip 文件发给开发侧即可。"]
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")


def write_detail_xlsx(path, ctx, records):
    """明细.xlsx：每题每次运行一行。records：[(运行名, q, rec, score)]。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "明细"
    head = ["运行", "题号", "类型", "高重叠", "问题（多轮用 ／ 分隔）", "传给工具的问题（最后一轮）", "预期工具", "实际工具", "预期路由", "实际路由",
            "预期档位", "实际档位", "引用条文", "检索召回", "引用召回", "是否达预期", "未达预期原因", "网络/服务失败", "耗时（秒）",
            "参考答案要点", "出题备注", "完整回答"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
    red = PatternFill("solid", fgColor="FDE2E1")
    for run, q, rec, s in records:
        ok, why = met_expectation(s)
        kind = "qa" if run == "qa" else "agent"
        turns = record_turns(rec, kind)
        failed = any(f for f, _ in turns)
        secs = sum(x for _, x in turns if x) if turns else None
        cites = "；".join(f"{a} {b}" for a, b in rec.get("cited") or [])
        answer = rec.get("answer") or (rec.get("result") or {}).get("answer") or ""
        if not answer and rec.get("tool") == "get_clause":
            answer = json.dumps({k: (rec.get("result") or {}).get(k) for k in ("status", "standard_code", "clause_id", "text")}, ensure_ascii=False)
        pc = lambda v: "" if v is None else f"{v:.0%}"
        ws.append([run_label(run), q["id"], q["type"], "是" if is_high_overlap(q) else "", question_text(q),
                   rec.get("rewritten") or (q["question"] if kind == "qa" else ""), q.get("expect_tool") or "",
                   rec.get("agent_tool", rec.get("tool", "")) or "", "/".join(q["expect_routes"]), rec.get("route") or "",
                   "/".join(q["expect_modes"]), rec.get("mode") or "", cites, pc(s.get("recall")), pc(s.get("cite_recall")),
                   "是" if ok else "否", "；".join(why), "是" if failed else "", round(secs, 1) if secs else "",
                   reference_points(q), q.get("notes") or "", answer[:32000]])
        if not ok:
            for c in ws[ws.max_row][:17]:
                c.fill = red
    widths = [9, 7, 12, 6, 40, 36, 12, 12, 16, 16, 14, 10, 30, 8, 8, 8, 30, 8, 8, 40, 20, 80]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "C2"
    s2 = wb.create_sheet("汇总")
    s2.append(["指标"] + [run_label(n) for n, _ in ctx["metric_cols"]])
    for k, label in METRICS + COUNT_METRICS:
        s2.append([label] + [fmt_metric(m, k) for _, m in ctx["metric_cols"]])
    s2.column_dimensions["A"].width = 40
    wb.save(path)


def run_label(run):
    if run == "qa":
        return "regulation_qa"
    m = re.match(r"agent(\d+)$", run)
    return f"Agent 第{m.group(1)}次" if m else run


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M")
