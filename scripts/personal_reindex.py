# -*- coding: utf-8 -*-
"""个人规范库迁移嵌入模型；默认只列出，--apply 只重建已有分块的向量，不重新识别 PDF。"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from retrieval import config  # noqa: E402
from retrieval.personal import index  # noqa: E402


def pending(root):
    """只遍历用户 / 文件两级，保留同模型文件与未加工文件。"""
    for path in sorted(Path(root).glob("*/*/build/data/chunks.json")):
        data = path.parent
        mp = data / "child_vectors.meta.json"
        if not mp.exists():
            continue
        meta = json.loads(mp.read_text(encoding="utf-8"))
        chunks = json.loads(path.read_text(encoding="utf-8"))
        count = len(chunks["children"])
        if count and meta.get("model") != config.EMBED_MODEL:
            yield data.parent.parent, meta.get("model"), count


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="调用当前嵌入接口更新索引；不重新识别 PDF")
    args = ap.parse_args(argv)
    env = config.load_env()
    root = Path(os.environ.get("PERSONAL_LIB_DIR") or env.get("PERSONAL_LIB_DIR") or config.ROOT / "agent_data" / "user_library")
    todo = list(pending(root))
    print(f"待重建文件 {len(todo)} 份，预计嵌入条数 {sum(n for _, _, n in todo)}（缓存命中时实际调用更少），目标模型 {config.EMBED_MODEL}")
    failed = 0
    for work, model, count in todo:
        print(f"  {work.relative_to(root)}：{model} → {config.EMBED_MODEL}，{count} 条")
        if args.apply:
            try:
                stats = index.reindex(work)
                print(f"    已完成：计算 {stats['embedded']} 条，复用 {stats['reused']} 条")
            except Exception:
                # 接口异常可能回显凭证；不打印异常正文。
                print("    失败：请检查配置、连接或已加工文件；修复后重新运行 --apply", file=sys.stderr)
                failed += 1
    if not args.apply:
        print("仅列出；确认配置后使用 python scripts/personal_reindex.py --apply（会调用嵌入接口）。")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
