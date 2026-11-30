# -*- coding: utf-8 -*-
"""读图入口：两条读取路径 + 互相核对 + 文字合并。

路径 A：dwgread -O JSON（图元完整，作为几何与结构的来源）；
        R2007 及以后版本：原始 JSON 中文完整时（Linux 版 LibreDWG）文字与名称直接取原始 JSON；
        中文被丢弃或截断时（Windows 版）另做 dwgrewrite --as r2000 再读 JSON，作为文字与名称来源。
路径 B：dwg2dxf → 容错扫描（核对图元数量；文字逐行 UTF-8 / GBK 解码，作为文字补充来源）。
合并：图元以 JSON 为准（DXF 常整段丢失 ENTITIES）；文字先取原始 JSON（可信时）；不可信时取转存 JSON、DXF 中通过核对的最长值
（转存件会在 × ° ± 处截断）；其余读不出的文字取其中第一个可靠值。
两个平台统一按"原始 JSON 中文是否完整"判断，不按平台分支（10/24，见 docs/图纸自查模块设计.md 第 3 节）。
"""
import shutil
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from drawing import config, libredwg
from drawing.dwgjson import JsonDoc, UNICODE_VERSIONS, fix_str, load_json_text
from drawing.dxfscan import scan as dxf_scan
from drawing.model import Doc, TEXT_KINDS, dxf_text_index, json_unicode_intact

NON_GRAPHIC = {"BLOCK", "ENDBLK", "SEQEND"}
# DXF 的 ENTITIES 段把块参照的属性、多段线的顶点也列为图元；JSON 中它们归属于宿主（entmode=0），比较模型空间数量时排除
OWNED_KINDS = {"ATTRIB", "VERTEX"}
NAMED_KINDS = {"LAYER", "BLOCK_HEADER"}


@dataclass
class ReadResult:
    file_name: str
    version: str = ""
    doc: Doc | None = None
    runs: list = field(default_factory=list)           # ToolRun
    counts: dict = field(default_factory=dict)          # 各路图元数量
    text_stats: dict = field(default_factory=dict)
    ref_stats: dict = field(default_factory=dict)
    json_bad_numbers: int = 0
    handles_restored: bool = True
    path_used: str = ""
    issues: list = field(default_factory=list)          # 读取不全的原因（中文）
    notes: list = field(default_factory=list)           # 不影响判定的说明
    seconds: float = 0.0
    tch_unknown_log: dict = field(default_factory=dict)  # 日志中 Unknown Class TCH_* 计数
    hidden_stats: dict = field(default_factory=dict)     # CAD 中不显示、已过滤的图元：按原因、图层、块名、类型计数

    @property
    def incomplete(self):
        return bool(self.issues)


def _json_graphic_count(jd):
    c = Counter(jd.kind(o) for o in jd.objects if o.get("entity"))
    return sum(v for k, v in c.items() if k not in NON_GRAPHIC), sum(
        1 for o in jd.objects if o.get("entity") and o.get("entmode") == 2 and jd.kind(o) not in NON_GRAPHIC)


def read_dwg(path, work_dir=None, keep_work=False, filter_hidden=None):
    """filter_hidden：是否过滤 CAD 中不显示的图元（图元不可见、图层关闭 / 冻结）；None 按 config.FILTER_HIDDEN（默认过滤）。"""
    t0 = time.time()
    path = Path(path)
    res = ReadResult(file_name=path.name)
    tmp = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="dwg_"))
    try:
        src = libredwg.prepare(path, tmp)
        res.version = libredwg.dwg_version(src)
        run_json = libredwg.to_json(src, tmp)
        run_dxf = libredwg.to_dxf(src, tmp)
        res.runs += [run_json, run_dxf]
        for r in res.runs:
            for k, v in r.log_counts.get("unknown_tch_names", {}).items():
                res.tch_unknown_log[k] = res.tch_unknown_log.get(k, 0) + v

        # ---- 路径 A：JSON ----
        jd = None
        if run_json.ok:
            try:
                data, res.json_bad_numbers = load_json_text(run_json.out_path)
                jd = JsonDoc(data)
            except Exception as ex:  # noqa: BLE001  JSON 无法解析时只记原因
                res.issues.append(f"JSON 读取失败：{type(ex).__name__}")
        else:
            res.issues.append("dwgread 未能输出 JSON" + ("（超时）" if run_json.timeout else ""))
        unicode_ver = res.version in UNICODE_VERSIONS
        json_ok = False
        if unicode_ver and jd is not None:
            json_ok, n_intact, n_clean, n_nonascii = json_unicode_intact(jd)
            res.counts.update(json_cjk_intact=n_intact, json_nonascii_clean=n_clean, json_nonascii=n_nonascii)
            if json_ok:
                res.notes.append(f"R2007 及以后版本：原始 JSON 中文完整（含汉字 {n_intact} 条，非 ASCII 字符串 {n_clean}/{n_nonascii} 条无乱码），"
                                 "文字与名称直接采用，未转存 R2000")

        # ---- 转存 R2000（R2007+ 且原始 JSON 中文被丢弃或截断时）：中文文字、图层名、块名从转存件补 ----
        sources, names = [], {}
        if unicode_ver and jd is not None and not json_ok:
            run_rw = libredwg.rewrite_r2000(src, tmp)
            res.runs.append(run_rw)
            if run_rw.ok:
                run_rj = libredwg.to_json(Path(run_rw.out_path), tmp, "r2000.json")
                res.runs.append(run_rj)
                if run_rj.ok:
                    try:
                        d2, _ = load_json_text(run_rj.out_path)
                        jd2 = JsonDoc(d2)
                        for o in jd2.objects:
                            k = jd2.kind(o)
                            if k in NAMED_KINDS and isinstance(o.get("handle"), list):
                                names.setdefault((k, o["handle"][2]), []).append(fix_str(o.get("name")))
                        sources.append(Doc(jd2, trust_text=True, filter_hidden=False).text_index("转存R2000"))
                    except Exception as ex:  # noqa: BLE001
                        res.notes.append(f"转存 R2000 的 JSON 读取失败：{type(ex).__name__}")
            if not sources:
                res.issues.append("R2007 及以后版本的图未能转存 R2000，中文文字、图层名无法读取")
        if jd is not None:
            res.doc = Doc(jd, trust_text=not unicode_ver or json_ok, names=names, filter_hidden=filter_hidden)
            res.hidden_stats = res.doc.hidden_stats()
            res.counts["hidden_filtered"] = len(res.doc.hidden)
            if res.doc.hidden:
                r_ = res.hidden_stats["原因"]
                res.notes.append(f"已过滤 CAD 中不显示的图元 {len(res.doc.hidden)} 个（" + "、".join(f"{k} {v}" for k, v in r_.items()) + "）")
            res.handles_restored = jd.handles_restored
            if not jd.handles_restored:
                res.notes.append("句柄无法按顺序还原，撞号的引用按类型消歧")
            jg, jm = _json_graphic_count(jd)
            res.counts.update(json_total=jg, json_model=jm)
            res.path_used = "JSON" + ("（文字与名称取自转存 R2000）" if names else "（R2007+，原始 JSON 中文完整）" if json_ok else "")
            if names:
                res.counts["names_fixed"] = res.doc.name_stats["fixed"]
                res.counts["names_unresolved"] = res.doc.name_stats["unresolved"]
                if res.doc.name_stats["unresolved"]:
                    res.notes.append(f"{res.doc.name_stats['unresolved']} 个图层名或块名未能从转存件补全")

        # ---- 路径 B：DXF ----
        scan = dxf_scan(run_dxf.out_path) if run_dxf.ok else None
        if scan is not None and scan.ok:
            res.counts.update(dxf_total=scan.count(), dxf_model=scan.count("ENTITIES", exclude=OWNED_KINDS),
                              dxf_has_entities=scan.has_entities_section, dxf_bad_lines=scan.bad_lines)
            if not scan.has_entities_section:
                res.notes.append(f"DXF 没有 ENTITIES 段（模型空间图元整段丢失，dwg2dxf 报 BLOCK_HEADER 错误 "
                                 f"{run_dxf.log_counts.get('block_header_errors', 0)} 条），图元以 JSON 为准")
        else:
            res.notes.append("dwg2dxf 未能输出 DXF")

        if scan is not None and scan.ok:
            sources.append(dxf_text_index(scan))

        if res.doc is not None:
            res.text_stats = res.doc.merge_texts(sources)
            res.ref_stats = {k: dict(v) for k, v in jd.ref_stats.items()}
            _judge_completeness(res)
    finally:
        res.seconds = round(time.time() - t0, 2)
        if not keep_work and not work_dir:
            shutil.rmtree(tmp, ignore_errors=True)
    return res


def _judge_completeness(res):
    c = res.counts
    ref = max(c.get("json_total", 0), c.get("dxf_total", 0))
    if ref and c.get("json_total", 0) < ref * config.MIN_ENTITY_RATIO:
        res.issues.append(f"JSON 图元数 {c.get('json_total', 0)} 明显少于 DXF 的 {c.get('dxf_total', 0)}")
    if c.get("dxf_has_entities") and c.get("json_model", 0) < c.get("dxf_model", 0) * config.MIN_ENTITY_RATIO:
        res.issues.append(f"JSON 模型空间图元数 {c.get('json_model', 0)} 明显少于 DXF 的 {c.get('dxf_model', 0)}")
    ts = res.text_stats
    total = sum(ts.values())
    if total:
        ratio = ts.get("fail", 0) / total
        c["text_fail_ratio"] = round(ratio, 4)
        if ratio > config.MAX_TEXT_FAIL_RATIO:
            res.issues.append(f"文字解码失败 {ts.get('fail', 0)}/{total}（{ratio:.1%}），两条路径都未能读出")
    for purpose in ("图层", "块定义", "归属"):
        st = res.ref_stats.get(purpose)
        if not st:
            continue
        n = st["ok"] + st["missing"] + st["ambiguous"]
        bad = st["ambiguous"]
        if n and bad / n > config.MAX_AMBIGUOUS_REF_RATIO:
            res.issues.append(f"{purpose}引用无法唯一确定 {bad}/{n}")
