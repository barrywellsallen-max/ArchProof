# -*- coding: utf-8 -*-
"""本机 / 服务器一键评测：开发集可交回 zip，测试集只在独立评分会话中处理，开发侧只收汇总。

在 app 容器内运行（见 docs/部署说明.md"自行评测"）：
    docker compose exec app python scripts/run_eval.py --set dev --runs 2
    docker compose exec app python scripts/run_eval.py --set test --file /data/eval_input/testset_v1.0.json --runs 2
常用参数：
    --only qa | agent      只跑 regulation_qa 直接调用 / 只跑 Agent（默认两者都跑：regulation_qa 1 次 + Agent --runs 次）
    --concurrency N        并发（默认 1，最大 3；评测与线上服务共用模型 Key，并发越高越可能触发限流）
    --yes                  跳过开始前的确认
    --force                有用户正在使用时也直接运行（不再二次确认）
    --resume [目录]        从断点续跑（不写目录时取同一题库最近一次没跑完的结果目录）
与线上隔离：评测写独立数据库 /data/eval/eval.db（不写线上 agent.db，不占用户每日额度，不进管理后台统计）；
regulation_qa 的调用日志写到本次结果目录的 logs/ 下。Docker 结果写到 /data/eval_results/日期_时间_dev 或 _test/，最后打包为 zip；
本机默认结果与评测库放在仓库上一级的建筑Agent-评测结果/，可用 --results-dir、--db 或环境变量覆盖。
不读取 tests/testset/：测试集文件只由 --file 指定（放在 /data/eval_input/，不打进镜像、不入库）。
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEV_SET = ROOT / "tests" / "devset" / "devset_v2.2.json"   # 11/27 起 v2.2（118 题，审核全部采纳）
# 与基线（dev_agent_step4，按 v2.0 的 78 题生成）比较时只算 v2.0 中的题，新增题不进入基线比较
BASELINE_SET = ROOT / "tests" / "devset" / "devset_v2.0.json"
BASELINE = ROOT / "eval" / "baselines" / "dev_agent_step4.json"
def in_docker():
    return Path("/.dockerenv").exists() or (Path("/data").is_dir() and os.access("/data", os.W_OK))


def default_paths():
    local = ROOT.parent / "建筑Agent-评测结果"
    docker = in_docker()
    return (Path(os.environ.get("EVAL_RESULTS_DIR") or ("/data/eval_results" if docker else local)),
            Path(os.environ.get("EVAL_DB") or ("/data/eval/eval.db" if docker else local / "eval.db")))


def protect_test_paths(*paths):
    """在读取或创建文件前解析路径，包含 Windows 大小写、.. 和目录联接。"""
    for path in paths:
        if path is not None and Path(path).resolve().is_relative_to(ROOT.resolve()):
            raise ValueError("测试集文件、结果与评测库必须位于仓库外，避免题目或逐题结果入库")
MAX_CONCURRENCY = 3
EST_QA_S, EST_TURN_S = 15, 20          # 粗略估计：regulation_qa 每题约 15 秒，Agent 每轮约 20 秒（国内服务器）
ONLINE_WINDOW_S = 600                   # 检查线上最近 10 分钟是否有人提问


def parse_args(argv):
    results, db = default_paths()
    ap = argparse.ArgumentParser(description="本机 / 服务器一键评测（开发集 / 测试集）")
    ap.add_argument("--set", dest="set_kind", choices=["dev", "test"], required=True, help="dev：镜像内的正式开发集；test：--file 指定的测试集")
    ap.add_argument("--file", help="测试集文件（--set test 时必填），如 /data/eval_input/testset_v1.0.json")
    ap.add_argument("--runs", type=int, default=2, help="Agent 全量运行次数（默认 2）")
    ap.add_argument("--only", choices=["qa", "agent"], help="只跑 regulation_qa 直接调用（qa）或只跑 Agent（agent）")
    ap.add_argument("--concurrency", type=int, default=1, help="并发（默认 1，最大 3）")
    ap.add_argument("--yes", action="store_true", help="跳过开始前的确认")
    ap.add_argument("--force", action="store_true", help="有用户正在使用时也直接运行")
    ap.add_argument("--resume", nargs="?", const="latest", help="从断点续跑：不写目录时取最近一次没跑完的结果目录")
    ap.add_argument("--results-dir", default=str(results), help="结果根目录；优先于 EVAL_RESULTS_DIR；本机默认仓库上一级的建筑Agent-评测结果，Docker 默认 /data/eval_results")
    ap.add_argument("--db", default=str(db), help="独立评测库；优先于 EVAL_DB；本机默认上述本机目录下 eval.db，Docker 默认 /data/eval/eval.db")
    a = ap.parse_args(argv)
    if a.set_kind == "test" and not a.file and not a.resume:
        ap.error("--set test 需要用 --file 指定测试集文件")
    if a.set_kind == "dev" and a.file:
        ap.error("--set dev 使用镜像内的正式开发集，不需要 --file")
    if not 1 <= a.concurrency <= MAX_CONCURRENCY:
        ap.error(f"--concurrency 只能是 1–{MAX_CONCURRENCY}")
    if a.runs < 1:
        ap.error("--runs 至少为 1")
    if a.set_kind == "test":
        try:
            protect_test_paths(a.results_dir, a.db, a.file, a.resume if a.resume != "latest" else None)
        except ValueError as e:
            ap.error(str(e))
    return a


def say(text=""):
    print(text, flush=True)


def ask(prompt, input_fn):
    try:
        return input_fn(prompt).strip().lower() in ("y", "yes", "是")
    except EOFError:
        return False


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def online_recent_turns(db_path, window_s=ONLINE_WINDOW_S):
    """线上库最近 window_s 秒的提问轮数（只读打开；库不存在时返回 0）。"""
    p = Path(db_path)
    if not p.exists():
        return 0
    try:
        with closing(sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as c:
            return c.execute("SELECT COUNT(*) FROM turns WHERE created_at > ?", (time.time() - window_s,)).fetchone()[0]
    except sqlite3.Error:
        return 0


_ONLINE_DB = {}


def isolate(eval_db):
    """评测用独立数据库：设置 AGENT_DB，并把已导入的 store 指向它（保证不写线上库）。返回线上库路径。
    线上库路径取第一次调用时的 AGENT_DB（同一进程多次调用时环境变量已被改成评测库，不能再用它判断线上是否有人使用）。"""
    env = os.environ.get("AGENT_DB") or str(ROOT / "agent_data" / "agent.db")
    if Path(env).resolve() != Path(eval_db).resolve():
        _ONLINE_DB["path"] = env
    online = _ONLINE_DB.get("path", env)
    Path(eval_db).parent.mkdir(parents=True, exist_ok=True)
    os.environ["AGENT_DB"] = str(eval_db)
    from agent import store
    store.DB_PATH = Path(eval_db)
    store.init()
    return online


def set_log_dir(path):
    """regulation_qa 的调用日志写到本次结果目录（不混入线上日志；统计千问侧重试 / 出错 / 429 用）。"""
    from retrieval.qa import pipeline
    Path(path).mkdir(parents=True, exist_ok=True)
    pipeline.LOG_DIR = Path(path)


def plan_runs(only, runs):
    out = [] if only == "agent" else ["qa"]
    if only != "qa":
        out += [f"agent{i}" for i in range(1, runs + 1)]
    return out


def eligible(run, qs):
    """regulation_qa 直接调用只跑单轮题（多轮题需要 Agent 的会话衔接）。"""
    return [q for q in qs if not q["dialog"]] if run == "qa" else list(qs)


def estimate(qs, runs, concurrency):
    single = sum(1 for q in qs if not q["dialog"])
    turns = sum(len(q["dialog"]) if q["dialog"] else 1 for q in qs)
    n_agent = sum(1 for r in runs if r != "qa")
    secs = (single * EST_QA_S * ("qa" in runs) + turns * EST_TURN_S * n_agent) / max(1, concurrency)
    qwen = single * 4 * ("qa" in runs) + turns * 4 * n_agent       # 每次问答约 2 次千问对话 + 1–2 次向量 / 重排
    glm = turns * 2 * n_agent                                       # 调度 + 项目信息提取
    return {"single": single, "turns": turns, "seconds": secs, "qwen": qwen, "glm": glm}


def find_resume_dir(results_root, set_kind):
    cands = []
    for d in Path(results_root).glob(f"*_{set_kind}"):
        st = d / "state.json"
        if st.exists():
            s = json.loads(st.read_text(encoding="utf-8"))
            if not s.get("finished"):
                cands.append((s.get("started", ""), d))
    return sorted(cands)[-1][1] if cands else None


def load_raw(out_dir):
    rows = []
    f = Path(out_dir) / "raw.jsonl"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass            # 中断时最后一行可能不完整：丢弃，续跑时重做
    return rows


def run_one(run, q):
    if run == "qa":
        from eval.devset_eval import run_one as qa_one
        return qa_one(q)
    from eval.agent_eval import run_one as agent_one
    return agent_one(q)


def execute_runs(out_dir, state, qs, concurrency, runner=run_one):
    """依次执行各运行；每完成一题追加一行 raw.jsonl（中断后可续跑）。返回 False 表示被中断。"""
    from agent import glm
    done = {(r["run"], r["id"]) for r in load_raw(out_dir)}
    lock = threading.Lock()
    # 中断后置位：还没开始的题跳过；已在跑的题跑完也不写 raw.jsonl（续跑时重做），
    # 否则中断返回后它才写入，可能与续跑重复（每题每次只记一遍）
    stopped = threading.Event()
    raw = Path(out_dir) / "raw.jsonl"
    gstats_path = Path(out_dir) / "glm_stats.json"
    for run in state["plan"]:
        todo = [q for q in eligible(run, qs) if (run, q["id"]) not in done]
        total = len(eligible(run, qs))
        if not todo:
            continue
        say(f"\n—— {evalkit.run_label(run)}：{total} 题，已完成 {total - len(todo)} 题 ——")
        set_log_dir(Path(out_dir) / "logs" / run)
        g0 = glm.stats()
        counter = {"n": total - len(todo)}

        def work(q, run=run):
            if stopped.is_set():
                return
            t = time.time()
            try:
                rec = runner(run, q)
            except Exception as e:      # 单题出错不影响整批：记为出错，计入有效性统计
                rec = {"id": q["id"], "tool": "regulation_qa", "ok": False, "mode": "ERROR", "route": "", "hits": [], "cited": [],
                       "error": f"{type(e).__name__}: {e}"[:300], "result": {}, "turns": [], "timings": []}
            line = {"run": run, "id": q["id"], "time": datetime.now().isoformat(timespec="seconds"), "rec": rec}
            with lock:
                if stopped.is_set():
                    return
                with open(raw, "a", encoding="utf-8") as f:
                    f.write(json.dumps(line, ensure_ascii=False, default=list) + "\n")
                counter["n"] += 1
                say(f"[{evalkit.run_label(run)}] {counter['n']}/{total} {q['id']} {rec.get('mode', '')} {time.time() - t:.1f} 秒")
        ex = ThreadPoolExecutor(concurrency)
        futs = [ex.submit(work, q) for q in todo]
        try:
            for f in futs:
                f.result()
        except KeyboardInterrupt:
            with lock:
                stopped.set()
            ex.shutdown(wait=False, cancel_futures=True)
            _save_glm_delta(gstats_path, run, g0, glm.stats())
            return False
        ex.shutdown(wait=True)
        _save_glm_delta(gstats_path, run, g0, glm.stats())
    return True


def _save_glm_delta(path, run, before, after):
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cur = data.get(run, {})
    for k, v in after.items():
        d = v - before.get(k, 0)
        if d:
            cur[k] = cur.get(k, 0) + d
    data[run] = cur
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def latest_dev_summary(results_root, exclude=None):
    """同一台服务器上最近一次已完成的开发集结果（测试集报告对比用）。"""
    cands = []
    for d in Path(results_root).glob("*_dev"):
        s = d / "summary.json"
        if s.exists() and d != exclude:
            cands.append((d.name, s))
    if not cands:
        return None, None
    name, path = sorted(cands)[-1]
    return name, json.loads(path.read_text(encoding="utf-8"))


def build_report(out_dir, state, meta, qs, warns, results_root):
    from retrieval import config
    from retrieval.library import get_library
    regulations = {k: get_library().regulations[k] for k in ("source", "books_total", "books_ready")}
    by_q = {q["id"]: q for q in qs}
    raw = load_raw(out_dir)
    gstats = json.loads((Path(out_dir) / "glm_stats.json").read_text(encoding="utf-8")) if (Path(out_dir) / "glm_stats.json").exists() else {}
    runs, records = {}, []
    for line in raw:
        q = by_q.get(line["id"])
        if q is None or line["run"] not in state["plan"]:
            continue
        agent = line["run"] != "qa"
        s = evalkit.score_record(q, line["rec"], agent)
        runs.setdefault(line["run"], []).append({"id": q["id"], "score": s, "rec": line["rec"]})
        records.append((line["run"], q, line["rec"], s))
    order = {r: i for i, r in enumerate(state["plan"])}
    records.sort(key=lambda x: (order[x[0]], list(by_q).index(x[1]["id"])))
    low = {q["id"] for q in qs if not evalkit.is_high_overlap(q)}
    agent_runs, validity_rows, timing_rows, metric_cols = [], [], [], []
    qa_run = None
    for run in state["plan"]:
        rows = runs.get(run, [])
        kind = "qa" if run == "qa" else "agent"
        v = evalkit.validity([r["rec"] for r in rows], kind, evalkit.qa_log_stats(Path(out_dir) / "logs" / run), gstats.get(run, {}))
        m = evalkit.metrics(rows)
        info = {"run": run, "metrics": m, "metrics_low": evalkit.metrics(rows, low), "validity": v}
        if state["set_kind"] == "dev" and BASELINE_SET.exists():
            base_ids = {q["id"] for q in json.loads(BASELINE_SET.read_text(encoding="utf-8"))["questions"]}
            info["metrics_base"] = evalkit.metrics(rows, base_ids)
        validity_rows.append((evalkit.run_label(run), v))
        secs = [x for r in rows for _, x in evalkit.record_turns(r["rec"], kind)]
        timing_rows.append((evalkit.run_label(run), evalkit.quantiles(secs)))
        metric_cols.append((run, m))
        if kind == "qa":
            qa_run = info
        else:
            agent_runs.append(info)
    baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if state["set_kind"] == "dev" and BASELINE.exists() and BASELINE_SET.exists() else None
    judgement = evalkit.judge(state["set_kind"], agent_runs, baseline)
    valid_agent = [r for r in agent_runs if r["validity"]["valid"]] or agent_runs
    avg_all = evalkit.average([r["metrics"] for r in valid_agent]) if agent_runs else {}
    avg_low = evalkit.average([r["metrics_low"] for r in valid_agent]) if agent_runs else {}
    gap_list, dev_ref, gap_alert = [], "", ""
    if state["set_kind"] == "test" and agent_runs:
        dev_ref, dev_sum = latest_dev_summary(results_root)
        if dev_sum and dev_sum.get("agent_average"):
            gap_list = evalkit.gaps(avg_all, dev_sum["agent_average"])
            gap_alert = "、".join(f"{g['label']}（{g['diff']:+.1f}）" for g in gap_list if g["alert"])
    misses = {}
    for run, q, rec, s in records:
        ok, why = evalkit.met_expectation(s)
        if not ok:
            misses.setdefault(q["id"], [q, []])[1].append((evalkit.run_label(run), "；".join(why)))
    one_run = len(state["plan"]) == 1
    miss_rows = [(qid, evalkit.question_text(v[0]), "、".join(r for r, _ in v[1]),
                  " | ".join(w if one_run else f"{r}：{w}" for r, w in v[1])) for qid, v in misses.items()]
    n_multi = sum(1 for q in qs if q["dialog"])
    ctx = {"set_kind": state["set_kind"], "started": state["started"], "host_note": f"主机 {socket.gethostname()}",
           "judgement": judgement, "set_file_name": Path(state["set_file"]).name, "set_version": meta.get("version", ""),
           "n_questions": len(qs), "n_single": len(qs) - n_multi, "n_multi": n_multi,
           "n_high": sum(1 for q in qs if evalkit.is_high_overlap(q)),
           "runs_desc": "、".join(evalkit.run_label(r) for r in state["plan"]), "concurrency": state["concurrency"],
           "version": f"数据 {config.DATA_VERSION}，提示词 {config.PROMPT_VERSIONS}", "warnings": warns,
           "agent_runs": agent_runs, "qa_run": qa_run, "baseline": baseline, "validity_rows": validity_rows,
           "timing_rows": timing_rows, "avg_all": avg_all, "avg_low": avg_low, "gaps": gap_list, "dev_ref": dev_ref,
           "gap_alert": gap_alert, "misses": miss_rows, "metric_cols": metric_cols}
    evalkit.write_conclusion(Path(out_dir) / "结论.md", ctx)
    with (Path(out_dir) / "结论.md").open("a", encoding="utf-8") as stream:
        stream.write(f"\n规范库：来源 {regulations['source']}；已就绪 {regulations['books_ready']}/{regulations['books_total']} 本（与 /api/health regulations 同口径）。\n")
    evalkit.write_detail_xlsx(Path(out_dir) / "明细.xlsx", ctx, records)
    summary = {"set_kind": state["set_kind"], "set_file": Path(state["set_file"]).name, "set_sha": state["set_sha"],
               "started": state["started"], "finished": evalkit.now_str(), "verdict": judgement["verdict"], "regulations": regulations,
               "headline": judgement["headline"], "agent_average": avg_all, "agent_average_low_overlap": avg_low,
               "runs": {r["run"]: {"metrics": r["metrics"], "validity": r["validity"]} for r in agent_runs + ([qa_run] if qa_run else [])}}
    (Path(out_dir) / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return judgement


def make_zip(out_dir):
    out_dir = Path(out_dir)
    zpath = out_dir.parent / f"{out_dir.name}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out_dir.rglob("*")):
            if p.is_file():
                z.write(p, f"{out_dir.name}/{p.relative_to(out_dir).as_posix()}")
    return zpath


def main(argv=None, input_fn=input, runner=None):
    a = parse_args(argv if argv is not None else sys.argv[1:])
    results_root = Path(a.results_dir)
    global evalkit
    from eval import evalkit as _ek
    evalkit = _ek

    # 续跑：沿用原结果目录与原参数
    if a.resume:
        out_dir = Path(a.resume) if a.resume != "latest" else find_resume_dir(results_root, a.set_kind)
        if not out_dir or not (Path(out_dir) / "state.json").exists():
            say("没有找到可以续跑的结果目录。")
            return 2
        state = json.loads((Path(out_dir) / "state.json").read_text(encoding="utf-8"))
        set_file = state["set_file"]
        if state["set_kind"] != a.set_kind:
            say("续跑目录的题集类型与 --set 不一致。")
            return 2
        if a.set_kind == "test":
            try:
                protect_test_paths(out_dir, set_file)
            except ValueError as e:
                say(str(e))
                return 2
        if not Path(set_file).exists():
            say(f"找不到原来的题库文件：{set_file}。请把它放回原位置后再续跑。")
            return 2
        if sha256(set_file) != state["set_sha"]:
            say("题库文件与上次运行时不同，不能续跑；请重新开始一次评测。")
            return 2
        say(f"从断点续跑：{out_dir}")
    else:
        set_file = str(DEV_SET if a.set_kind == "dev" else Path(a.file))
        if not Path(set_file).exists():
            say(f"找不到题库文件：{set_file}")
            return 2
        state = None
    online_db = isolate(a.db)
    meta, qs, warns = evalkit.load_set(set_file)
    if not qs:
        say("题库里没有可运行的题目。")
        return 2
    plan = state["plan"] if state else plan_runs(a.only, a.runs)
    conc = state["concurrency"] if state else a.concurrency
    est = estimate(qs, plan, conc)
    say(f"题库：{set_file}（{meta.get('version', '')}），{len(qs)} 题（单轮 {est['single']}，对话轮次共 {est['turns']}）")
    for w in warns:
        say(f"  注意：{w}")
    say(f"运行：{'、'.join(evalkit.run_label(r) for r in plan)}；并发 {conc}")
    say(f"预计耗时约 {est['seconds'] / 60:.0f} 分钟；模型调用约 {est['qwen']} 次千问、{est['glm']} 次 GLM（粗略估计）")
    say(f"评测数据库：{a.db}（独立，不写线上库、不占用户额度、不进管理后台统计）")
    if not a.yes and not ask("确认开始？输入 y 回车开始，其他键取消：", input_fn):
        say("已取消。")
        return 1
    recent = online_recent_turns(online_db)
    if recent and not a.force:
        say(f"当前有用户在使用（最近 10 分钟有 {recent} 次提问），建议在无人使用时运行（评测与线上共用模型 Key）。")
        if not ask("仍要现在运行？输入 y 回车继续，其他键取消：", input_fn):
            say("已取消。建议在夜间或邀请用户之前运行。")
            return 1

    if not state:
        started = datetime.now()
        out_dir = results_root / f"{started:%Y%m%d_%H%M}_{a.set_kind}"
        i = 1
        while out_dir.exists():
            i += 1
            out_dir = results_root / f"{started:%Y%m%d_%H%M}_{a.set_kind}_{i}"
        out_dir.mkdir(parents=True)
        state = {"set_kind": a.set_kind, "set_file": set_file, "set_sha": sha256(set_file), "plan": plan, "concurrency": conc,
                 "started": started.strftime("%Y-%m-%d %H:%M"), "finished": False}
        (out_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    say(f"结果目录：{out_dir}")
    ok = execute_runs(out_dir, state, qs, conc, runner or run_one)
    if not ok:
        say("\n已中断。已完成的题目都已保存，稍后用下面的命令从断点续跑：")
        say(f"  python scripts/run_eval.py --set {state['set_kind']} --resume {out_dir}")
        return 130
    judgement = build_report(out_dir, state, meta, qs, warns, results_root)
    state["finished"] = True
    (Path(out_dir) / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    zpath = make_zip(out_dir)
    say("\n" + judgement["headline"])
    say(f"结论：{Path(out_dir) / '结论.md'}")
    say(f"结果已打包：{zpath}")
    say("测试集 raw、明细与 zip 留在本机仓库外，只向独立评分会话提供路径；开发侧只接收汇总。" if a.set_kind == "test" else
        "请把这个文件发给开发侧（取回本机的方法见部署说明“自行评测”一节）。")
    return 0


evalkit = None

if __name__ == "__main__":
    sys.exit(main())
