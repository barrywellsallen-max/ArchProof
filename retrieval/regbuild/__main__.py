"""用户自备 PDF 生成本地规范库：识别、对齐、校验、截图、建索引与报告。"""
import argparse
from collections import OrderedDict
from copy import deepcopy
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

if __name__ == '__main__':
    # 生成命令不依赖已存在的库；检索与旧建库脚本仍严格报错。
    from agent.mode import enable_library_build
    enable_library_build()

from retrieval import build_kb, clients, config
from retrieval.library import GRADE_EXACT, GRADE_MISMATCH, GRADE_TEXT, norm_clause
from retrieval.personal import extract, meta
from retrieval.regbuild import appendices, recheck, recipe, report, screenshots
from retrieval.regbuild.readers import NoRecognition, extract_cover, read_records, save
from retrieval.v2tools import store

GRADES = {"一致": GRADE_EXACT, "数值一致": GRADE_TEXT, "数值不一致": GRADE_MISMATCH}
PUBLIC = config.ROOT / "regulations"


def default_out():
    return Path("/data/regulations") if Path("/.dockerenv").exists() else config.ROOT / "data" / "regulations"


def validate_out(out):
    out = Path(out).resolve()
    protected = (config.ROOT / "retrieval_migration", PUBLIC)
    for path in protected:
        path = path.resolve()
        if out == path or path in out.parents or out in path.parents:
            raise ValueError("--out 不得指向或覆盖 retrieval_migration/ 或 regulations/；请使用独立数据目录")
    return out


def load(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _write_progress(path, data):
    """仅当调用方通过环境变量指定状态文件时写入，不影响命令行默认输出目录。"""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".regbuild-progress-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.01)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def pdf_files(inputs):
    paths, seen = [], set()
    for name in inputs:
        p = Path(name).resolve()
        if not p.exists():
            raise ValueError(f"PDF 路径不存在：{p}")
        candidates = sorted(p.rglob("*")) if p.is_dir() else [p]
        for f in candidates:
            if f.is_file() and f.suffix.lower() == ".pdf" and f not in seen:
                paths.append(f)
                seen.add(f)
    return paths


def identify(pdf, specs, catalog, incoming, models):
    with pdf.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    for dirname, spec in specs.items():
        if digest == spec["参考PDF"].get("SHA256"):
            return dirname, digest, "参考 PDF", ""
    work = incoming / digest
    pages = extract_cover(pdf, work, models, extract.Usage(work / "usage.jsonl"))
    guess = meta.identify(pages)
    rel = meta.relation(guess["code"], catalog)
    if rel["kind"] == "other_edition":
        return None, digest, "", f"版次与配方不同（配方为 {rel['official']['year']} 年版），请换对应版次的 PDF，或用个人规范库上传"
    if rel["kind"] != "duplicate":
        return None, digest, "", "不在 13 本清单内，请用个人规范库上传"
    dirname = next(k for k, v in specs.items() if v["规范信息"]["规范编号"] == rel["official"]["code"])
    return dirname, digest, "封面编号", ""


def expected_tokens(entry, fig):
    if fig is not None:
        return fig.get("含表注非表格文字序列", fig["非表格文字序列"])
    return entry.get("合并数值与用词序列", entry["数值与用词序列"])


def _align(spec, raw, fixes):
    """章节标题取配方；条文按编号对齐；多段合为一条，重复编号绝不猜选。"""
    by_cid = {}
    for rid, r in raw.items():
        if r.get("资料类型") in ("规范条文", "附录条文"):
            by_cid.setdefault(norm_clause(r["条文号"]), []).append(r)
    out, rows, missing, consumed, done_cids, ntts = OrderedDict(), [], [], set(), set(), {}
    for entry in spec["记录"]:
        skel = deepcopy(entry["骨架"])
        rid, cid = skel["记录ID"], skel["条文号"]
        is_clause = skel["资料类型"] in ("规范条文", "附录条文")
        if is_clause and cid in done_cids:
            continue
        if is_clause:
            done_cids.add(cid)
        fig = spec.get("图表", {}).get(rid)
        if skel["资料类型"] == "章节标题":
            # 页码只从用户 PDF 中确实识别的标题 / 其后条文取得；不能借配方页码冒充。
            heading = next((r for r in raw.values() if r["资料类型"] == "章节标题" and
                            recipe.fingerprint(r["原文文字"], "无")[0] == entry["正文指纹"]), None)
            out[rid] = {**skel, "原文文字": entry["标题文字"], "文字差异待复核": GRADE_EXACT,
                        "PDF文件页码": heading["PDF文件页码"] if heading else ""}
            if heading:
                consumed.add(heading["记录ID"])
            continue
        hits = by_cid.get(cid, []) if is_clause else [raw[rid]] if rid in raw else []
        for r in hits:
            consumed.add(r["记录ID"])
        actual = hits[0] if len(hits) == 1 else None
        if len(hits) > 1 and all(".PART" in r["记录ID"] for r in hits):
            parts = sorted(hits, key=lambda r: r["记录ID"])
            actual = {**parts[0], "原文文字": "\n".join(r["原文文字"] for r in parts),
                      "PDF文件页码": ",".join(dict.fromkeys(p for r in parts for p in r["PDF文件页码"].split(",")))}
        text = fixes.get(cid) if is_clause and cid in fixes else (actual or {}).get("原文文字")
        page = (actual or {}).get("PDF文件页码", "")
        if text is None or not text.strip():
            tier = "缺失"
            missing.append(rid.split(".PART")[0])
            marks = expected_tokens(entry, fig)
        else:
            text = recipe.normalize_stored_text(text)
            if fig is not None:
                tier, selected_ntt, exp = recipe.grade_figure(text, cid, fig)
                user_marks = recipe.tokens(selected_ntt, "无")
                captions = [f"{c['编号']} {c['名称']}（见附图）".strip() for c in fig["图表"]
                            if c["编号"] or c["名称"]]
                text = "\n".join([selected_ntt, *captions]).strip()
            else:
                tier = recipe.grade(text, cid, entry)
                user_marks = recipe.tokens(text, cid)
                exp = expected_tokens(entry, None)
            marks = [x for tag, i, j, _, _ in SequenceMatcher(None, exp, user_marks, autojunk=False).get_opcodes()
                     if tag != "equal" for x in exp[i:j]]
            if entry["分段数"] > 1:
                rid = rid.split(".PART")[0]
                skel.update(记录ID=rid, 分段="1/1")
            if fig is not None:
                ntts[rid] = selected_ntt
            out[rid] = {**skel, "文字差异待复核": GRADES[tier], "PDF文件页码": page, "原文文字": text}
        rows.append({"条文号": cid if is_clause else rid, "档位": tier, "页码": page, "记号": marks,
                     "是条文": is_clause, "是整页附录": appendices.is_page_appendix(skel)})
    extra = [rid for rid, r in raw.items() if rid not in consumed and r["资料类型"] != "章节标题"]
    return out, rows, missing, extra, ntts


def align(spec, raw, fixes):
    out, rows, missing, extra, _ = _align(spec, raw, fixes)
    return out, rows, missing, extra


def write_book(spec, raw, fixes, charts, target, reference=True):
    records, rows, missing, extra, ntts = _align(spec, raw, fixes)
    manifest = OrderedDict()
    for rid, entry in spec.get("图表", {}).items():
        actual = records.get(rid) or records.get(rid.split(".PART")[0])
        if actual is None:
            continue
        # 对齐时已选定与写库正文一致的非表格文字，直接复用而不重新补写或改档。
        if actual["记录ID"] in ntts:
            ntt = ntts[actual["记录ID"]]
        else:
            original = raw.get(rid) or next((r for r in raw.values() if r["条文号"] == entry["条文号"]), {})
            text = recipe.normalize_stored_text(fixes.get(entry["条文号"], original.get("原文文字", "")))
            ntt = recipe.non_table_text({"原文文字": text, "条文号": entry["条文号"]})
        manifest[actual["记录ID"]] = {k: deepcopy(entry[k]) for k in
                                      ("记录ID", "条文号", "资料类型", "需结合原页", "版面")}
        manifest[actual["记录ID"]].update({"记录ID": actual["记录ID"], "页码": actual["PDF文件页码"],
            "非表格文字": ntt,
            "图表": [{**{k: deepcopy(c[k]) for k in ("编号", "名称", "类型", "所属条文", "列表头", "行表头")},
                     "截图": [{k: s[k] for k in ("路径", "页", "整页")} for s in
                              (charts.get(rid, [])[n]["截图"] if n < len(charts.get(rid, [])) else [])]}
                     for n, c in enumerate(entry["图表"])]})
    target.mkdir(parents=True, exist_ok=True)
    (target / "校对库.txt").write_text(store.merged_text(records), encoding="utf-8")
    save(target / "图表" / "图表清单.json", manifest)
    counts = {g: sum(r["档位"] == g for r in rows if r["是条文"]) for g in ("一致", "数值一致", "数值不一致", "缺失")}
    shot_counts, failed = screenshots.stats(spec, charts, records)
    appendix_rows = [r for r in rows if r["是整页附录"]]
    appendix_missing = [r["条文号"] for r in appendix_rows if r["档位"] == "缺失"]
    return {"四档": counts, "条文数": sum(counts.values()), "记录数": len(records),
            "整页附录": {"补齐": len(appendix_rows) - len(appendix_missing), "缺失": len(appendix_missing)},
            "整页附录缺失": appendix_missing,
            "整页附录说明": "整页附录" if reference else "整页附录（非参考 PDF 无法按页对应）",
            "缺失": [rid for rid in missing if rid not in appendix_missing],
            "多出": extra, "截图": shot_counts, "截图失败": failed, "逐条": rows}


def run(inputs, out, only=None, verify_only=False, no_embed=False, public_dir=None, models=None):
    out = validate_out(out)
    public = Path(public_dir or PUBLIC)
    catalog = load(public / "规范清单.json")
    specs = OrderedDict((s.get("目录") or store.dir_name(s["规范编号"]), None) for s in catalog)
    for dirname in specs:
        specs[dirname] = load(public / "配方" / f"{dirname}.json")
        if specs[dirname] is None:
            raise ValueError(f"缺少公开配方：{dirname}")
    if only and only not in specs:
        raise ValueError(f"--only 不在公开清单内：{only}")
    models = NoRecognition() if verify_only else models or extract.Models()
    work_root = out / "_work"
    incoming = work_root / "_incoming"
    lib = out / "规范库"
    old_catalog = {s["记录ID前缀"]: s for s in load(lib / "规范清单.json", [])}
    progress_raw = os.environ.get("REGBUILD_PROGRESS_FILE", "").strip()
    progress_path = Path(progress_raw) if progress_raw else None
    catalog_info = OrderedDict(
        (s.get("目录") or store.dir_name(s["规范编号"]),
         {"dirname": s.get("目录") or store.dir_name(s["规范编号"]),
          "code": s["规范编号"], "name": s["规范名称"],
          "optional": not bool(s.get("是否参与问答检索", True))})
        for s in catalog
    )
    progress = {
        "phase": "identifying", "total": 0, "current": 0, "current_book": None,
        "identified": [], "catalog_total": len(catalog), "missing_books": [],
        "books": [], "reports": [], "errors": [],
    }
    jobs, skipped, errors = OrderedDict(), [], []
    pdfs = pdf_files(inputs)
    if pdfs:
        print(f"[识别] 开始识别 {len(pdfs)} 个 PDF 文件", flush=True)
    _write_progress(progress_path, progress)
    for pdf in pdfs:
        try:
            if verify_only:
                with pdf.open("rb") as f:
                    digest = hashlib.file_digest(f, "sha256").hexdigest()
                match = next(((d, load(work_root / d / "input.json")) for d in specs
                              if (load(work_root / d / "input.json", {}) or {}).get("sha256") == digest), None)
                if not match:
                    reason = "没有该 PDF 的缓存，请先正常生成一次"
                    skipped.append(f"{pdf.name}：{reason}")
                    progress["identified"].append({"file": pdf.name, "status": "skipped", "dirname": "", "code": "", "name": "", "how": "", "reason": reason})
                    print(f"[识别] {pdf.name} -> 跳过：{reason}", flush=True)
                    _write_progress(progress_path, progress)
                    continue
                dirname, state = match
                how = state["认定方式"]
            else:
                dirname, digest, how, reason = identify(pdf, specs, catalog, incoming, models)
                if not dirname:
                    skipped.append(f"{pdf.name}：{reason}")
                    progress["identified"].append({"file": pdf.name, "status": "skipped", "dirname": "", "code": "", "name": "", "how": "", "reason": reason})
                    print(f"[识别] {pdf.name} -> 跳过：{reason}", flush=True)
                    _write_progress(progress_path, progress)
                    continue
            info = catalog_info[dirname]
            if only and dirname != only:
                reason = f"--only 未选择 {dirname}"
                skipped.append(f"{pdf.name}：{reason}")
                progress["identified"].append({"file": pdf.name, "status": "skipped", "dirname": dirname, "code": info["code"], "name": info["name"], "how": how, "reason": reason})
                print(f"[识别] {pdf.name} -> 跳过：{reason}", flush=True)
                _write_progress(progress_path, progress)
                continue
            if dirname in jobs:
                reason = "同一本规范有多份 PDF，只使用第一份"
                skipped.append(f"{pdf.name}：{reason}")
                progress["identified"].append({"file": pdf.name, "status": "duplicate", "dirname": dirname, "code": info["code"], "name": info["name"], "how": how, "reason": reason})
                print(f"[识别] {pdf.name} -> 跳过：{reason}", flush=True)
                _write_progress(progress_path, progress)
                continue
            jobs[dirname] = {"path": str(pdf), "sha256": digest, "认定方式": how}
            progress["identified"].append({"file": pdf.name, "status": "matched", "dirname": dirname, "code": info["code"], "name": info["name"], "how": how, "reason": ""})
            print(f"[识别] {pdf.name} -> {dirname} 《{info['name']}》（{info['code']}）[{how}]", flush=True)
            _write_progress(progress_path, progress)
        except Exception as exc:
            reason = f"识别失败（{type(exc).__name__}），请核对 PDF 或缓存"
            errors.append(f"{pdf.name}：{reason}")
            progress["identified"].append({"file": pdf.name, "status": "error", "dirname": "", "code": "", "name": "", "how": "", "reason": reason})
            progress["errors"] = list(errors)
            print(f"[识别] {pdf.name} -> 失败：{reason}", flush=True)
            _write_progress(progress_path, progress)
    if verify_only and not inputs:
        for dirname in specs:
            state = load(work_root / dirname / "input.json")
            if state and (not only or only == dirname):
                jobs[dirname] = state
        if not jobs:
            raise ValueError("没有可复核的识别缓存，请先提供 PDF 正常生成一次")
    already_ready = {(s.get("目录") or store.dir_name(s["规范编号"])) for s in old_catalog.values() if s.get("本地已生成", True)}
    progress["total"] = len(jobs)
    progress["missing_books"] = [catalog_info[d] for d in specs if d not in jobs and d not in already_ready]
    progress["phase"] = "building" if jobs else "done"
    _write_progress(progress_path, progress)
    books = []
    for idx, (dirname, state) in enumerate(jobs.items(), 1):
        info = catalog_info[dirname]
        print(f"[进度] {idx}/{len(jobs)} {dirname} 识别中", flush=True)
        progress["current"] = idx
        progress["current_book"] = {**info, "stage": "识别中"}
        _write_progress(progress_path, progress)
        try:
            work, spec, target = work_root / dirname, specs[dirname], lib / dirname
            previous = load(work / "input.json", {})
            if previous and previous.get("sha256") != state["sha256"]:
                # 换 PDF 时归档旧缓存，避免沿用上一本 PDF 的页码 / OCR / 截图。
                archive = work_root / "_previous" / f"{dirname}_{time.time_ns()}"
                archive.parent.mkdir(parents=True, exist_ok=True)
                work.rename(archive)
                previous = {}
            work.mkdir(parents=True, exist_ok=True)
            if (incoming / state["sha256"]).exists() and not previous:
                shutil.copytree(incoming / state["sha256"], work, dirs_exist_ok=True)
            usage = extract.Usage(work / "usage.jsonl")
            reference = bool(state["sha256"] and state["sha256"] == spec["参考PDF"].get("SHA256"))
            if verify_only:
                raw = load(work / "records.json")
                if raw is None:
                    raise ValueError("缓存不完整，请先正常生成一次")
                pages = [load(p) for p in sorted((work / "pages").glob("p[0-9][0-9][0-9].json"))]
            else:
                save(work / "input.json", state)
                raw, pages = read_records(Path(state["path"]), spec["规范信息"], work, reference, models, usage, spec=spec)
            raw = appendices.supplement(spec, raw, pages, reference)
            fixes = load(target / "人工修正.json", {})
            if not isinstance(fixes, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in fixes.items()):
                raise ValueError("人工修正.json 必须是条文号到正文字符串的对象")
            fixes = {norm_clause(k): v for k, v in fixes.items()}
            if verify_only:
                recheck_stats = recheck._empty_stats()
            else:
                raw, recheck_stats = recheck.recheck_failures(
                    Path(state["path"]), spec, raw, pages, fixes, work, reference, models, usage
                )
                save(work / "records.json", raw)
            # 已识别条文使用人工修正后的正文定位；缺失条文页码未知，不猜截图位置。
            corrected = deepcopy(raw)
            for cid, text in fixes.items():
                hit = next((r for r in corrected.values() if r["条文号"] == cid), None)
                if hit:
                    hit["原文文字"] = text
            charts = screenshots.make(Path(state["path"]), corrected, pages, spec, work, target,
                                      reference, models, usage, verify_only=verify_only)
            book = write_book(spec, raw, fixes, charts, target, reference)
            book.update({"目录": dirname, "认定方式": state["认定方式"], "用量": usage.summary(), "二次识别": recheck_stats})
            books.append(book)
            std = deepcopy(spec["规范信息"])
            std.update({"生成方式": "本地生成", "本地已生成": True, "记录数": book["记录数"], "页码说明": ""})
            old_catalog[std["记录ID前缀"]] = std
            g = book["四档"]
            print(f"[完成] {idx}/{len(jobs)} {dirname} 一致 {g['一致']} / 数值一致 {g['数值一致']} / 数值不一致 {g['数值不一致']} / 缺失 {g['缺失']}", flush=True)
            progress["books"].append({
                "dirname": dirname, "code": info["code"], "name": info["name"],
                "how": state["认定方式"], "clause_count": book["条文数"], "grades": dict(g),
            })
            _write_progress(progress_path, progress)
        except Exception as exc:
            errors.append(f"{dirname}：生成失败（{type(exc).__name__}），请核对 PDF、人工修正格式与缓存；已用模型量保留在工作目录")
            print(f"[失败] {idx}/{len(jobs)} {dirname} 生成失败（{type(exc).__name__}）", flush=True)
            progress["errors"] = list(errors)
            _write_progress(progress_path, progress)
    embedding = None
    if books:
        print("[进度] 正在建索引", flush=True)
        progress["phase"] = "indexing"
        progress["current_book"] = None
        _write_progress(progress_path, progress)
        save(lib / "规范清单.json", [old_catalog.get(s["记录ID前缀"], {**s, "本地已生成": False}) for s in catalog])
        shutil.copyfile(public / "替代对照表.json", lib / "替代对照表.json")
        before = clients.stats()
        try:
            build_kb.main(["--lib", str(lib), "--out", str(out / "build"), *(["--no-embed"] if no_embed else [])])
        except Exception as exc:
            errors.append(f"建索引失败（{type(exc).__name__}），可重跑续建；请核对 Key 配置与生成记录")
        after = clients.stats()
        embedding = {k: after.get(k, 0) - before.get(k, 0) for k in after if k.startswith("embed_")}
        embed_usage = extract.Usage(work_root / "建索引用量.jsonl")
        for i in range(embedding.get("embed_calls", 0)):
            embed_usage.add(config.EMBED_MODEL, "embed", 0,
                            {"texts": embedding.get("embed_texts", 0), "total_tokens": embedding.get("embed_tokens", 0)} if i == 0 else {})
    out.mkdir(parents=True, exist_ok=True)
    paths = report.write(out, books, skipped + errors, embedding)
    progress["phase"] = "failed" if errors else "done"
    progress["reports"] = [p.name for p in paths]
    progress["errors"] = list(errors)
    _write_progress(progress_path, progress)
    for message in skipped + errors:
        print(message)
    for p in paths:
        print(p)
    return {"books": books, "skipped": skipped, "errors": errors, "reports": paths}


def main(argv=None):
    parser = argparse.ArgumentParser(description="从自备 PDF 生成已校验的本地规范库（只需智谱 Key）")
    parser.add_argument("--pdf", nargs="+", action="extend", default=[], help="PDF 文件或目录，可重复")
    parser.add_argument("--out", type=Path, default=None, help="数据根目录，默认 Docker /data/regulations 或项目 data/regulations")
    parser.add_argument("--only", help="仅处理这本规范的目录名，如 GB50016-2014")
    parser.add_argument("--verify-only", action="store_true", help="仅用缓存与人工修正重新校验，不调用识别模型")
    parser.add_argument("--no-embed", action="store_true", help="只生成文本与分块，不调用嵌入")
    args = parser.parse_args(argv)
    if not args.pdf and not args.verify_only:
        parser.error("请用 --pdf 提供 PDF 文件或目录；已有缓存可用 --verify-only")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = run(args.pdf, args.out or default_out(), args.only, args.verify_only, args.no_embed)
    except (ValueError, OSError) as exc:
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
