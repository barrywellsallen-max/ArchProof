# -*- coding: utf-8 -*-
"""阶段 5 任务 ④单元测试：窗口列表的上传人（uploader）、结果里的口径给出人（given_by）、导出文件里的"你"按下载的人改写。
每一项都测"只有项目有其他成员时才出现 / 才改写"与"单成员项目逐字节不变"两面。全部使用临时库与替身，不调用任何真实模型。"""
import hashlib
import html
import io
import json
import time
import zipfile
from unittest import mock

import tests.unit  # noqa: F401
from agent import drawing_api, store
from drawing.revise import export as X
from tests.unit.test_stage4_check_rules import _analysis_multi, _analysis_other_drawing
from tests.unit.test_stage5_collab import CollabBase, _all_text


def _windows(detail_or_sidebar_windows):
    return {w["id"]: w for w in detail_or_sidebar_windows}


# ======================================================================
# 第一步：窗口列表的上传人
# ======================================================================
class TestUploader(CollabBase):
    def test_shared_project_drawing_windows_carry_uploader_qa_windows_do_not(self):
        tB, sidB = self.upload(self.b, lambda _: _analysis_other_drawing(), b"b1", self.pid)
        qaA = self.qa_window("a", self.pid)
        for cl in (self.a, self.b):
            det = cl.get(f"/api/projects/{self.pid}").json()
            ws = _windows(det["windows"])
            self.assertEqual(ws[self.sidA]["uploader"], {"uid": self.uid["a"], "username": self.name["a"]})
            self.assertEqual(ws[sidB]["uploader"], {"uid": self.uid["b"], "username": self.name["b"]})
            self.assertNotIn("uploader", ws[qaA] if qaA in ws else {})           # 规范检索窗口（本人的）不加
            sb = next(p for p in cl.get("/api/sidebar").json()["projects"] if p["id"] == self.pid)
            sw = _windows(sb["windows"])
            self.assertEqual(sw[self.sidA]["uploader"]["username"], self.name["a"])
            self.assertEqual(sw[sidB]["uploader"]["username"], self.name["b"])
            self.assertTrue(all("uploader" not in w for w in sb["windows"] if w["kind"] != "drawing"))
        # 查不到用户名时 username 为空串
        with store._lock, store._conn() as c:
            c.execute("UPDATE drawing_tasks SET code='U999' WHERE task_id=?", (tB,))
        ws = _windows(self.a.get(f"/api/projects/{self.pid}").json()["windows"])
        self.assertEqual(ws[sidB]["uploader"], {"uid": "U999", "username": ""})

    def test_single_member_project_and_out_of_project_windows_unchanged(self):
        pid2 = self.a.post("/api/projects", json={"name": "单人"}).json()["id"]
        t2, sid2 = self.upload(self.a, lambda _: _analysis_multi(), b"s1", pid2)
        qa_out = self.qa_window("a", None)                                           # 不在项目里的窗口
        det = self.a.get(f"/api/projects/{pid2}").json()
        self.assertTrue(det["windows"])
        self.assertTrue(all("uploader" not in w for w in det["windows"]))
        sb = self.a.get("/api/sidebar").json()
        self.assertTrue(all("uploader" not in w for p in sb["projects"] if p["id"] == pid2 for w in p["windows"]))
        self.assertTrue(sb["windows"] and all("uploader" not in w for w in sb["windows"]))
        # 成员加入后出现、移除后（回到单成员）消失
        self.a.post(f"/api/projects/{pid2}/members", json={"username": self.name["c"]})
        self.assertIn("uploader", next(w for w in self.a.get(f"/api/projects/{pid2}").json()["windows"] if w["id"] == sid2))
        self.assertEqual(self.a.delete(f"/api/projects/{pid2}/members/{self.uid['c']}").status_code, 200)
        self.assertEqual(self.a.get(f"/api/projects/{pid2}").json(), det | {"updated_at": self.a.get(f"/api/projects/{pid2}").json()["updated_at"]})


# ======================================================================
# 第二步：结果里的口径给出人
# ======================================================================
class TestResultGivenBy(CollabBase):
    def _rule(self, cl, tid, **kw):
        r = cl.post(f"/api/drawing/check/{tid}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "project", **kw})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["rule"]["rule_id"]

    def test_shared_project_result_check_rules_carry_structured_given_by(self):
        rid = self._rule(self.a, self.tA)
        tB, _ = self.upload(self.b, lambda _: _analysis_other_drawing(), b"b1", self.pid)           # B 的图纸按 A 的口径套用
        want = {"uid": self.uid["a"], "username": self.name["a"]}
        for cl, tid in ((self.b, tB), (self.a, tB), (self.a, self.tA), (self.e, self.tA)):
            cr = cl.get(f"/api/drawing/check/{tid}").json()["result"]["check_rules"]
            self.assertTrue(cr["rules"] and cr["applied_items"])
            self.assertTrue(all(r["given_by"] == want for r in cr["rules"] if r["rule_id"] == rid))
            self.assertTrue(all(it["given_by"] == want for it in cr["applied_items"] if it["rule_id"] == rid))
        # 与 GET …/check-rules 的 given_by 同形状
        listed = self.b.get(f"/api/projects/{self.pid}/check-rules").json()["rules"]
        self.assertEqual(next(r for r in listed if r["rule_id"] == rid)["given_by"], want)
        # 存库内容不含 given_by（只在接口返回层加）
        with store._lock, store._conn() as c:
            stored = [r["result_json"] for r in c.execute("SELECT result_json FROM drawing_versions WHERE task_id IN (?,?)", (tB, self.tA))]
        self.assertTrue(stored and all("given_by" not in s for s in stored))

    def test_single_member_project_has_no_given_by(self):
        pid2 = self.a.post("/api/projects", json={"name": "单人口径"}).json()["id"]
        t2, _ = self.upload(self.a, lambda _: _analysis_multi(), b"s1", pid2)
        self._rule(self.a, t2)
        cr = self.a.get(f"/api/drawing/check/{t2}").json()["result"]["check_rules"]
        self.assertTrue(cr["rules"] and cr["applied_items"])
        self.assertNotIn("given_by", json.dumps(cr, ensure_ascii=False))
        # 不在项目里的图纸同样没有
        t3, _ = self.upload(self.a, lambda _: _analysis_multi(), b"s2")
        r = self.a.post(f"/api/drawing/check/{t3}/check-rules", json={"object_id": "room-0-src", "category": "设备/管井", "scope": "series"})
        self.assertEqual(r.status_code, 200, r.text)
        cr = self.a.get(f"/api/drawing/check/{t3}").json()["result"]["check_rules"]
        self.assertNotIn("given_by", json.dumps(cr, ensure_ascii=False))


# ======================================================================
# 第三步：导出文件里的"你"
# ======================================================================
def _line2_append(task_id, version, suffix):
    """把存库结果里每个检查项批注第二行末尾补上一句带"你"的话，模拟"结论与说明文字里有 依据你确认的…"（现有开发集的批注文字里没有这类句子）。"""
    with store._lock, store._conn() as c:
        row = c.execute("SELECT result_json FROM drawing_versions WHERE task_id=? AND version=?", (task_id, version)).fetchone()
        res = json.loads(row["result_json"])
        n = 0
        for blk in res.get("rules", []):
            for it in blk.get("items", []):
                if it.get("anno"):
                    it["anno"]["line2"] += suffix
                    n += 1
        c.execute("UPDATE drawing_versions SET result_json=? WHERE task_id=? AND version=?", (json.dumps(res, ensure_ascii=False), task_id, version))
    return n


def _xlsx_text(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    return html.unescape("".join(z.read(x).decode("utf-8") for x in z.namelist() if x.endswith(".xml")))          # openpyxl 把非 ASCII 字符写成数字字符引用


def _dxf_stable(data):
    """DXF 里每次生成都不同的行（文件 GUID、库版本与生成时间）去掉后再比较。"""
    lines = data.decode("utf-8").splitlines()
    # ezdxf 还把生成时间写入 HEADER 数值；两次导出跨秒时不能拿它比较业务内容。
    for i, line in enumerate(lines):
        if line.strip() in {"$TDCREATE", "$TDUPDATE", "$TDUCREATE", "$TDUUPDATE"} and i + 2 < len(lines):
            lines[i + 2] = "<生成时间>"
    keep = [ln for ln in lines if not (ln.startswith("{") and ln.endswith("}")) and " @ 20" not in ln]
    return "\n".join(keep).encode("utf-8")


class _Capture:
    """记下导出函数收到的页面模型 / 清单行（比较"改写前后传给 drawing/ 的内容是否相同"，pdf 里有创建时间戳，不能逐字节比文件）。"""

    def __init__(self):
        self.calls = {}

    def wrap(self, name):
        real = getattr(X, name)

        def fn(*a, **kw):
            self.calls[name] = json.dumps(a[0], ensure_ascii=False, sort_keys=True, default=str)
            return real(*a, **kw)
        return mock.patch.object(X, name, side_effect=fn)


NAMES = ("annotations.dxf", "annotations.pdf", "checklist.xlsx", "checklist.pdf")
SUFFIX = "（依据你确认的功能分区）"


class TestExportRewrite(CollabBase):
    def setUp(self):
        super().setUp()
        self.confirm(self.a, self.tA, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")])        # 第 1 版，A 确认
        self.assertGreater(_line2_append(self.tA, 1, SUFFIX), 0)

    def download(self, cl, tid, name, expect=200):
        r = cl.get(f"/api/drawing/check/{tid}/export/{name}")
        self.assertEqual(r.status_code, expect, r.text[:200])
        return r.content

    def captured(self, cl, tid):
        cap, out = _Capture(), {}
        with cap.wrap("to_dxf"), cap.wrap("to_pdf"), cap.wrap("to_xlsx"), cap.wrap("list_pdf"):
            for n in NAMES:
                out[n] = self.download(cl, tid, n)
        return out, cap.calls

    def test_shared_project_other_viewer_gets_named_confirmer_and_store_unchanged(self):
        na = self.name["a"]
        files_b, calls_b = self.captured(self.b, self.tA)
        # 四种格式写进文件的文字都改写了：传给 drawing/ 导出函数的批注页 / 清单行里是"依据 A 确认的…"，没有"依据你"
        for fn, payload in calls_b.items():
            self.assertIn(f"依据 {na} 确认的功能分区", payload, fn)
            self.assertNotIn("依据你", payload, fn)
        self.assertEqual(set(calls_b), {"to_dxf", "to_pdf", "to_xlsx", "list_pdf"})
        # xlsx 是真实文件：解开后能看到
        xt = _xlsx_text(files_b["checklist.xlsx"])
        self.assertIn(f"依据 {na} 确认的功能分区", xt)
        self.assertNotIn("依据你", xt)
        # 存库内容不变，A 自己下载仍是"依据你…"
        with store._lock, store._conn() as c:
            self.assertIn(SUFFIX, c.execute("SELECT result_json FROM drawing_versions WHERE task_id=? AND version=1", (self.tA,)).fetchone()[0])
        files_a, calls_a = self.captured(self.a, self.tA)
        for fn, payload in calls_a.items():
            self.assertIn("依据你确认的功能分区", payload, fn)
            self.assertNotIn(f"依据 {na}", payload, fn)
        self.assertIn("依据你确认的功能分区", _xlsx_text(files_a["checklist.xlsx"]))
        self.assertNotEqual(files_a["checklist.xlsx"], files_b["checklist.xlsx"])
        # B 看到的任务详情也一致（同一套改写）
        self.assertIn(f"依据 {na} 确认", _all_text(self.b.get(f"/api/drawing/check/{self.tA}/annotations").json()["rows"]))

    def test_rewritten_files_do_not_poison_or_use_the_export_cache(self):
        # B 先下载（改写过，不写缓存），A 再下载：A 拿到的是"依据你…"，不是 B 的版本；A 的下载写缓存，B 再下载仍是改写版
        na = self.name["a"]
        self.download(self.b, self.tA, "annotations.dxf")
        cache = drawing_api._task_dir(self.tA) / "exports" / "v1_annotations.dxf"
        self.assertFalse(cache.exists())
        cap_a = _Capture()
        with cap_a.wrap("to_dxf"):
            self.download(self.a, self.tA, "annotations.dxf")
        self.assertIn("依据你确认", cap_a.calls["to_dxf"])
        self.assertTrue(cache.exists())
        cap_b = _Capture()
        with cap_b.wrap("to_dxf"):
            self.download(self.b, self.tA, "annotations.dxf")
        self.assertIn(f"依据 {na} 确认", cap_b.calls["to_dxf"])            # 没有直接读缓存，重新生成

    def _baseline(self, tid, name):
        """改动之前的导出做法：不改写、直接按存库结果生成（用来证明单成员项目的文件不变）。"""
        t, ver, res, model = drawing_api._export_ctx(tid, self.uid["a"])
        meta = {"file_name": t["file_name"], "checked_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(t["finished_at"] or time.time())), "partial": False}
        if name.startswith("checklist"):
            fb = drawing_api.feedback_map(tid)
            return X.to_xlsx(model["rows"], meta, fb) if name.endswith("xlsx") else X.list_pdf(model["rows"], meta, fb)
        return X.to_dxf(model, partial=False).encode("utf-8") if name.endswith("dxf") else X.to_pdf(model, drawing_api._geometry(tid), meta)

    def test_single_member_project_files_byte_identical_to_before(self):
        pid2 = self.a.post("/api/projects", json={"name": "单人导出"}).json()["id"]
        t2, _ = self.upload(self.a, lambda _: _analysis_multi(), b"s1", pid2)
        self.confirm(self.a, t2, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")])
        _line2_append(t2, 1, SUFFIX)
        tasks = [t2]
        # 不在项目里的图纸：没有窗口也能导出（上传人自己的图纸）
        t3, _ = self.upload(self.a, lambda _: _analysis_multi(), b"s2")
        self.confirm(self.a, t3, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")])
        _line2_append(t3, 1, SUFFIX)
        tasks.append(t3)
        fns = {"annotations.dxf": "to_dxf", "annotations.pdf": "to_pdf", "checklist.xlsx": "to_xlsx", "checklist.pdf": "list_pdf"}
        for tid in tasks:
            for n in NAMES:
                cap_new, cap_old = _Capture(), _Capture()
                with cap_new.wrap(fns[n]):
                    got = self.download(self.a, tid, n)
                with cap_old.wrap(fns[n]):
                    base = self._baseline(tid, n)
                # 传给 drawing/ 导出函数的页面模型 / 清单行改动前后完全相同（含"依据你…"原样），文字没有被改写
                self.assertEqual(cap_new.calls[fns[n]], cap_old.calls[fns[n]], (tid, n))
                self.assertIn("依据你确认的功能分区", cap_new.calls[fns[n]], (tid, n))
                self.assertNotIn("依据 " + self.name["a"], cap_new.calls[fns[n]], (tid, n))
                if n == "annotations.dxf":            # dxf 是纯文本：去掉每次生成都不同的 GUID 与时间戳行后，文件逐字节相同
                    self.assertEqual(hashlib.sha256(_dxf_stable(got)).hexdigest(), hashlib.sha256(_dxf_stable(base)).hexdigest(), (tid, n))
                if n == "checklist.xlsx":
                    self.assertIn("依据你确认的功能分区", _xlsx_text(got))

    def test_member_leaves_single_again_files_back_to_original(self):
        pid2 = self.a.post("/api/projects", json={"name": "加了又退"}).json()["id"]
        t2, _ = self.upload(self.a, lambda _: _analysis_multi(), b"s1", pid2)
        self.confirm(self.a, t2, [("room-0-src", "设备/管井"), ("room-0-gbed", "卧室")])
        _line2_append(t2, 1, SUFFIX)
        self.a.post(f"/api/projects/{pid2}/members", json={"username": self.name["c"]})
        self.assertIn(f"依据 {self.name['a']} 确认的功能分区", _xlsx_text(self.download(self.c, t2, "checklist.xlsx")))
        self.assertEqual(self.a.delete(f"/api/projects/{pid2}/members/{self.uid['c']}").status_code, 200)
        self.assertIn("依据你确认的功能分区", _xlsx_text(self.download(self.a, t2, "checklist.xlsx")))
        self.download(self.c, t2, "checklist.xlsx", expect=404)             # 被移除后访问不到

    def test_unknown_confirmer_writes_project_member(self):
        with store._lock, store._conn() as c:
            row = c.execute("SELECT corrections_json FROM drawing_versions WHERE task_id=? AND version=1", (self.tA,)).fetchone()
            corr = json.loads(row["corrections_json"])
            corr.pop("confirm_by", None)
            c.execute("UPDATE drawing_versions SET corrections_json=?, actor=NULL WHERE task_id=? AND version=1", (json.dumps(corr, ensure_ascii=False), self.tA))
        xt = _xlsx_text(self.download(self.b, self.tA, "checklist.xlsx"))
        self.assertIn("依据项目成员确认的功能分区", xt)
        self.assertNotIn("依据你", xt)
