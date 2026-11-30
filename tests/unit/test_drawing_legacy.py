# -*- coding: utf-8 -*-
"""档位改名（V0.2，10/29）：新名称常量、旧名称映射、评测标注与数据库中旧结果的兼容。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from drawing.rules import common, legacy


class TestNames(unittest.TestCase):
    def test_constants_and_order(self):
        self.assertEqual((common.FAIL, common.UNKNOWN, common.SUGGEST, common.PASS), ("问题", "需核对", "建议", "未发现问题"))
        order = sorted(common.SEVERITY, key=lambda s: -common.SEVERITY[s])
        self.assertEqual(order, ["问题", "需核对", "建议", "未发现问题"])         # 严重程度顺序不变

    def test_status_map(self):
        self.assertEqual([legacy.status(s) for s in ("不通过", "建议改进", "无法判断", "通过", "未纳入检查", "问题")],
                         ["问题", "建议", "需核对", "未发现问题", "未纳入检查", "问题"])

    def test_label_with_note(self):
        self.assertEqual(legacy.label("无法判断（缺层高）"), "需核对（缺层高）")
        self.assertEqual(legacy.label("不通过"), "问题")
        self.assertEqual(legacy.label("通过"), "未发现问题")
        self.assertEqual(legacy.label("建议改进"), "建议")
        self.assertEqual(legacy.label("待核对"), "待核对")
        self.assertEqual(legacy.label("错误通过"), "错误通过")             # 评测指标名不动

    def test_text_keeps_metric_and_other_words(self):
        self.assertEqual(legacy.text('整图判"无法判断"；卧室门 → 通过；不通过 2 项'), '整图判"需核对"；卧室门 → 未发现问题；问题 2 项')
        self.assertEqual(legacy.text("逐项错误通过 0；校对通过率 90%"), "逐项错误通过 0；校对通过率 90%")

    def test_upgrade_result(self):
        old = {"overall": "不通过", "summary": {"不通过": 1, "无法判断": 2, "建议改进": 0, "通过": 4},
               "rules": [{"id": "R4", "status": "无法判断", "counts": {"通过": 3},
                          "items": [{"status": "通过", "finding": "门的类别不确定，可能为：卧室门 → 通过；厨房门 → 不通过"}]}]}
        new = legacy.upgrade(old)
        self.assertEqual(new["overall"], "问题")
        self.assertEqual(new["summary"], {"问题": 1, "需核对": 2, "建议": 0, "未发现问题": 4})
        self.assertEqual(new["rules"][0]["status"], "需核对")
        self.assertEqual(new["rules"][0]["counts"], {"未发现问题": 3})
        self.assertEqual(new["rules"][0]["items"][0]["finding"], "门的类别不确定，可能为：卧室门 → 未发现问题；厨房门 → 问题")
        self.assertNotIn("通过", json.dumps(new, ensure_ascii=False))

    @unittest.skipUnless((Path(__file__).resolve().parents[2] / 'eval/drawing_eval.py').is_file(), '公开副本不含此评测脚本')
    def test_eval_norm_level(self):
        from eval.drawing_eval import norm_level
        self.assertEqual([norm_level(x) for x in ("不通过", "无法判断（读不到）", "建议改进", "通过", "需核对")],
                         ["问题", "需核对", "建议", "未发现问题", "需核对"])


class TestDbMigration(unittest.TestCase):
    def test_old_rows_upgraded(self):
        from agent import drawing_api, store
        p = mock.patch.object(store, "DB_PATH", Path(tempfile.mkdtemp()) / "t.db")
        p.start()
        self.addCleanup(p.stop)
        store.init()
        old = {"overall": "无法判断", "summary": {"不通过": 0, "无法判断": 1, "建议改进": 0, "通过": 2},
               "rules": [{"id": "R1", "status": "无法判断", "items": [{"status": "无法判断", "finding": "读不到层高"}]}]}
        with store._lock, store._conn() as c:
            drawing_api.ensure_schema(c)
            c.execute("INSERT INTO drawing_tasks(task_id, status, overall, summary_json, result_json, item_counts_json) VALUES (?,?,?,?,?,?)",
                      ("t1", "done", "通过", json.dumps(old["summary"], ensure_ascii=False), json.dumps(old, ensure_ascii=False),
                       json.dumps({"不通过": 0, "建议改进": 0, "无法判断": 1, "通过": 2}, ensure_ascii=False)))
            c.execute("INSERT INTO drawing_versions(task_id, version, overall, summary_json, result_json, changes_json) VALUES (?,?,?,?,?,?)",
                      ("t1", 1, "无法判断", "{}", json.dumps(old, ensure_ascii=False), json.dumps([{"old": "通过", "new": "不通过"}], ensure_ascii=False)))
            drawing_api.ensure_schema(c)
            drawing_api.ensure_schema(c)                       # 幂等
            t = c.execute("SELECT * FROM drawing_tasks WHERE task_id='t1'").fetchone()
            v = c.execute("SELECT * FROM drawing_versions WHERE task_id='t1'").fetchone()
        self.assertEqual(t["overall"], "未发现问题")
        self.assertEqual(json.loads(t["item_counts_json"]), {"问题": 0, "建议": 0, "需核对": 1, "未发现问题": 2})
        self.assertEqual(json.loads(t["result_json"])["rules"][0]["status"], "需核对")
        self.assertEqual(v["overall"], "需核对")
        self.assertEqual(json.loads(v["changes_json"]), [{"old": "未发现问题", "new": "问题"}])


if __name__ == "__main__":
    unittest.main()
