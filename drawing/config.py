# -*- coding: utf-8 -*-
"""图纸自查模块的路径与阈值配置。

阈值都是读图层"判定读取是否可靠"的口径，改动需同步 docs/图纸自查模块设计.md。
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# LibreDWG 可执行文件目录：本机默认 tools/libredwg/（不入库），Docker 中为 /opt/libredwg/bin 或系统 PATH
LIBREDWG_DIR = os.environ.get("LIBREDWG_DIR", str(ROOT / "tools" / "libredwg"))
LIBREDWG_VERSION = "0.13.3"

# 单个 LibreDWG 子进程的超时（秒）；整份图的处理超时在接口层另设（DRAWING_TIMEOUT_S）
TOOL_TIMEOUT_S = int(os.environ.get("DRAWING_TOOL_TIMEOUT_S", "90"))

# ---- 读取完整性判定（整图检查"读取不全"）----
# 选用路径的图元数低于两路最大值的这个比例 → 读取不全
MIN_ENTITY_RATIO = 0.98
# 文字（TEXT/MTEXT/ATTRIB）合并两路后仍解码失败的比例超过它 → 读取不全
MAX_TEXT_FAIL_RATIO = 0.02
# 与图纸判定有关的引用（图层、块定义、归属）无法唯一确定的比例超过它 → 读取不全
MAX_AMBIGUOUS_REF_RATIO = 0.01

# 块嵌套展开的最大层数（超出部分不展开，并计入"未展开"）
MAX_INSERT_DEPTH = 8

# ---- CAD 中不显示的内容（10/26）----
# 图元自身不可见（公共数据 invisible 第 0 位）、所在图层关闭或冻结的图元，读图时过滤，不参与识别、不画进定位图；
# 设 DRAWING_FILTER_HIDDEN=0 可关闭过滤（对比与排查用）。图层位定义见 docs/图纸自查模块设计.md 第 3 节第 8 条。
FILTER_HIDDEN = os.environ.get("DRAWING_FILTER_HIDDEN", "1") != "0"
