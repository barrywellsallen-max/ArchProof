# -*- coding: utf-8 -*-
"""调用 LibreDWG 命令行工具：dwg2dxf、dwgread -O JSON、dwgrewrite --as r2000。

所有调用都在临时目录中进行，输入文件先复制为 ASCII 文件名（Windows 版对中文路径支持不稳定）。
不使用 shell，参数以列表传入；每个子进程有超时。
"""
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from drawing import config


class LibreDWGMissing(RuntimeError):
    pass


def _exe(name):
    suffix = ".exe" if sys.platform.startswith("win") else ""
    cand = Path(config.LIBREDWG_DIR) / (name + suffix)
    if cand.exists():
        return str(cand)
    found = shutil.which(name)
    if found:
        return found
    raise LibreDWGMissing(f"找不到 LibreDWG 工具 {name}（LIBREDWG_DIR={config.LIBREDWG_DIR}），安装方法见 docs/图纸自查模块设计.md")


@dataclass
class ToolRun:
    tool: str
    ok: bool
    returncode: int | None
    seconds: float
    out_path: str = ""
    log_tail: list = field(default_factory=list)   # 日志末尾若干行（不含图纸内容以外的信息）
    log_counts: dict = field(default_factory=dict)  # 关键日志计数（BLOCK_HEADER 错误、Unknown Class TCH_* 等）
    timeout: bool = False


def _count_log(text):
    counts = {"error_lines": 0, "block_header_errors": 0, "unknown_tch": 0, "warnings": 0}
    tch = {}
    for ln in text.splitlines():
        if "ERROR" in ln:
            counts["error_lines"] += 1
        if "BLOCK_HEADER" in ln and "ERROR" in ln:
            counts["block_header_errors"] += 1
        if ln.startswith("Warning"):
            counts["warnings"] += 1
        if "Unknown Class entity" in ln and "TCH_" in ln:   # 只算图元实例；TCH_DB* 等对象不算
            counts["unknown_tch"] += 1
            name = ln[ln.find("TCH_"):].split()[0]
            tch[name] = tch.get(name, 0) + 1
    counts["unknown_tch_names"] = tch
    return counts


def run_tool(name, args, out_path, cwd):
    import time
    exe = _exe(name)
    t0 = time.time()
    try:
        p = subprocess.run([exe, *args], cwd=cwd, capture_output=True, timeout=config.TOOL_TIMEOUT_S)
        log = (p.stdout + p.stderr).decode("utf-8", "replace")
        rc, timeout = p.returncode, False
    except subprocess.TimeoutExpired:
        log, rc, timeout = "", None, True
    dt = time.time() - t0
    ok = (not timeout) and Path(out_path).exists() and Path(out_path).stat().st_size > 0
    return ToolRun(tool=name, ok=ok, returncode=rc, seconds=round(dt, 2), out_path=str(out_path) if ok else "",
                   log_tail=log.splitlines()[-5:], log_counts=_count_log(log), timeout=timeout)


def prepare(dwg_path, work_dir):
    """把 DWG 复制到工作目录，返回 ASCII 文件名路径。"""
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    dst = work / "input.dwg"
    shutil.copyfile(dwg_path, dst)
    return dst


def to_dxf(src, work_dir):
    out = Path(work_dir) / "out.dxf"
    return run_tool("dwg2dxf", ["-y", "-o", out.name, src.name], out, work_dir)


def to_json(src, work_dir, out_name="out.json"):
    out = Path(work_dir) / out_name
    return run_tool("dwgread", ["-O", "JSON", "-o", out.name, src.name], out, work_dir)


def rewrite_r2000(src, work_dir):
    out = Path(work_dir) / "r2000.dwg"
    return run_tool("dwgrewrite", ["--as", "r2000", "-o", out.name, src.name], out, work_dir)


def dwg_version(path):
    """读取 DWG 文件头的版本串（AC1015/AC1018/AC1021/AC1024/AC1027/AC1032）。"""
    with open(path, "rb") as f:
        return f.read(6).decode("ascii", "replace")


def available():
    try:
        for n in ("dwg2dxf", "dwgread", "dwgrewrite"):
            _exe(n)
        return True
    except LibreDWGMissing:
        return False


def tools_info():
    return {"LIBREDWG_DIR": config.LIBREDWG_DIR, "available": available(), "expected_version": config.LIBREDWG_VERSION,
            "platform": sys.platform, "cwd_env": bool(os.environ.get("LIBREDWG_DIR"))}
