# -*- coding: utf-8 -*-
"""生成检索数据：父子块、原文记录索引、子块向量缓存。

用法（项目根目录）：.venv\\Scripts\\python -m retrieval.build_index [--force]
向量缓存按子块内容哈希判断是否需要重算；知识库不变时不会重复调用嵌入接口。
"""
import argparse
import hashlib
import json
import sys

import numpy as np

from . import clients, config, kb


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="忽略缓存，重新计算全部向量")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    chunks, records = kb.build_all()
    children = chunks["children"]
    print(f"父块 {len(chunks['parents'])} 个，子块 {len(children)} 个，原文记录 {len(records)} 条")

    digest = hashlib.sha256("\n\x00".join(c["content"] for c in children).encode("utf-8")).hexdigest()
    if not a.force and config.VECTORS_META.exists() and config.VECTORS_NPY.exists():
        meta = json.loads(config.VECTORS_META.read_text(encoding="utf-8"))
        if meta.get("sha256") == digest and meta.get("model") == config.EMBED_MODEL:
            print("向量缓存有效，跳过嵌入")
            return

    vecs = []
    texts = [c["content"] for c in children]
    for i in range(0, len(texts), 100):
        vecs.extend(clients.embed(texts[i:i + 100]))
        print(f"  已嵌入 {len(vecs)}/{len(texts)}")
    arr = np.asarray(vecs, dtype=np.float32)
    np.save(config.VECTORS_NPY, arr)
    config.VECTORS_META.write_text(json.dumps(
        {"model": config.EMBED_MODEL, "count": len(children), "dim": arr.shape[1], "sha256": digest},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"向量已缓存：{arr.shape}")


if __name__ == "__main__":
    main()
