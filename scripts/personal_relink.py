# -*- coding: utf-8 -*-
"""一次性脚本（11/05，官方库新增 D13《建筑设计防火规范》GB 50016-2014（2018年版））：
按当前官方规范清单重新计算个人规范库每份文件的"与官方库关系"。

- 关系变为"同一规范同一年版"（duplicate）的文件：删除旧索引（旧索引作废，不再参与检索），状态改为"已收录于官方库"；
- 关系有其他变化（如变为"其他年版"）的文件：更新关系，并排队重建索引（记录中的"源文件状态"与引用标注随之更新），
  原状态在重建后恢复；排队的任务在服务启动时由 personal_api.resume() 提交；
- 关系没有变化的文件不动。处理中、排队中、失败、已删除的文件跳过（处理完成时会按当时的清单自行判断）。

默认只统计不修改；加 --apply 才写入。服务器上运行：
  docker compose exec app python scripts/personal_relink.py            （先看会处理哪些）
  docker compose exec app python scripts/personal_relink.py --apply    （写入后重启 app：docker compose restart app）
只输出文件 id、用户编号、编号与关系，不输出文件内容。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import personal_api as P  # noqa: E402
from agent import store  # noqa: E402
from retrieval.personal import index  # noqa: E402
from retrieval.personal import meta as M  # noqa: E402

STABLE = ("pending_confirm", "ready", "in_official")


def _key(rel):
    rel = rel or {}
    return (rel.get("kind"), (rel.get("official") or {}).get("code"), bool(rel.get("abolished")))


def main(apply=False):
    store.init()
    with store._lock, store._conn() as c:
        P.ensure_schema(c)  # 只建表；不调用 P.init()：它会把"处理中"的文件改回排队（服务运行时执行本脚本会重复处理）
        rows = c.execute("SELECT * FROM personal_docs WHERE deleted=0 ORDER BY created_at").fetchall()
    out = {"文件总数": len(rows), "跳过（处理中等）": 0, "关系不变": 0, "改为已收录于官方库": [], "其他变化（排队重建索引）": []}
    for row in rows:
        if row["status"] not in STABLE:
            out["跳过（处理中等）"] += 1
            continue
        info = P._j(row["meta_json"]) or {}
        old = P._j(row["relation_json"], {})
        new = M.relation(info.get("code", ""))
        if _key(old) == _key(new) or (new["kind"] == "duplicate" and row["status"] == "in_official"):
            out["关系不变"] += 1  # 已是"已收录于官方库"的文件：没有索引可作废，不动
            continue
        item = {"doc_id": row["doc_id"], "owner": row["owner"], "code": info.get("code", ""), "status": row["status"],
                "旧关系": old.get("kind"), "新关系": new["kind"]}
        rel_json = json.dumps(new, ensure_ascii=False)
        if new["kind"] == "duplicate":
            out["改为已收录于官方库"].append(item)
            if apply:
                index.drop(P.doc_dir(row["owner"], row["doc_id"]))
                P._update(row["doc_id"], status="in_official", relation_json=rel_json)
        else:
            out["其他变化（排队重建索引）"].append(item)
            if apply:
                P._update(row["doc_id"], status="queued", stage="排队中（重建索引）", job="reindex",
                          return_status=row["status"], attempts=0, relation_json=rel_json)
    out["已写入"] = apply
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(apply="--apply" in sys.argv)
