# -*- coding: utf-8 -*-
"""V0.8.2：只有卫生间口径且有洁具才解除外窗排除。"""
import copy
import unittest

import tests.unit  # noqa: F401
from agent import check_rules


class TestRuleWindowFixtures(unittest.TestCase):
    def setUp(self):
        self.room = {"id": "r1", "object_id": "room-1", "kind": "房间",
                     "name": None, "name_status": "推测", "category": "卫生间",
                     "area_m2": 3.5, "doors": [], "windows": 1,
                     "blocks": [], "labels": [], "shapes": []}
        self.view = {"rooms": [self.room], "doors": []}
        self.conditions = check_rules.generate_conditions(self.view, self.room, neighbors={})

    def match(self, category="卫生间", **kwargs):
        return check_rules._match_room_against_rule(
            self.view, self.room, self.room,
            {"category": category, "conditions": self.conditions}, {},
            kwargs.get("uc", {}), kwargs.get("uobj", {}),
            kwargs.get("carried", {}), kwargs.get("excluded", set()))

    def test_each_fixture_allows_window(self):
        for block in ("MATONG01", "SHOWER", "BASIN"):
            with self.subTest(block=block):
                self.room["blocks"] = [[block, 400, 700]]
                self.assertEqual(self.match(), ("matched", None))

    def test_no_fixture_keeps_window_reason(self):
        for blocks in ([], [["洗衣机", 600, 600]]):
            self.room["blocks"] = blocks
            self.assertEqual(self.match(), ("not_applied", "有外窗，不符合口径条件，仍为需核对"))

    def test_other_categories_keep_exclusions(self):
        for category in set(check_rules.ALLOWED_CATEGORIES) - {"卫生间"}:
            with self.subTest(category=category):
                self.room["blocks"] = []
                self.assertEqual(self.match(category), ("not_applied", "有外窗，不符合口径条件，仍为需核对"))
                self.room["blocks"] = [["BASIN", 400, 700]]
                self.assertEqual(self.match(category), ("not_applied", "房间内有洗面器，不符合口径条件，仍按原判定"))
        for category, block in (("厨房", "STOVE"), ("卧室", "BED")):
            self.room["blocks"] = [[block, 1800, 2000]]
            self.assertEqual(self.match(category), ("not_applied", "有外窗，不符合口径条件，仍为需核对"))

    def test_other_hard_exclusions_keep_priority(self):
        self.room["blocks"] = [["MATONG01", 400, 700]]
        base = copy.deepcopy(self.room)
        for patch, expected in (
            ({"area_m2": 4.01}, ("not_applied", "面积 4.01 m² 超出上限 4.0 m²，不符合口径条件")),
            ({"boundary_edit": {"kind": "adjust"}}, ("not_applied", "已修改边界，不套用口径")),
            ({"object_id": "room-1-s1"}, ("not_applied", "已修改边界，不套用口径")),
            ({"name_status": "确定"}, ("skip", None)),
        ):
            with self.subTest(patch=patch):
                self.room.clear()
                self.room.update(base, **patch)
                self.assertEqual(self.match(), expected)
        self.room.clear()
        self.room.update(base)
        for kwargs in ({"uc": {"room-1": {}}}, {"carried": {"room-1": {}}},
                       {"uobj": {"room-1": {"category": "卫生间"}}}):
            self.assertEqual(self.match(**kwargs), ("not_applied", "你已逐个确认，优先按你的确认"))
        self.assertEqual(self.match(excluded={"room-1"}), ("excluded", "你排除了这处"))

    def test_mixed_evidence_still_excludes_before_window(self):
        self.room["blocks"] = [["MATONG01", 400, 700], ["STOVE", 800, 450]]
        self.assertEqual(self.match(), ("not_applied", "房间内有灶台或水池，不符合口径条件，仍按原判定"))

    def test_name_doors_neighbors_still_required(self):
        self.room["blocks"] = [["BASIN", 400, 700]]
        self.room["name"] = "卫生间"
        self.assertEqual(self.match(), ("skip", None))
        self.room["name"] = None
        self.room["doors"] = ["d1"]
        self.view["doors"] = [{"id": "d1"}]
        self.assertEqual(self.match(), ("skip", None))
        self.room["doors"] = []
        self.conditions["adjacent_categories"] = ["厨房"]
        self.assertEqual(self.match(), ("skip", None))
