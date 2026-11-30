"""公开前修订：生效清单与维护者 PDF 目录。"""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from retrieval import config, library
from retrieval.personal import meta
from retrieval.v2tools import ocr


class TestPublicPresync(unittest.TestCase):
    def test_relation_uses_active_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / '规范库'
            lib.mkdir()
            catalog = [{'规范编号': 'GB 12345-2026', '规范名称': '合成规范',
                        '记录ID前缀': 'TEST', '状态': '现行', '是否参与问答检索': True,
                        '本地已生成': False}]
            (lib / '规范清单.json').write_text(json.dumps(catalog), encoding='utf-8')
            original = Path.read_text

            def read(path, *args, **kwargs):
                if path == lib / '替代对照表.json':
                    return '[]'  # 关系比对不依赖原文或替代条文。
                return original(path, *args, **kwargs)

            with mock.patch.dict(os.environ, {'REGULATION_DIR': tmp}), \
                    mock.patch.object(library, '_lib', None), \
                    mock.patch.object(library, 'LIB_DIR', config.resolve_regulation_dir() / '规范库'), \
                    mock.patch.object(config, 'SOURCE_TXT', mock.Mock(read_text=lambda **kw: '')), \
                    mock.patch.object(Path, 'read_text', read):
                self.assertEqual(meta.relation('GB 12345-2026')['kind'], 'duplicate')
                self.assertEqual(meta.relation('GB 50016-2014')['kind'], 'none')

    def test_explicit_catalog_is_preserved(self):
        with mock.patch.object(library, 'official_library', side_effect=AssertionError('不应加载默认库')):
            self.assertEqual(meta.relation('GB 12345-2026', [])['kind'], 'none')

    def test_missing_pdf_directory_is_lazy(self):
        path = ocr._MissingPdfDir('未设置PDF目录') / '合成.pdf'
        with self.assertRaisesRegex(RuntimeError, 'V2_PDF_DIR'):
            os.fspath(path)
