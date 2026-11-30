"""正式开发集的数据边界回归，不调用模型。"""
import json
import unittest
from pathlib import Path


class DevsetV22Test(unittest.TestCase):
    def test_final_questions_and_routes(self):
        base = Path(__file__).resolve().parents[1] / 'devset'
        old_path = base / 'devset_v2.1.1.json'
        old = json.loads(old_path.read_text(encoding='utf-8')) if old_path.is_file() else None
        final = json.loads((base / 'devset_v2.2.json').read_text(encoding='utf-8'))
        questions = final['questions']
        self.assertEqual(len(questions), 118)
        if old is not None:
            self.assertEqual(questions[:94], old['questions'])
        self.assertEqual(len({q['id'] for q in questions}), 118)
        for number, question in enumerate(questions[94:104], 1):
            self.assertEqual(question['id'], f'S{number:02}')
            self.assertEqual(set(question['expect_routes']), {'DECOMPOSE', 'DIRECT_RETRIEVAL'})
