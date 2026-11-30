"""由公开虚构清单创建仅供后台 e2e 启动的空索引，不调用模型。"""
import json
from pathlib import Path
import sys
import tempfile

import numpy as np


def prepare(catalog_path):
    root = Path(tempfile.mkdtemp(prefix='public-e2e-library-'))
    library = root / '规范库'
    data = root / 'build/data'
    library.mkdir()
    data.mkdir(parents=True)
    (library / '规范清单.json').write_bytes(Path(catalog_path).read_bytes())
    (library / '替代对照表.json').write_text('[]', encoding='utf-8')
    (root / 'build/原文校对库_合并.txt').write_text('', encoding='utf-8')
    (data / 'chunks.json').write_text('{"parents": [], "children": []}', encoding='utf-8')
    (data / 'source_records.json').write_text('{}', encoding='utf-8')
    (data / 'child_vectors.meta.json').write_text(json.dumps({'model': 'text-embedding-v4', 'count': 0}), encoding='utf-8')
    np.save(data / 'child_vectors.npy', np.zeros((0, 1024), dtype=np.float32))
    return root


if __name__ == '__main__':
    print(prepare(sys.argv[1]))
