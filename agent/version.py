# -*- coding: utf-8 -*-
"""程序版本号、语义化版本比较与运行方式识别。"""
import os
from pathlib import Path
import re

VERSION = "0.1.0"
LAUNCHER_ENV = "ZHUCHA_LAUNCHER"
RELEASES_API_URL = "https://api.github.com/repos/barrywellsallen-max/ArchProof/releases/latest"
RELEASES_PAGE_URL = "https://github.com/barrywellsallen-max/ArchProof/releases"

_SEMVER_RE = re.compile(
    r"^[vV]?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


def is_docker() -> bool:
    """判断当前是否运行在 Docker 容器内。"""
    return Path("/.dockerenv").exists()


def runtime_kind(root: Path | None = None) -> str:
    """识别当前运行方式：release（发布包）/ docker / source（源码）。"""
    if is_docker():
        return "docker"
    base = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    if (base / "VERSION").is_file() and os.environ.get(LAUNCHER_ENV) == "1":
        return "release"
    return "source"


def parse_semver(raw: str | None):
    """按 SemVer 2.0.0 解析版本号；不支持的格式返回 None。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    m = _SEMVER_RE.fullmatch(text)
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_raw = m.group(4)
    if pre_raw is None:
        return (major, minor, patch, ())
    parts = pre_raw.split(".")
    parsed = []
    for part in parts:
        if not part:
            return None
        if part.isdigit():
            if len(part) > 1 and part.startswith("0"):
                return None
            parsed.append((0, int(part)))
        else:
            parsed.append((1, part))
    return (major, minor, patch, tuple(parsed))


def normalize_version(raw: str | None) -> str:
    """去掉语义化版本号前导 v；非语义化标签原样去空白返回。"""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if parse_semver(text) is not None and text[:1] in ("v", "V"):
        return text[1:]
    return text


def compare_versions(current: str | None, latest: str | None) -> int | None:
    """比较两个语义化版本号：current < latest 返回 -1，相等返回 0，大于返回 1，无法判断返回 None。"""
    a = parse_semver(current)
    b = parse_semver(latest)
    if a is None or b is None:
        return None
    if a[:3] != b[:3]:
        return -1 if a[:3] < b[:3] else 1
    pa, pb = a[3], b[3]
    if not pa and not pb:
        return 0
    if not pa:
        return 1
    if not pb:
        return -1
    for ia, ib in zip(pa, pb):
        if ia == ib:
            continue
        return -1 if ia < ib else 1
    if len(pa) == len(pb):
        return 0
    return -1 if len(pa) < len(pb) else 1


def update_instructions(runtime: str, app_mode: str) -> dict:
    """按运行方式与启动模式返回对应的更新步骤与命令。"""
    if app_mode == "online":
        if runtime == "docker":
            return {
                "command": "git pull\ndocker compose up -d --build",
                "steps": [
                    "在服务器项目目录执行 git pull（或重新下载新版代码解压，保留 .env 与 data/）",
                    "执行 docker compose up -d --build 重新构建并启动",
                    "数据与规范库保存在 data/ 目录中不会丢失，更新前建议先备份数据库",
                ],
            }
        return {
            "command": "git pull\n.venv/bin/python -m pip install -r requirements.txt\ncd web && npm ci && npm run build",
            "steps": [
                "在项目目录执行 git pull 拉取最新代码",
                "安装更新后的依赖：pip install -r requirements.txt",
                "在 web/ 目录重新构建前端：npm ci && npm run build",
                "重启后端服务（数据保存在 agent_data/ 与 data/ 中不会丢失）",
            ],
        }
    if runtime == "release":
        return {
            "command": "",
            "steps": [
                "点击下方“一键更新”按钮，程序会自动下载、校验 SHA-256、备份旧版并替换后重启",
                "更新期间程序会重启，agent_data/ 与 data/ 中的数据不受影响",
            ],
        }
    if runtime == "docker":
        return {
            "command": "git pull\ndocker compose -f docker-compose.local.yml up -d --build",
            "steps": [
                "在项目目录执行 git pull（或重新下载新版代码解压，保留原有 data/ 目录）",
                "执行 docker compose -f docker-compose.local.yml up -d --build 重新构建并启动",
                "数据与规范库在 data/ 目录中不会丢失",
            ],
        }
    return {
        "command": "git pull\n.venv/bin/python -m pip install -r requirements.txt\ncd web && npm ci && npm run build",
        "steps": [
            "在项目目录执行 git pull 拉取最新代码",
            "安装更新后的依赖：pip install -r requirements.txt",
            "在 web/ 目录重新构建前端：npm ci && npm run build",
            "重新启动程序（agent_data/ 与 data/ 中的数据不受影响）",
        ],
    }
