"""第二轮人工验收：真实接口保存名称、多对象错误与资格字段。"""
import copy
import json
import unittest
from unittest import mock
from tests.unit import test_stage4_check_rules as rooms_tests, test_door_check_rules as doors_tests
from agent import check_rules
_analysis_multi = rooms_tests._analysis_multi
_door_analysis = doors_tests._door_analysis


class TestAcceptanceRooms(unittest.TestCase):
    setUp = rooms_tests.TestStage4CheckRules.setUp
    _upload = rooms_tests.TestStage4CheckRules._upload
    def test_name_saved_and_propagated(self):
        d = self._upload(lambda _: _analysis_multi())
        tid = d['task_id']
        r = self.c.post(f'/api/drawing/check/{tid}/confirm', json={
            'rooms': [], 'doors': [], 'rules': [{'object_id': 'room-0-src', 'category': '设备/管井', 'name': '设备'}]})
        self.assertEqual(r.status_code, 200, r.text)
        rule = r.json()['saved_rules'][0]
        self.assertEqual(rule['name'], '设备')
        self.assertEqual(rule['conditions']['name'], {'type': 'no_name'})
        layout = self.c.get(f'/api/drawing/check/{tid}/layout').json()
        names = [x['name'] for x in layout['rooms'] if x.get('check_rule')]
        self.assertTrue(names)
        self.assertTrue(all(x == '设备' for x in names), names)
        # 以会产生 R8 问题的卧室口径检查问题清单的显示链路。
        d2 = self._upload(lambda _: _analysis_multi(), tag=b'named-issue')
        result = self.c.post(f"/api/drawing/check/{d2['task_id']}/confirm", json={
            'rooms': [], 'doors': [], 'rules': [{'object_id': 'room-0-src', 'category': '卧室', 'name': '客房'}]}).json()['result']
        items = [it for r in result['rules'] for it in r['items'] if it.get('object_id') == 'room-0-src']
        self.assertTrue(items)
        self.assertTrue(any('客房' in it['item'] for it in items), items)

    def test_no_name_and_empty_name_identical(self):
        d = self._upload(lambda _: _analysis_multi())
        tid = d['task_id']; a = _analysis_multi()
        entry = {'object_id': 'room-0-src', 'category': '设备/管井'}
        with mock.patch.object(check_rules.time, 'time', return_value=123), mock.patch.object(check_rules.uuid, 'uuid4') as uid:
            uid.return_value.hex = 'fixed'
            first = check_rules.validate_and_prepare_confirm_rules(tid, self.uid, [entry], a, a, {})
            second = check_rules.validate_and_prepare_confirm_rules(tid, self.uid, [{**entry, 'name': ''}], a, a, {})
        self.assertEqual(json.dumps(first, ensure_ascii=False), json.dumps(second, ensure_ascii=False))


class TestAcceptanceDoors(unittest.TestCase):
    setUp = doors_tests.TestDoorCheckRules.setUp
    _upload = doors_tests.TestDoorCheckRules._upload
    def test_layout_and_preflight_same_and_multiple_errors(self):
        a = _door_analysis()
        # 低的门侧并不推翻高可信度房间，重现旧 layout 与前置校验差异。
        for pv in a['plan']['views']:
            for d in pv['doors']:
                if d['id'] == 'd-u1-sure':
                    d['sides'][0]['confidence'] = '低'
        task = self._upload(lambda _: copy.deepcopy(a))
        tid = task['task_id']
        layout = self.c.get(f'/api/drawing/check/{tid}/layout').json()
        doors = {x['object_id']: x for x in layout['doors']}
        self.assertFalse(doors['d-u1-sure']['check_rule_eligible'])
        self.assertTrue(doors['d-u1-out']['check_rule_eligible'])
        r = self.c.post(f'/api/drawing/check/{tid}/confirm', json={
            'rooms': [{'object_id': 'room-u1-bed', 'category': '卧室', 'name': '主卧'}], 'doors': [{'object_id': 'd-u1-sure', 'sides': ['room-u1-bed', '室外']}],
            'rules': [{'kind': 'door', 'object_id': 'd-u1-sure'}, {'object_id': 'room-u1-bed', 'category': '设备/管井'}]})
        self.assertEqual(r.status_code, 422, r.text)
        errors = r.json()['errors']
        self.assertEqual({x['object_id'] for x in errors}, {'d-u1-sure', 'room-u1-bed'})
        self.assertTrue(all(x['view_id'] and x['message'] for x in errors))
        self.assertTrue(all(x['label'] and x['object_id'] not in x['label'] for x in errors))
        self.assertIn('U01 · 主卧 ↔ 室外 的门', next(x['label'] for x in errors if x['kind'] == 'door'))
        self.assertTrue(next(x['label'] for x in errors if x['kind'] == 'room').endswith('U01 · 主卧'))
