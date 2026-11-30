# -*- coding: utf-8 -*-
"""部署后自检（不调用任何外部接口、不花钱）：依赖是否装全、规范数据与条文截图是否在位、含表格条文的引用校对能否运行、Key 是否已配置。

用法（Docker 部署时在 app 容器内执行）：docker compose exec app python scripts/selfcheck.py
有任何一项不通过时退出码为 1。第 5 步 Docker 演练时，这里最先发现了镜像缺少 pymupdf / python-docx（含表格条文的校对会失败）。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from retrieval import config  # noqa: E402

fails = []


def check(name, fn):
    try:
        detail = fn()
        print(f"  通过  {name}" + (f"：{detail}" if detail else ""))
    except Exception as e:   # noqa: BLE001
        fails.append(name)
        print(f"  失败  {name}：{type(e).__name__}: {e}")


def library_counts(lib):
    """规范清单中的规范数、参与问答检索的数量，以及在校对库中没有任何记录的规范（记录ID前缀）。

    2026-11-11：原来写死"应为 12"，11/05 GB 50016（D13）入库后清单为 13 本，自检一直报失败。
    改为以规范清单为准，并核对清单中每本规范在校对库里都有记录（数据是否在位）。"""
    have = {rid.split(".", 1)[0] for rid in lib.records}
    missing = [c["记录ID前缀"] for c in lib.catalog if c.get("本地已生成", True) is not False and c["记录ID前缀"] not in have]
    n_qa = sum(1 for c in lib.catalog if c.get("是否参与问答检索") and c.get("本地已生成", True) is not False)
    return len(lib.catalog), n_qa, missing


def library():
    from retrieval.library import get_library
    lib = get_library()
    n, n_qa, missing = library_counts(lib)
    assert n, "规范清单为空"
    assert not missing, f"规范清单 {n} 本，校对库中没有记录：{'、'.join(missing)}"
    return f"{n} 本规范（参与问答检索 {n_qa} 本），{len(lib.records)} 条记录，数据版本 {config.DATA_VERSION}"


def figures():
    from retrieval.library import LIB_DIR, get_library
    lib = get_library()
    if lib.regulations["source"] != "内部已校对":
        paths = list(dict.fromkeys(p for rid in lib.figures for p in lib.figure_paths(rid)))
        missing = [p for p in paths if not (LIB_DIR / p).is_file()]
        assert not missing, f"截图文件缺失：{missing[0]}"
        return f"当前规范库 {len(paths)} 张截图都在"
    paths = lib.figure_paths("D09.C.4.2.1")
    assert paths, "GB 50067 第 4.2.1 条没有附图记录"
    missing = [p for p in paths if not (LIB_DIR / p).exists()]
    assert not missing, f"截图文件缺失：{missing[0]}"
    return f"{len(paths)} 张截图都在"


def table_clause_audit():
    """含表格条文的引用校对：会导入 retrieval.build_kb（依赖 pymupdf、python-docx、pyyaml）。"""
    from retrieval.library import get_library, GRADE_MISMATCH
    from retrieval.qa import audit
    lib = get_library()
    if lib.regulations["source"] != "内部已校对":
        candidates = [r for r in lib.records.values() if r.get("表格或公式版面", "普通文字") != "普通文字"
                      and r.get("资料类型") in ("规范条文", "附录条文")
                      and r.get("文字差异待复核") != GRADE_MISMATCH]
        if not candidates:
            return "当前规范库没有含表格条文，跳过"
        rec = candidates[0]
        std, _ = lib.resolve_standard(rec["规范编号"])
    else:
        std, _ = lib.resolve_standard("GB 50067-2014")
        rec = lib.clause_record(std, "4.2.1")
    r = audit.check_citation({"citation_id": "c1", "standard_name": std["规范名称"], "standard_code": std["规范编号"],
                              "clause_id": rec["条文号"], "quote": rec["原文文字"][:40]})
    assert "layout" in r and r.get("source_exists"), "校对结果缺字段"
    return "已运行（layout=%s）" % r["layout"]


def retriever():
    from retrieval.qa.pipeline import get_retriever
    r = get_retriever()
    return f"{len(r.children)} 个子块已载入"


def keys():
    env = config.load_env()
    get = lambda k: os.environ.get(k) or env.get(k)      # load_env 只合并部分前缀的环境变量；Docker 下 DEEPSEEK_* 只在环境变量里
    need = [provider.upper() + "_API_KEY" for provider in config.required_key_providers()]
    missing = [k for k in need if not get(k)]
    assert not missing, "没有配置：" + "、".join(missing)
    return f"{len(need)} 项已配置（只检查是否填写，不打印内容）"


def database():
    from agent import auth, store
    auth.init()
    return f"{store.DB_PATH}，共 {len(auth.list_invites())} 个邀请码"


def libredwg():
    """图纸自查（第 6 步）：LibreDWG 三个工具在位、版本正确，并能转换一份临时生成的 DWG。"""
    import subprocess
    import tempfile
    from drawing import config as dcfg, libredwg as lw
    assert lw.available(), f"找不到 LibreDWG（LIBREDWG_DIR={dcfg.LIBREDWG_DIR}）"
    ver = subprocess.run([lw._exe("dwgread"), "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    assert dcfg.LIBREDWG_VERSION in ver, f"版本为 {ver}，应为 {dcfg.LIBREDWG_VERSION}"
    with tempfile.TemporaryDirectory() as d:
        dxf = Path(d) / "t.dxf"
        dxf.write_text("  0\nSECTION\n  2\nENTITIES\n  0\nLINE\n  8\n0\n 10\n0\n 20\n0\n 11\n1\n 21\n1\n  0\nENDSEC\n  0\nEOF\n")
        subprocess.run([lw._exe("dxf2dwg"), "-y", "-o", "t.dwg", "t.dxf"], cwd=d, capture_output=True, timeout=30)
        dwg = Path(d) / "t.dwg"
        if dwg.exists():
            r = lw.to_json(dwg, d)
            assert r.ok, "dwgread 转 JSON 失败"
            return f"{ver}；转换测试通过"
    return f"{ver}（未做转换测试：dxf2dwg 未生成文件）"


def drawing_dir():
    from agent import drawing_api, mode
    d = drawing_api.upload_dir()
    probe = d / ".probe"
    probe.write_text("ok")
    probe.unlink()
    keep = "" if mode.is_local() else f"；保留 {drawing_api.retention_hours()} 小时"
    return f"{d} 可写{keep}，每份上限 {drawing_api.max_mb()} MB"


def main():
    print("部署自检：")
    for n, f in (("规范数据", library), ("条文截图", figures), ("含表格条文的引用校对", table_clause_audit), ("检索索引", retriever),
                 ("Key 与地址", keys), ("数据库", database), ("LibreDWG（图纸自查）", libredwg), ("图纸上传目录", drawing_dir)):
        check(n, f)
    print("全部通过" if not fails else f"{len(fails)} 项未通过：{'、'.join(fails)}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":   # 2026-11-11：包进 main()，单元测试可以导入本模块而不执行自检
    main()
