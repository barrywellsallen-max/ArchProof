"""图表元信息始终取自配方；参考截图直接裁剪，其余只复用个人库定位。"""
from copy import deepcopy
import json
from pathlib import Path
import shutil

from PIL import Image
import pymupdf
import requests

from retrieval.personal import figures
from retrieval.regbuild import recipe
from retrieval.regbuild.appendices import is_page_appendix
from retrieval.regbuild.readers import save


def make(pdf_path, raw_records, pages, spec, work, target, reference, models, usage, verify_only=False):
    cache = work / "screenshots.json"
    if cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        # 核对文件确实仍在；缺图时报告失败，绝不沿用一个失效链接。
        for charts in cached.values():
            for chart in charts:
                chart["截图"] = [s for s in chart["截图"] if (target / s["路径"]).is_file()]
        complete = all(len(cached.get(rid, [])) == len(e["图表"]) and
                       all(len(cached[rid][n]["截图"]) >= len(c["截图"]) for n, c in enumerate(e["图表"]))
                       for rid, e in spec.get("图表", {}).items()
                       if rid in raw_records or rid.split(".PART")[0] in raw_records)
        if verify_only or complete:
            return cached
    if verify_only:
        return {}
    localized, fallback = {}, {}
    for rid, entry in spec.get("图表", {}).items():
        base = rid.split(".PART")[0]
        raw = raw_records.get(rid) or raw_records.get(base)
        if raw is None:
            continue
        charts = deepcopy(entry["图表"])
        localized[rid] = charts
        for chart in charts:
            shots = chart["截图"]
            chart["截图"] = []
            for shot in shots:
                full_page = is_page_appendix(raw) and shot.get("整页")
                if reference and (full_page or (not shot.get("需定位", True) and shot.get("截图框"))):
                    with pymupdf.open(pdf_path) as doc:
                        pno = int(shot["页"])
                        if not 1 <= pno <= len(doc):
                            continue
                        pg = doc[pno - 1]
                        zoom = recipe._render_zoom(spec["规范信息"]["记录ID前缀"], pg.rect)
                        pix = pg.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                        box = (0, 0, im.width, im.height) if full_page else tuple(round(v * zoom) for v in shot["截图框"])
                        if not (0 <= box[0] < box[2] <= im.width and 0 <= box[1] < box[3] <= im.height):
                            continue
                        dest = target / shot["路径"]
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        im.crop(box).save(dest)
                    chart["截图"].append({"路径": shot["路径"], "页": shot["页"], "整页": shot["整页"],
                                          "_方式": "直接截"})
                elif not (reference and is_page_appendix(raw)):
                    fallback[base] = {**raw, "表格或公式版面": "需结合原页"}
    if fallback:
        try:
            found, _, _ = figures.make(pdf_path, fallback, {p["page"]: p["lines"] for p in pages}, models, work, usage)
        except (OSError, ValueError, RuntimeError, requests.RequestException):
            # 图表定位失败不把已经识别的正文整本丢掉；空截图由报告逐条列出。
            found = {}
        for rid, charts in localized.items():
            actual = found.get(rid.split(".PART")[0], {}).get("图表", [])
            for chart in charts:
                if chart["截图"]:
                    continue
                matching = [c for c in actual if chart["编号"] and c["编号"] == chart["编号"]]
                if not matching and len(charts) == len(actual) == 1:
                    matching = actual
                for c in matching:
                    for s in c["截图"]:
                        # 个人库定位失败时退回整页，本任务按失败计，不冒充已定位图表。
                        if s.get("整页"):
                            continue
                        src = work / "figures" / s["路径"]
                        dest = target / s["路径"]
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(src, dest)
                        chart["截图"].append({**s, "_方式": "模型定位"})
    save(cache, localized)
    return localized


def stats(spec, charts, included):
    counts = {"直接截": 0, "模型定位": 0, "失败": 0}
    seen, failed_paths, failures = set(), set(), []
    for rid, entry in spec.get("图表", {}).items():
        if rid not in included and rid.split(".PART")[0] not in included:
            continue
        actual = charts.get(rid, [])
        for n, chart in enumerate(entry["图表"]):
            shots = actual[n]["截图"] if n < len(actual) else []
            for s in shots:
                if s["路径"] not in seen:
                    seen.add(s["路径"])
                    counts[s["_方式"]] += 1
            missing = max(0, len(chart["截图"]) - len(shots))
            if missing:
                failed_paths.update(s["路径"] for s in chart["截图"][len(shots):])
                failures.append(f"{rid} {chart['编号']}：缺 {missing} 张截图")
    counts["失败"] = len(failed_paths)
    return counts, failures
