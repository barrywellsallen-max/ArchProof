"""生成说明与入库说明保持一致。"""
from pathlib import Path
import unittest
import tempfile
from retrieval.regbuild import recipe
from retrieval.regbuild.guide import GENERATION_GUIDE


class TestPublicGuide(unittest.TestCase):
    def test_generation_section_matches(self):
        root = Path(__file__).resolve().parents[2]
        text = (root / 'regulations/README.md').read_text(encoding='utf-8')
        self.assertEqual(text.split('## 5. 生成命令\n\n', 1)[1].strip(), GENERATION_GUIDE.strip())
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / 'catalog'
            lib.mkdir()
            (lib / '规范清单.json').write_bytes((root / 'regulations/规范清单.json').read_bytes())
            generated = recipe.write_readme(lib, Path(tmp) / 'out').read_text(encoding='utf-8')
            self.assertEqual(generated.split('## 5. 生成命令\n\n', 1)[1],
                             text.split('## 5. 生成命令\n\n', 1)[1])
