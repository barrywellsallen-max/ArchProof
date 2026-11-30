# -*- coding: utf-8 -*-
"""V0.8.1：一致佐证放行、矛盾佐证与其他硬排除保留。"""
import copy
import unittest

import tests.unit  # noqa: F401
from agent import check_rules


class TestRuleEvidenceConsistent(unittest.TestCase):
    def setUp(self):
        self.room = {
            "id": "r1", "object_id": "room-1", "kind": "房间",
            "name": None, "name_status": "推测", "category": "卫生间",
            "area_m2": 3.5, "doors": [], "windows": 0, "blocks": [],
            "labels": [], "shapes": [],
        }
        self.view = {"rooms": [self.room], "doors": []}
        self.conditions = check_rules.generate_conditions(self.view, self.room, neighbors={})

    def match(self, category, *, uc=None, uobj=None, carried=None, excluded=None):
        return check_rules._match_room_against_rule(
            self.view, self.room, self.room,
            {"category": category, "conditions": self.conditions}, {},
            uc or {}, uobj or {}, carried or {}, excluded or set(),
        )

    def test_bathroom_fixtures_match_but_shaft_keeps_reason(self):
        for block, fixture in (("MATONG01", "便器"), ("SHOWER", "洗浴器"), ("BASIN", "洗面器")):
            with self.subTest(fixture=fixture):
                self.room["blocks"] = [[block, 400, 700]]
                self.assertEqual(self.match("卫生间"), ("matched", None))
                self.assertEqual(self.match("设备/管井"), (
                    "not_applied", f"房间内有{fixture}，不符合口径条件，仍按原判定"))

    def test_kitchen_stove_sink_match_but_bed_excludes(self):
        for block in ("STOVE", "水池", "水槽", "洗菜盆"):
            with self.subTest(block=block):
                self.room["blocks"] = [[block, 800, 450]]
                self.assertEqual(self.match("厨房"), ("matched", None))
                self.assertEqual(self.match("卫生间"), (
                    "not_applied", "房间内有灶台或水池，不符合口径条件，仍按原判定"))
        self.room["blocks"] = [["双人床", 1800, 2000]]
        self.assertEqual(self.match("厨房"), (
            "not_applied", "房间内有床，不符合口径条件，仍按原判定"))

    def test_bedroom_bed_matches_but_other_evidence_excludes(self):
        self.room["blocks"] = [["BED", 1800, 2000]]
        self.assertEqual(self.match("卧室"), ("matched", None))
        for block in ("MATONG01", "BASIN", "SHOWER", "STOVE", "SINK"):
            with self.subTest(block=block):
                self.room["blocks"] = [[block, 400, 700]]
                self.assertEqual(self.match("卧室")[0], "not_applied")

    def test_mixed_evidence_still_excludes(self):
        for category, blocks in (
            ("卫生间", [["MATONG01", 400, 700], ["STOVE", 800, 450]]),
            ("卫生间", [["BASIN", 400, 700], ["BED", 1800, 2000]]),
            ("厨房", [["STOVE", 800, 450], ["MATONG01", 400, 700]]),
            ("卧室", [["BED", 1800, 2000], ["SINK", 800, 450]]),
        ):
            with self.subTest(category=category, blocks=blocks):
                self.room["blocks"] = blocks
                self.assertEqual(self.match(category)[0], "not_applied")

    def test_other_categories_keep_all_evidence_exclusions(self):
        for category in check_rules.ALLOWED_CATEGORIES:
            if category in ("卫生间", "厨房", "卧室"):
                continue
            for block in ("MATONG01", "STOVE", "BED"):
                with self.subTest(category=category, block=block):
                    self.room["blocks"] = [[block, 1800, 2000]]
                    self.assertEqual(self.match(category)[0], "not_applied")

    def test_bathroom_keeps_other_hard_exclusions(self):
        self.room["blocks"] = [["MATONG01", 400, 700]]
        base = copy.deepcopy(self.room)
        for patch, expected in (
            ({"windows": 1}, ("matched", None)),
            ({"area_m2": 4.01}, ("not_applied", "面积 4.01 m² 超出上限 4.0 m²，不符合口径条件")),
            ({"boundary_edit": {"kind": "adjust"}}, ("not_applied", "已修改边界，不套用口径")),
            ({"object_id": "room-1-s1"}, ("not_applied", "已修改边界，不套用口径")),
            ({"name_status": "确定"}, ("skip", None)),
        ):
            with self.subTest(patch=patch):
                self.room.clear()
                self.room.update(base, **patch)
                self.assertEqual(self.match("卫生间"), expected)
        self.room.clear()
        self.room.update(base)
        confirmed = ("not_applied", "你已逐个确认，优先按你的确认")
        self.assertEqual(self.match("卫生间", uc={"room-1": {}}), confirmed)
        self.assertEqual(self.match("卫生间", carried={"room-1": {}}), confirmed)
        self.assertEqual(self.match("卫生间", uobj={"room-1": {"category": "卫生间"}}), confirmed)
        self.assertEqual(self.match("卫生间", excluded={"room-1"}), ("excluded", "你排除了这处"))

    def test_bathroom_keeps_name_door_and_neighbor_conditions(self):
        self.room["blocks"] = [["MATONG01", 400, 700]]
        self.room["name"] = "卫生间"
        self.assertEqual(self.match("卫生间"), ("skip", None))
        self.room["name"] = None
        self.room["doors"] = ["d1"]
        self.view["doors"] = [{"id": "d1"}]
        self.assertEqual(self.match("卫生间"), ("skip", None))
        self.room["doors"] = []
        self.conditions["adjacent_categories"] = ["厨房"]
        self.assertEqual(self.match("卫生间"), ("skip", None))

    def test_existing_non_block_detectors_remain_effective(self):
        for category, label in (("卫生间", "坐便"), ("厨房", "水池"), ("卧室", "2000x1800")):
            with self.subTest(category=category):
                self.room["labels"] = [label]
                self.assertEqual(self.match(category), ("matched", None))
                self.assertEqual(self.match("设备/管井")[0], "not_applied")
