"""V0.12 增删房间，确定性几何与接口契约，不调用模型。"""
import copy
import io
import unittest
from unittest.mock import patch

from drawing.plan import boundary as B
from drawing.plan.integrate import apply_plan_overrides
from drawing.rules.corrections import validate_confirm, confirm_to_overrides, has_polygons, CorrectionError
from drawing.rules.r_rooms import edit_note, run_r8
from drawing.rules.common import Premise
from tests.unit.test_stage3_boundary import _two_room_view, _sq


class AddDeleteRooms(unittest.TestCase):
    def setUp(self):
        self.v = _two_room_view(False)
        self.v['wall_segs'] = []
        self.v['box'] = [-1000, -1000, 12000, 10000]
        self.a = {'plan': {'status': '完成', 'views': [self.v]}}

    def add(self, outline=None, **kw):
        return {'view_id': 'view-1', 'outline': outline or _sq(0, 0, 2000, 4000), 'category': '卧室', **kw}

    def apply(self, pg, **payload):
        c = validate_confirm({'polygons': pg, **payload}, self.a)
        ov = confirm_to_overrides(self.a, c)
        self.assertTrue(has_polygons(c))
        self.assertEqual(B.preflight(self.a, ov), [])
        v = copy.deepcopy(self.v)
        errors, _ = B.apply_edits(v, ov['views']['1']['polygons'])
        self.assertEqual(errors, [])
        return v, c

    def error(self, pg, code):
        with self.assertRaises(B.BoundaryError) as cm:
            validate_confirm({'polygons': pg}, self.a)
        self.assertIn(code, [e['code'] for e in cm.exception.errors])

    def test_partial_clip_preserves_confidence(self):
        self.v['rooms'][0]['confidence'] = '中'
        v, _ = self.apply({'add': [self.add()]})
        r = v['rooms'][0]
        self.assertEqual((r['area_m2'], r['confidence'], r['category']), (8, '中', '卧室'))
        self.assertEqual(r['boundary_edit']['by'], ['view-1-a1'])
        self.assertIn('扣除你新增的房间后 8.00', edit_note(r))

    def test_covered(self):
        v, _ = self.apply({'add': [self.add(_sq(0, 0, 3900, 4000))]})
        self.assertEqual(v['deleted_rooms'][0]['reason'], 'covered')
        self.assertNotIn('room-a', [r['object_id'] for r in v['rooms']])

    def test_clip_split(self):
        self.error({'add': [self.add(_sq(1500, 0, 1000, 4000))]}, 'clip_split')

    def test_clip_one_large_piece(self):
        v, _ = self.apply({'add': [self.add(_sq(100, 0, 1000, 4000))]})
        self.assertEqual(v['rooms'][0]['area_m2'], 11.6)

    def test_hole_rejected(self):
        self.error({'add': [self.add(_sq(1000, 1000, 1500, 1500))]}, 'invalid_polygon')

    def test_add_too_small(self):
        self.error({'add': [self.add(_sq(0, 0, 500, 500))]}, 'too_small')

    def test_self_intersection(self):
        self.error({'add': [self.add([[0, 0], [4000, 4000], [4000, 0], [0, 4000]])]}, 'invalid_polygon')

    def test_outside_view(self):
        self.error({'add': [self.add(_sq(20000, 0, 2000, 2000))]}, 'outside_view')

    def test_unknown_view(self):
        self.error({'add': [self.add(view_id='view-999')]}, 'outside_view')

    def test_missing_category(self):
        self.error({'add': [self.add(category=None)]}, 'add_category')

    def test_add_overlap(self):
        self.error({'add': [self.add(), self.add()]}, 'overlap')

    def test_adjust_overlap(self):
        self.error({'add': [self.add()], 'adjust': [{'object_id': 'room-a', 'outline': self.v['rooms'][0]['outline']}]}, 'overlap')

    def test_delete(self):
        self.v['doors'] = _two_room_view()['doors']
        v, _ = self.apply({'delete': [{'object_id': 'room-a'}]})
        self.assertEqual(v['doors'][0]['sides'][0]['room'], None)
        self.assertEqual(v['doors'][0]['sides'][0]['confidence'], '低')
        self.assertEqual(v['deleted_rooms'][0]['reason'], 'deleted')

    def test_delete_unknown(self):
        self.error({'delete': [{'object_id': 'no-room'}]}, 'unknown_room')

    def test_delete_duplicate(self):
        self.error({'delete': [{'object_id': 'room-a'}, {'object_id': 'room-a'}]}, 'duplicate')

    def test_delete_not_confirmable(self):
        with self.assertRaises(CorrectionError):
            self.apply({'delete': [{'object_id': 'room-a'}]}, rooms=[{'object_id': 'room-a'}])

    def test_new_room_reference(self):
        v, c = self.apply({'add': [self.add(name='名字不判定')]}, rooms=[{'object_id': 'view-1-a1', 'category': '卧室'}])
        self.assertIn('view-1-a1', c['rooms'])
        r = v['rooms'][-1]
        self.assertEqual(r['boundary_edit']['kind'], 'add')
        self.assertIn('依据你新增的房间', edit_note(r))

    def test_door_new_room(self):
        self.v['doors'] = _two_room_view()['doors']
        v, _ = self.apply({'add': [self.add(_sq(2000, 0, 2000, 4000))]}, doors=[{'object_id': 'door-ab', 'sides': ['view-1-a1', 'room-b']}])
        self.assertEqual(v['doors'][0]['sides'][0]['room'], 'view-1-a1')

    def test_clipped_lost_door(self):
        self.v['doors'] = _two_room_view()['doors']
        # 原门点落在被丢弃的小碎块，而不是新房间或保留部分。
        self.v['doors'][0]['side_pts'][0] = [50, 2000]
        self.error({'add': [self.add(_sq(100, 0, 1000, 4000))]}, 'lost_door')

    def test_no_edit_is_identical(self):
        v = copy.deepcopy(self.v)
        self.assertEqual(B.apply_edits(v, {}), ([], {}))
        self.assertEqual(v, self.v)
        self.assertNotIn('polygons', validate_confirm({}, self.a))

    def test_export_deleted_section(self):
        from drawing.revise.export import to_xlsx, list_pdf
        from openpyxl import load_workbook
        v, _ = self.apply({'delete': [{'object_id': 'room-a'}]})
        meta = {'deleted_rooms': v['deleted_rooms']}
        wb = load_workbook(io.BytesIO(to_xlsx([], meta)))
        self.assertEqual(wb['你删除的房间'].cell(2, 5).value, '你删除的')
        import pymupdf
        doc = pymupdf.open(stream=list_pdf([], meta), filetype='pdf')
        self.assertIn('你删除的房间', ''.join(p.get_text() for p in doc))

    def test_rebuild_group_and_new_basis(self):
        from drawing.rules import run_rules
        c = validate_confirm({'polygons': {'add': [self.add()], 'delete': [{'object_id': 'room-b'}]}}, self.a)
        a = copy.deepcopy(self.a)
        apply_plan_overrides(a['plan'], [], confirm_to_overrides(self.a, c))
        self.assertNotIn('boundary_errors', a['plan'])
        self.assertNotIn('room-b', [r['object_id'] for r in a['plan']['views'][0]['rooms']])
        r8 = next(r for r in run_rules(a, Premise())['rules'] if r['id'] == 'R8')
        new = next(i for i in r8['items'] if i.get('object_id') == 'view-1-a1')
        self.assertEqual(new['user_basis'], '新增的房间')
        self.assertIn('附近没有墙线', new['finding'])

    def test_added_snap(self):
        from tests.unit.test_stage3_boundary import _wall_lines
        self.v['wall_segs'] = _wall_lines()
        v, _ = self.apply({'delete': [{'object_id': 'room-a'}], 'add': [self.add(_sq(0, 0, 4100, 4000))]})
        self.assertEqual(v['rooms'][-1]['area_m2'], 16)

    def test_delete_door_reference_forbidden(self):
        self.v['doors'] = _two_room_view()['doors']
        with self.assertRaises(CorrectionError):
            self.apply({'delete': [{'object_id': 'room-a'}]}, doors=[{'object_id': 'door-ab', 'sides': ['room-a', 'room-b']}])

    def test_deleted_side_can_be_confirmed_to_added_room(self):
        self.v['doors'] = _two_room_view()['doors']
        c = validate_confirm({'polygons': {'delete': [{'object_id': 'room-a'}], 'add': [self.add(_sq(0, 0, 4000, 4000))]},
                              'doors': [{'object_id': 'door-ab', 'sides': ['view-1-a1', 'room-b']}]}, self.a)
        a = copy.deepcopy(self.a)
        apply_plan_overrides(a['plan'], [], confirm_to_overrides(self.a, c))
        door = a['plan']['views'][0]['doors'][0]
        self.assertTrue(door['user_sides_confirmed'])
        self.assertEqual(door['sides'][0]['room'], 'view-1-a1')
        self.assertEqual(door['sides'][0]['confidence'], '高')

    def test_added_name_cannot_change_egress_category(self):
        from drawing.plan.integrate import EGRESS_CAT_MAP
        c = validate_confirm({'polygons': {'delete': [{'object_id': 'room-a'}],
                                          'add': [self.add(_sq(0, 0, 4000, 4000), category='楼梯间', name='合用前室')]}}, self.a)
        a = copy.deepcopy(self.a)
        apply_plan_overrides(a['plan'], [], confirm_to_overrides(self.a, c))
        r = next(r for r in a['plan']['views'][0]['rooms'] if r['object_id'] == 'view-1-a1')
        self.assertEqual(r['egress_category'], EGRESS_CAT_MAP['楼梯间'])
        self.assertEqual(r['name'], '合用前室')

    def test_deleted_side_caps_door_rule_even_if_wide(self):
        from drawing.rules.r_doors import run_r4
        from drawing.plan.integrate import _door_ignorable, _unit_cfg
        self.v['doors'] = _two_room_view()['doors']
        c = validate_confirm({'polygons': {'delete': [{'object_id': 'room-a'}]}}, self.a)
        a = copy.deepcopy(self.a)
        apply_plan_overrides(a['plan'], [], confirm_to_overrides(self.a, c))
        a['doors'] = {'doors': [{'object_id': 'door-ab', 'width_mm': 2000, 'kind': '单扇平开', 'location': {}}]}
        r = run_r4(a, Premise())
        self.assertEqual(r['items'][0]['status'], '需核对')
        self.assertIn('删除的房间', r['items'][0]['finding'])
        door = a['plan']['views'][0]['doors'][0]
        self.assertIsNone(_door_ignorable(door, {'name': '储物间', 'area_m2': 1}, _unit_cfg()))

    def test_deleted_room_has_no_check_or_my_rule(self):
        from drawing.rules.my_rules import execute, validate
        from tests.unit.test_my_rules import draft
        c = validate_confirm({'polygons': {'delete': [{'object_id': 'room-a'}]}}, self.a)
        a = copy.deepcopy(self.a)
        apply_plan_overrides(a['plan'], [], confirm_to_overrides(self.a, c))
        a['user'] = {'check_rules': {'room-a': {'category': '卧室', 'rule_id': 7}}}
        official = run_r8(a, Premise())
        custom = execute({**validate(draft())['rule'], 'rule_id': 1}, a, Premise())
        self.assertNotIn('room-a', [it.get('object_id') for it in official['items']])
        self.assertNotIn('room-a', [it.get('object_id') for it in custom['items']])

    def test_carry_delete(self):
        from agent import drawing_api as api
        with patch.object(api, '_analysis_for', return_value=(self.a, None)):
            pg, dropped, _, _ = api._carry_boundary_edits('parent', 1, {'delete': [{'object_id': 'room-a'}]}, self.a, 0, 0, set())
        self.assertEqual(dropped, [])
        self.assertEqual(pg['delete'][0]['object_id'], 'room-a')

    def test_carry_delete_unmatched(self):
        from agent import drawing_api as api
        cur = copy.deepcopy(self.a)
        cur['plan']['views'][0]['rooms'] = []
        with patch.object(api, '_analysis_for', return_value=(self.a, None)):
            pg, dropped, _, _ = api._carry_boundary_edits('parent', 1, {'delete': [{'object_id': 'room-a'}]}, cur, 0, 0, set())
        self.assertFalse(pg)
        self.assertEqual(dropped[0]['kind'], 'delete')

    def test_carry_add_recognized(self):
        from agent import drawing_api as api
        pg = {'add': [self.add()]}
        previous, _ = self.apply(pg)
        cur = copy.deepcopy(self.a)
        # 即使大房间还在，新识别出的独立房间也必须拦截沿用。
        new_room = copy.deepcopy(previous['rooms'][-1])
        new_room.update(id='room-new', object_id='room-new', name='新识别卧室')
        cur['plan']['views'][0]['rooms'].append(new_room)
        with patch.object(api, '_analysis_for', return_value=(self.a, None)):
            carried, dropped, _, _ = api._carry_boundary_edits(
                'parent', 1, pg, cur, 0, 0, set(), {'plan': {'views': [previous]}})
        self.assertFalse(carried)
        self.assertEqual(dropped[0]['reason'], '这一版已识别出这里的房间「新识别卧室」')

    def test_carry_add_empty(self):
        from agent import drawing_api as api
        self.v['rooms'] = []
        previous, cfm = self.apply({'add': [self.add()]})
        with patch.object(api, '_analysis_for', return_value=(self.a, None)):
            pg, dropped, mapping, _ = api._carry_boundary_edits(
                'parent', 1, cfm['polygons'], self.a, 0, 0, set(), {'plan': {'views': [previous]}})
        self.assertEqual(dropped, [])
        self.assertEqual(pg['add'][0]['carried_from'], 1)
        self.assertEqual(mapping['view-1-a1'], 'view-1-a1')

    def check_carry_add_cut(self, adds):
        from agent import drawing_api as api
        previous, cfm = self.apply({'add': adds})
        cur = copy.deepcopy(self.a)
        # 对应位置相同但房间编号已变化，须按原识别几何对应。
        cur['plan']['views'][0]['rooms'][0].update(id='room-a2', object_id='room-a2')
        with patch.object(api, '_analysis_for', return_value=(self.a, None)):
            pg, dropped, mapping, _ = api._carry_boundary_edits(
                'parent', 1, cfm['polygons'], cur, 0, 0, set(), {'plan': {'views': [previous]}})
        self.assertEqual(dropped, [])
        self.assertEqual(len(pg['add']), len(adds))
        self.assertEqual(mapping, {f'view-1-a{k}': f'view-1-a{k}' for k in range(1, len(adds) + 1)})
        rebuilt = api._apply_polygons_preview(cur, pg)
        self.assertIsNotNone(rebuilt)
        return previous, rebuilt['plan']['views'][0]

    def test_carry_add_same_room_keeps_clip_area(self):
        previous, rebuilt = self.check_carry_add_cut([self.add()])
        old_area = previous['rooms'][0]['area_m2']
        self.assertAlmostEqual(rebuilt['rooms'][0]['area_m2'], old_area, delta=max(0.10, 0.02 * old_area))
        self.assertEqual(rebuilt['rooms'][0]['boundary_edit']['by'], ['view-1-a1'])

    def test_carry_add_same_room_keeps_coverage(self):
        previous, rebuilt = self.check_carry_add_cut([self.add(_sq(0, 0, 3900, 4000))])
        self.assertEqual(previous['deleted_rooms'][0]['reason'], 'covered')
        self.assertEqual(rebuilt['deleted_rooms'][0]['object_id'], 'room-a2')
        self.assertEqual(rebuilt['deleted_rooms'][0]['by'], ['view-1-a1'])

    def test_carry_add_joint_cut_valid_only_together(self):
        middle = self.add(_sq(1500, 0, 1000, 4000))
        self.error({'add': [middle]}, 'clip_split')
        previous, rebuilt = self.check_carry_add_cut([middle, self.add(_sq(0, 0, 1500, 4000))])
        self.assertEqual(rebuilt['rooms'][0]['area_m2'], previous['rooms'][0]['area_m2'])
        self.assertEqual(rebuilt['rooms'][0]['boundary_edit']['by'], ['view-1-a1', 'view-1-a2'])


class AddDeleteAPI(unittest.TestCase):
    def test_confirm_layout_and_result(self):
        import json
        from pathlib import Path
        from agent import drawing_api as api
        from drawing.worker import judge
        from tests.unit.test_stage3_boundary import TestPreflightAndAPI, _two_room_analysis
        helper = TestPreflightAndAPI()
        helper.setUp()
        d = helper._upload(lambda _: _two_room_analysis(), tag=b'add-delete')
        tid = d['task_id']

        def rebuild(dwg_path, premise, overrides, merged, out_path, analysis_out_path, timeout, plan_ai=False):
            a = _two_room_analysis()
            apply_plan_overrides(a['plan'], [], overrides)
            self.assertNotIn('boundary_errors', a['plan'])
            Path(analysis_out_path).write_text(json.dumps(a), encoding='utf-8')
            res, _ = judge(json.dumps(a), premise, merged)
            return {'ok': True, 'result': res}

        pg = {'add': [{'view_id': 'view-0', 'outline': _sq(2000, 0, 2000, 4000), 'category': '卧室'}], 'delete': [{'object_id': 'room-b'}]}
        with patch.object(api, 'run_rebuild_in_child', side_effect=rebuild):
            r = helper.c.post(f'/api/drawing/check/{tid}/confirm', json={'polygons': pg})
        self.assertEqual(r.status_code, 200, r.text)
        lay = helper.c.get(f'/api/drawing/check/{tid}/layout').json()
        self.assertEqual(lay['boundary_edits']['add'], pg['add'])
        self.assertEqual(lay['deleted_rooms'][0]['object_id'], 'room-b')
        self.assertEqual(lay['origin_rooms'][0]['object_id'], 'room-b')
        by = {r['object_id']: r for r in lay['rooms']}
        self.assertEqual(by['view-0-a1']['state'], '你已确认')
        self.assertEqual(by['room-a']['boundary_edit']['kind'], 'clipped')
        self.assertIn('by', by['room-a']['boundary_edit'])
        detail = helper.c.get(f'/api/drawing/check/{tid}').json()
        self.assertEqual(detail['result']['deleted_rooms'], lay['deleted_rooms'])
        old = helper.c.get(f'/api/drawing/check/{tid}/layout?version=0').json()
        self.assertNotIn('deleted_rooms', old)
        self.assertEqual(len(old['rooms']), 2)
