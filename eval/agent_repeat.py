# -*- coding: utf-8 -*-
"""退化题重跑：指定题目经 Agent 各跑 N 次（每次新会话），列出每次的工具、路由、档位、召回与传给工具的问题，判断是否为波动。

用法（项目根目录）：.venv\\Scripts\\python -m eval.agent_repeat --only Q017,Q069 [--n 3]
输出：评测结果目录下的报告与明细文件
不读取 tests/testset/。
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from eval.agent_eval import DEFAULT, OUT, agent_score, run_one


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(DEFAULT))
    ap.add_argument("--only", required=True)
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--concurrency", type=int, default=4)
    a = ap.parse_args()
    qs = {q["id"]: q for q in json.loads(Path(a.file).read_text(encoding="utf-8"))["questions"]}
    jobs = [(i, k) for i in a.only.split(",") for k in range(a.n)]
    with ThreadPoolExecutor(a.concurrency) as ex:
        rows = list(ex.map(lambda j: run_one(qs[j[0]]), jobs))
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    L = [f"# 退化题重跑（每题 {a.n} 次，{datetime.now():%Y-%m-%d %H:%M}）", "",
         "| 题号 | 第几次 | 工具 | 路由 | 档位 | 检索召回 | 引用召回 | 路由/档位符合预期 | 最后一轮传给工具的问题 |", "|---|---|---|---|---|---|---|---|---|"]
    pc = lambda v: "—" if v is None else f"{v:.0%}"
    with open(OUT / f"agent_repeat_{stamp}.jsonl", "w", encoding="utf-8") as f:
        for (qid, k), r in zip(jobs, rows):
            s = agent_score(qs[qid], r)
            r["score"] = s
            f.write(json.dumps(r, ensure_ascii=False, default=list) + "\n")
            L.append(f"| {qid} | {k + 1} | {r['agent_tool']} | {r['route'] or '—'} | {r['mode']} | {pc(s.get('recall'))} | "
                     f"{pc(s.get('cite_recall'))} | {s.get('route_ok')} / {s.get('mode_ok')} | {r['rewritten']} |")
    path = OUT / f"agent_repeat_{stamp}.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
