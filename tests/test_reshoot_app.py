import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402


class ReshootWebTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        self.app = create_app(
            {"TESTING": True, "DATABASE_PATH": self.db_path, "SECRET_KEY": "test"}
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def post(self, url, data=None, follow_redirects=True):
        return self.client.post(url, data=data or {}, follow_redirects=follow_redirects)

    def api(self, prop_id=1):
        return json.loads(self.client.get(f"/api/reshoot/{prop_id}").data)

    def build_film(self, pairs):
        """Cup with one forced take per shot; pairs are (entry, exit)."""
        self.post("/props", {"name": "杯子", "states": "满, 半, 空"})
        for index, _ in enumerate(pairs, start=1):
            self.post("/shots", {"title": f"镜头 {index}"})
        for index, (entry, exit_state) in enumerate(pairs, start=1):
            self.post(
                f"/shots/{index}/takes",
                {
                    "label": f"T{index}",
                    "prop_1_present": "on",
                    "prop_1_entry": entry,
                    "prop_1_exit": exit_state,
                },
            )

    def setup_items(self, initial_a="满", initial_b="满"):
        self.post(
            "/reshoot/1/items",
            {
                "name_A": "实物 A",
                "name_B": "实物 B",
                "initial_A": initial_a,
                "initial_B": initial_b,
            },
        )

    def add_resets(self, rules):
        for from_state, to_state, minutes in rules:
            self.post(
                "/reshoot/1/resets",
                {"from_state": from_state, "to_state": to_state, "minutes": minutes},
            )

    def save_gaps(self, minutes):
        config = self.api()["config"]
        self.assertEqual(len(config["shots"]), len(minutes))
        data = {
            f"gap_{shot['id']}": value
            for shot, value in zip(config["shots"], minutes)
        }
        self.post("/reshoot/1/gap", data)

    def reorder(self, target_titles):
        """Move call-sheet shots up until they follow the target order."""
        for target_index, title in enumerate(target_titles):
            while True:
                config = self.api()["config"]
                titles = [shot["title"] for shot in config["shots"]]
                index = titles.index(title)
                if index <= target_index:
                    break
                shot_id = config["shots"][index]["id"]
                self.post(
                    f"/reshoot/1/shots/{shot_id}/move", data={"direction": "up"}
                )
        titles = [shot["title"] for shot in self.api()["config"]["shots"]]
        self.assertEqual(titles, list(target_titles))

    def test_import_uses_current_selection_and_reorder_keeps_reference(self):
        self.build_film([("满", "满"), ("满", "满"), ("满", "半")])
        self.setup_items()
        response = self.post("/reshoot/1/import")
        self.assertIn("已带入", response.data.decode())
        config = self.api()["config"]
        self.assertEqual(
            [(shot["title"], shot["take_label"], shot["entry"], shot["exit"])
             for shot in config["shots"]],
            [
                ("镜头 1", "T1", "满", "满"),
                ("镜头 2", "T2", "满", "满"),
                ("镜头 3", "T3", "满", "半"),
            ],
        )
        # Call-sheet order changes; each shot keeps its own reference take.
        self.reorder(["镜头 1", "镜头 3", "镜头 2"])
        config = self.api()["config"]
        self.assertEqual(
            [(shot["title"], shot["take_label"], shot["entry"], shot["exit"])
             for shot in config["shots"]],
            [
                ("镜头 1", "T1", "满", "满"),
                ("镜头 3", "T3", "满", "半"),
                ("镜头 2", "T2", "满", "满"),
            ],
        )
        # The cut order on the index page is untouched.
        report = json.loads(self.client.get("/api/analysis").data)
        self.assertEqual(
            [item["take_id"] for item in report["selection"]], [1, 2, 3]
        )

    def test_standby_item_is_prepared_early(self):
        # Cut: shot1 满->满, shot2 满->半, shot3 满->满. Call sheet after the
        # location-driven reorder: T1, T3, T2.
        # Items A=满, B=半. Shot 1 uses A (满->满), shot 2 also uses A
        # (满->半). Shot 3 needs 满 and only B can provide it; the gap right
        # before shot 3 is 0 minutes, so B must be reset 半->满 in the earlier
        # 4-minute gap (gap before shot 2). That is the standby item prepared
        # ahead of its use.
        self.build_film([("满", "满"), ("满", "满"), ("满", "半")])
        self.setup_items(initial_a="满", initial_b="半")
        self.add_resets([("半", "满", 4), ("满", "半", 4)])
        self.post("/reshoot/1/import")
        self.reorder(["镜头 1", "镜头 3", "镜头 2"])
        self.save_gaps([0, 4, 0])
        report = self.api()["report"]
        self.assertTrue(report["feasible"], report["reason"])
        self.assertEqual(report["total_minutes"], 4)
        steps = report["steps"]
        self.assertEqual(
            [step["take_label"] for step in steps], ["T1", "T3", "T2"]
        )
        self.assertEqual(steps[0]["item_key"], "A")
        self.assertEqual(steps[1]["item_key"], "A")
        self.assertEqual(steps[2]["item_key"], "B")
        self.assertEqual(steps[2]["item_state_at_start"], "满")
        # The reset of B sits in the gap before shot 2, one shot before B is
        # actually used, and the gap directly before shot 3 is empty.
        self.assertEqual(
            [(r["item_key"], r["from"], r["to"]) for r in steps[1]["gap"]["resets"]],
            [("B", "半", "满")],
        )
        self.assertEqual(steps[2]["gap"]["resets"], [])
        self.assertEqual(steps[2]["gap"]["minutes"], 0)
        html = self.client.get("/reshoot").data.decode()
        self.assertIn("最少总复位时间：4 分钟", html)

    def test_without_the_early_reset_the_standby_is_not_ready(self):
        # Same film, but zero everywhere: shot 3 (T2, needs 满) is the first
        # shot that cannot be scheduled.
        self.build_film([("满", "满"), ("满", "满"), ("满", "半")])
        self.setup_items(initial_a="满", initial_b="半")
        self.add_resets([("半", "满", 4), ("满", "半", 4)])
        self.post("/reshoot/1/import")
        self.reorder(["镜头 1", "镜头 3", "镜头 2"])
        self.save_gaps([0, 0, 0])
        report = self.api()["report"]
        self.assertFalse(report["feasible"])
        self.assertEqual(report["failing_index"], 3)
        self.assertIn("镜头 2", report["reason"])

    def test_two_items_share_one_gap(self):
        # Cut: 满->满, 满->半, 满->满. Call sheet T1, T3, T2. Both items
        # start 半, so both need 半->满 before shot 1 (needs an item at 满),
        # and both resets must fit in the one 8-minute prep gap: 4 + 4.
        self.build_film([("满", "满"), ("满", "满"), ("满", "半")])
        self.setup_items(initial_a="半", initial_b="半")
        self.add_resets([("半", "满", 4), ("满", "半", 4)])
        self.post("/reshoot/1/import")
        self.reorder(["镜头 1", "镜头 3", "镜头 2"])
        self.save_gaps([8, 0, 0])
        report = self.api()["report"]
        self.assertTrue(report["feasible"], report["reason"])
        self.assertEqual(report["total_minutes"], 8)
        first_gap = report["steps"][0]["gap"]
        self.assertEqual(first_gap["minutes"], 8)
        self.assertEqual(first_gap["used"], 8)
        self.assertEqual(
            [(r["item_key"], r["from"], r["to"]) for r in first_gap["resets"]],
            [("A", "半", "满"), ("B", "半", "满")],
        )
        self.assertEqual(report["steps"][0]["item_key"], "A")
        self.assertEqual(report["steps"][2]["item_key"], "B")

    def test_shared_gap_one_minute_short_reports_earliest_shot(self):
        # Same setup with 7 minutes in the shared gap: only one 4-minute
        # reset fits, so the standby item stays at 半 and shot 3 cannot start.
        self.build_film([("满", "满"), ("满", "满"), ("满", "半")])
        self.setup_items(initial_a="半", initial_b="半")
        self.add_resets([("半", "满", 4), ("满", "半", 4)])
        self.post("/reshoot/1/import")
        self.reorder(["镜头 1", "镜头 3", "镜头 2"])
        self.save_gaps([7, 0, 0])
        report = self.api()["report"]
        self.assertFalse(report["feasible"])
        self.assertEqual(report["failing_index"], 3)
        self.assertIn("镜头 2", report["reason"])
        html = self.client.get("/reshoot").data.decode()
        self.assertIn("最早排不到", html)
        self.assertIn("镜头 2", html)
        # The reachable state pairs are shown so the scheduler can see that
        # one item is still at 半.
        self.assertIn("实物 A=半", html)
        self.assertIn("实物 B=半", html)

    def test_gap_input_validation(self):
        self.build_film([("满", "半")])
        self.setup_items()
        self.post("/reshoot/1/import")
        config = self.api()["config"]
        shot_id = config["shots"][0]["id"]
        response = self.post(
            "/reshoot/1/gap", {"gap_" + str(shot_id): "-1"}, follow_redirects=True
        )
        self.assertIn("空档分钟数必须是非负整数", response.data.decode())
        self.assertEqual(self.api()["config"]["shots"][0]["gap"], 0)

    def test_missing_items_and_bad_rules_are_rejected(self):
        self.build_film([("满", "半")])
        self.post("/reshoot/1/import")
        self.assertIn(
            "补拍排单需要先登记两件同款实物",
            self.client.get("/reshoot").data.decode(),
        )
        response = self.post(
            "/reshoot/1/items",
            {"name_A": "A", "name_B": "B", "initial_A": "溢", "initial_B": "满"},
        )
        self.assertIn("初始状态必须是", response.data.decode())
        self.assertEqual(self.api()["config"]["physical_items"], [])
        response = self.post(
            "/reshoot/1/items",
            {"name_A": "同款", "name_B": "同款", "initial_A": "满", "initial_B": "满"},
        )
        self.assertIn("不能相同", response.data.decode())
        response = self.post(
            "/reshoot/1/resets",
            {"from_state": "满", "to_state": "满", "minutes": 3},
        )
        self.assertIn("不能相同", response.data.decode())
        response = self.post(
            "/reshoot/1/resets",
            {"from_state": "满", "to_state": "半", "minutes": "五"},
        )
        self.assertIn("非负整数", response.data.decode())

    def test_reshoot_page_without_props_redirects(self):
        response = self.client.get("/reshoot", follow_redirects=True)
        self.assertIn("先在首页登记一件道具", response.data.decode())

    def test_reset_clears_reshoot_tables(self):
        self.build_film([("满", "半")])
        self.setup_items()
        self.add_resets([("满", "半", 5)])
        self.post("/reshoot/1/import")
        self.assertTrue(self.api()["config"]["shots"])
        self.post("/reset")
        response = self.client.get("/reshoot", follow_redirects=True)
        self.assertIn("先在首页登记一件道具", response.data.decode())


if __name__ == "__main__":
    unittest.main()


class ReshootReorderAndApiTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE_PATH": os.path.join(self.tmpdir.name, "t.db"),
                "SECRET_KEY": "test",
            }
        )
        self.client = self.app.test_client()
        self.client.post("/props", data={"name": "杯子", "states": "满, 半, 空"})
        for title in ("甲场", "乙场", "丙场"):
            self.client.post("/shots", data={"title": title})
        for i, (entry, exit_state) in enumerate(
            [("满", "满"), ("满", "满"), ("满", "半")], start=1
        ):
            self.client.post(
                f"/shots/{i}/takes",
                data={
                    "label": f"T{i}",
                    "prop_1_present": "on",
                    "prop_1_entry": entry,
                    "prop_1_exit": exit_state,
                },
            )
        self.client.post(
            "/reshoot/1/items",
            data={"name_A": "A", "name_B": "B", "initial_A": "半", "initial_B": "半"},
        )
        self.client.post("/reshoot/1/import")

    def tearDown(self):
        self.tmpdir.cleanup()

    def config(self):
        return json.loads(self.client.get("/api/reshoot/1").data)["config"]

    def test_move_keeps_shot_identity_and_slot_gap(self):
        config = self.config()
        ids = [shot["id"] for shot in config["shots"]]
        # Slot gaps: 3 before shot 1, 7 before shot 2, 0 before shot 3.
        self.client.post(
            "/reshoot/1/gap",
            data={f"gap_{sid}": value for sid, value in zip(ids, [3, 7, 0])},
        )
        # Move the last shot up: the shot keeps its id, and the minutes stay
        # with the schedule slot (3, 7, 0), not with the shot.
        self.client.post(
            f"/reshoot/1/shots/{ids[2]}/move", data={"direction": "up"}
        )
        config = self.config()
        self.assertEqual(
            [(shot["id"], shot["title"], shot["gap"]) for shot in config["shots"]],
            [
                (ids[0], "甲场", 3),
                (ids[2], "丙场", 7),
                (ids[1], "乙场", 0),
            ],
        )
        # Moving the same shot again still works (identity is stable).
        self.client.post(
            f"/reshoot/1/shots/{ids[2]}/move", data={"direction": "up"}
        )
        config = self.config()
        self.assertEqual(
            [(shot["id"], shot["title"], shot["gap"]) for shot in config["shots"]],
            [
                (ids[2], "丙场", 3),
                (ids[0], "甲场", 7),
                (ids[1], "乙场", 0),
            ],
        )
        # Edges do nothing.
        self.client.post(
            f"/reshoot/1/shots/{ids[2]}/move", data={"direction": "up"}
        )
        self.assertEqual(self.config()["shots"][0]["id"], ids[2])

    def test_api_unknown_prop_returns_404(self):
        response = self.client.get("/api/reshoot/999")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(json.loads(response.data)["error"], "道具不存在。")

    def test_reshoot_config_is_per_prop(self):
        self.client.post("/props", data={"name": "刀", "states": "入鞘, 出鞘"})
        other = json.loads(self.client.get("/api/reshoot/2").data)
        self.assertEqual(other["config"]["shots"], [])
        self.assertEqual(other["config"]["physical_items"], [])
        # Prop 1 keeps its own imported schedule.
        self.assertEqual(len(self.config()["shots"]), 3)

    def test_import_when_cut_becomes_unsolvable_is_rejected(self):
        self.client.post(
            "/takes/1/edit",
            data={
                "label": "T1",
                "prop_1_present": "on",
                "prop_1_entry": "满",
                "prop_1_exit": "空",
            },
        )
        response = self.client.post("/reshoot/1/import", follow_redirects=True)
        self.assertIn("无法带入参考镜头", response.data.decode())
        # The previously imported schedule is left untouched.
        self.assertEqual(len(self.config()["shots"]), 3)
