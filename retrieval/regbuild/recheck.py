# -*- coding: utf-8 -*-
"""校验未通过（数值不一致 / 缺失）时的二次识别（每条最多一次，仅通过校验才采用）。"""
from copy import deepcopy
import json
import re

import pymupdf

from retrieval.library import norm_clause
from retrieval.personal import clauses, extract
from retrieval.regbuild import appendices, boundary, recipe
from retrieval.v2tools import new_docs


def _parse_pages(page_str: str, max_page: int) -> list[int]:
    out = []
    for part in str(page_str or "").split(","):
        s = part.strip()
        if s.isdigit():
            p = int(s)
            if 1 <= p <= max_page and p not in out:
                out.append(p)
    return out


def _align_actual(entry: dict, raw: dict, by_cid: dict):
    skel = entry["骨架"]
    rid, cid = skel["记录ID"], skel["条文号"]
    is_clause = skel["资料类型"] in ("规范条文", "附录条文")
    hits = by_cid.get(cid, []) if is_clause else ([raw[rid]] if rid in raw else [])
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1 and all(".PART" in r["记录ID"] for r in hits):
        parts = sorted(hits, key=lambda r: r["记录ID"])
        return {
            **parts[0],
            "原文文字": "\n".join(r["原文文字"] for r in parts),
            "PDF文件页码": ",".join(dict.fromkeys(p for r in parts for p in r["PDF文件页码"].split(","))),
        }
    return None


def _neighbor_pages(entries: list[dict], idx: int, by_cid: dict, raw: dict, max_page: int) -> list[int]:
    prev_p, next_p = None, None
    for j in range(idx - 1, -1, -1):
        sk = entries[j]["骨架"]
        if sk["资料类型"] in ("规范条文", "附录条文"):
            act = _align_actual(entries[j], raw, by_cid)
            ps = _parse_pages((act or {}).get("PDF文件页码", ""), max_page)
            if ps:
                prev_p = ps[-1]
                break
    for j in range(idx + 1, len(entries)):
        sk = entries[j]["骨架"]
        if sk["资料类型"] in ("规范条文", "附录条文"):
            act = _align_actual(entries[j], raw, by_cid)
            ps = _parse_pages((act or {}).get("PDF文件页码", ""), max_page)
            if ps:
                next_p = ps[0]
                break
    if prev_p is not None and next_p is not None:
        if prev_p <= next_p and next_p - prev_p <= 2:
            return list(range(prev_p, next_p + 1))
        return [prev_p]
    if prev_p is not None:
        return [prev_p]
    if next_p is not None:
        return [next_p]
    return []


def _extract_clause_candidate(lines: list[tuple[int, int, str]], cid: str, skel: dict, std: dict) -> dict | None:
    """从预处理后的识别行中抽取目标条文并按 build_record 规则整理文本。"""
    collected: list[str] = []
    used_pages: list[int] = []
    started = False
    for pno, _, t in lines:
        m = new_docs.CLAUSE_RE.match(t)
        if not started:
            if m and norm_clause(m.group(1)) == cid:
                started = True
                collected.append(t)
                used_pages.append(pno)
            continue
        if m:
            break
        compact = t.replace(" ", "")
        if compact == "条文说明" or (t.startswith("中华人民共和国国家标准") and collected):
            break
        if any(compact.startswith(x) for x in new_docs.BACK_MATTER) and len(compact) <= 10:
            break
        if clauses.HEAD_RE.fullmatch(t) or clauses.SECTION_RE.fullmatch(t) or new_docs.APPENDIX_HEAD_RE.match(t):
            break
        collected.append(t)
        if pno not in used_pages:
            used_pages.append(pno)
    if not collected:
        return None
    prefix = std["记录ID前缀"]
    info = {"name": std["规范名称"], "code": std["规范编号"], "status": "", "implement_date": ""}
    rec = clauses.build_record(
        prefix,
        {"type": skel["资料类型"], "id": "C." + cid, "cid": cid, "pages": used_pages, "lines": collected},
        info,
        "",
        "",
        set(used_pages),
    )
    rec["记录ID"] = skel["记录ID"].split(".PART")[0]
    return rec


def _extract_appendix_candidate(page_lines: list[str], skel: dict, std: dict) -> dict | None:
    headers = {re.sub(r"\s+", "", std[k]) for k in ("规范编号", "规范名称")}
    cleaned = [
        t.strip()
        for t in page_lines
        if t.strip()
        and not extract.PAGE_NO_RE.fullmatch(t.strip())
        and re.sub(r"\s+", "", t) not in headers
    ]
    if not cleaned:
        return None
    return {**deepcopy(skel), "原文文字": "\n".join(cleaned)}


def _empty_stats() -> dict:
    return {"触发条数": 0, "调用次数": 0, "采用条数": 0, "未采用条数": 0, "失败次数": 0, "用量": {}}


def recheck_failures(pdf_path, spec, raw, pages, fixes, work, reference, models, usage):
    """对首次校验为"数值不一致"或"缺失"的条目用补识别模型再识别一次；仅通过校验才采用。"""
    stats = _empty_stats()
    if not pdf_path or not pdf_path.exists():
        return raw, stats
    out_raw = deepcopy(raw)
    by_page = {p["page"]: p for p in pages}
    max_page = max(by_page) if by_page else 0
    if max_page <= 0:
        return out_raw, stats

    by_cid: dict[str, list[dict]] = {}
    for r in out_raw.values():
        if r.get("资料类型") in ("规范条文", "附录条文"):
            by_cid.setdefault(norm_clause(r["条文号"]), []).append(r)

    entries = spec.get("记录", [])
    std = spec["规范信息"]
    reocr_dir = work / "reocr_pages"
    page_lines_cache: dict[int, list[str]] = {}
    failed_pages: set[int] = set()
    attempted_keys: set[str] = set()
    usage_before = usage.summary().get("models", {})

    with pymupdf.open(pdf_path) as doc:
        num_doc_pages = len(doc)
        for idx, entry in enumerate(entries):
            skel = entry["骨架"]
            rid, cid = skel["记录ID"], skel["条文号"]
            rtype = skel["资料类型"]
            if rtype == "章节标题":
                continue
            is_clause = rtype in ("规范条文", "附录条文")
            is_appx = appendices.is_page_appendix(skel)
            if not is_clause and not (is_appx and reference):
                continue
            dedup_key = cid if is_clause else rid
            if dedup_key in attempted_keys:
                continue
            attempted_keys.add(dedup_key)
            if is_clause and cid in fixes:
                continue

            actual = _align_actual(entry, out_raw, by_cid)
            text = (actual or {}).get("原文文字")
            fig = spec.get("图表", {}).get(rid)
            if text is None or not text.strip():
                tier = "缺失"
            else:
                tier = recipe.grade(text, cid, entry, fig)
            if tier not in ("数值不一致", "缺失"):
                continue

            if actual is not None:
                target_pages = _parse_pages(actual.get("PDF文件页码", ""), num_doc_pages)
            elif is_appx and reference:
                ps = _parse_pages(skel.get("PDF文件页码", ""), num_doc_pages)
                target_pages = ps if len(ps) == 1 else []
            else:
                target_pages = _neighbor_pages(entries, idx, by_cid, out_raw, num_doc_pages)

            if not target_pages or len(target_pages) > 3:
                continue
            # 仅对含 OCR 页（source == "ocr"）的目标区域触发补识别，文字层页面不调用视觉模型
            if not any((by_page.get(p) or {}).get("source") == "ocr" for p in target_pages):
                continue

            stats["触发条数"] += 1
            call_failed = False
            combined_lines: list[tuple[int, int, str]] = []
            for pno in target_pages:
                if pno in failed_pages:
                    call_failed = True
                    break
                if pno not in page_lines_cache:
                    cache_file = reocr_dir / f"p{pno:03d}.json"
                    if cache_file.exists():
                        cached = json.loads(cache_file.read_text(encoding="utf-8"))
                        raw_plus = cached.get("raw") or ""
                    else:
                        try:
                            png = extract.render_png(doc[pno - 1])
                            raw_plus, u = models.ocr_plus(png, pno)
                        except Exception:
                            failed_pages.add(pno)
                            stats["失败次数"] += 1
                            call_failed = True
                            break
                        stats["调用次数"] += 1
                        usage.add(extract.fix_model(), "ocr_plus", pno, u)
                        reocr_dir.mkdir(parents=True, exist_ok=True)
                        cache_file.write_text(
                            json.dumps({"page": pno, "raw": raw_plus}, ensure_ascii=False),
                            encoding="utf-8",
                        )
                    page_lines_cache[pno] = extract.ocr_text_lines(raw_plus)
                for k, line_txt in enumerate(page_lines_cache[pno], 1):
                    combined_lines.append((pno, k, line_txt))

            if call_failed:
                stats["未采用条数"] += 1
                continue

            if is_clause:
                prep = boundary.preprocess_lines(combined_lines, spec, allow_any_start=True)
                cand = _extract_clause_candidate(prep, cid, skel, std)
            else:
                cand = _extract_appendix_candidate(page_lines_cache[target_pages[0]], skel, std)

            if cand is None:
                stats["未采用条数"] += 1
                continue

            cand["原文文字"] = recipe.normalize_stored_text(cand["原文文字"])
            new_tier = recipe.grade(cand["原文文字"], cid, entry, fig)
            if new_tier in ("一致", "数值一致"):
                stats["采用条数"] += 1
                if is_clause:
                    for old_rid in [k for k, v in out_raw.items()
                                    if v.get("资料类型") in ("规范条文", "附录条文") and norm_clause(v["条文号"]) == cid]:
                        out_raw.pop(old_rid, None)
                    out_raw[cand["记录ID"]] = cand
                    by_cid[cid] = [cand]
                else:
                    out_raw[rid] = cand
            else:
                stats["未采用条数"] += 1

    usage_after = usage.summary().get("models", {})
    delta_models = {}
    for mname, mvals in usage_after.items():
        prev = usage_before.get(mname, {})
        diff = {k: mvals[k] - prev.get(k, 0) for k in mvals if isinstance(mvals[k], (int, float)) and mvals[k] - prev.get(k, 0) > 0}
        if diff:
            delta_models[mname] = diff
    stats["用量"] = delta_models
    return out_raw, stats
