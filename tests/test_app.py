import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402


class WebAppTests(unittest.TestCase):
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

    def analysis(self):
        return json.loads(self.client.get("/api/analysis").data)

    def build_gap_film(self):
        """Cup: shot1 full->half, shot2 (no cup), shot3 half->empty.

        shot3 also has a decoy take that enters 满, which cannot follow.
        """
        self.post("/props", {"name": "杯子", "states": "满, 半, 空"})
        props = json.loads(self.client.get("/api/analysis").data)  # warm-up only
        del props
        # prop id 1
        for title in ("开场", "空镜", "特写"):
            self.post("/shots", {"title": title})
        # shot 1: A 满->半 (viable), B 满->空 (leaves nothing for shot 3)
        self.post(
            "/shots/1/takes",
            {"label": "A", "prop_1_present": "on", "prop_1_entry": "满", "prop_1_exit": "半"},
        )
        self.post(
            "/shots/1/takes",
            {"label": "B", "prop_1_present": "on", "prop_1_entry": "满", "prop_1_exit": "空"},
        )
        # shot 2: empty inserts, no cup
        self.post("/shots/2/takes", {"label": "A 空镜"})
        self.post("/shots/2/takes", {"label": "B 空镜"})
        # shot 3: A half->empty (correct), B full->half (wrong entry)
        self.post(
            "/shots/3/takes",
            {"label": "A", "prop_1_present": "on", "prop_1_entry": "半", "prop_1_exit": "空"},
        )
        self.post(
            "/shots/3/takes",
            {"label": "B", "prop_1_present": "on", "prop_1_entry": "满", "prop_1_exit": "半"},
        )

    def test_gap_continuity_through_web(self):
        self.build_gap_film()
        report = self.analysis()
        self.assertTrue(report["valid"])
        shot3 = report["shots"][2]
        shot1 = report["shots"][0]
        # Take ids: shot1 A=1 B=2, shot2 A=3 B=4, shot3 A=5 B=6
        self.assertEqual(shot3["viable_take_ids"], [5])
        self.assertEqual(shot1["viable_take_ids"], [1])
        self.assertEqual(
            [item["take_id"] for item in report["selection"]], [1, 3, 5]
        )
        # Decoy take 6 enters 满 but cup left 半 in shot 1.
        decoy = next(t for t in shot3["takes"] if t["take_id"] == 6)
        self.assertFalse(decoy["viable"])
        # Page renders the gap situation and marks the decoy unusable.
        html = self.client.get("/").data.decode()
        self.assertIn("可用于完整选片", html)
        self.assertIn("不可用", html)
        self.assertIn("本版选", html)

    def test_gap_break_makes_film_unsolvable(self):
        self.build_gap_film()
        # Pin shot 1 to take A (ends 半), then re-code shot 3 A to enter 空.
        # Both shot-3 takes now enter a state other than 半, so the cup cannot
        # be reconnected across the empty shot 2.
        self.post("/takes/1/toggle-lock")
        self.post(
            "/takes/5/edit",
            {"label": "A", "prop_1_present": "on", "prop_1_entry": "空", "prop_1_exit": "满"},
        )
        report = self.analysis()
        self.assertFalse(report["valid"])
        self.assertEqual(report["failing_shot_id"], 3)
        html = self.client.get("/").data.decode()
        self.assertIn("全片无解", html)

    def test_lock_conflict_rolls_back(self):
        self.build_gap_film()
        # Lock shot 1 take A (id 1) — fine.
        self.post("/takes/1/toggle-lock")
        report = self.analysis()
        self.assertTrue(report["valid"])
        self.assertEqual(report["shots"][2]["viable_take_ids"], [5])
        before = json.dumps(self.analysis(), sort_keys=True, ensure_ascii=False)

        # Try to lock shot 3 take B (id 6): its 满 entry clashes with locked
        # 满->半 take 1, so the film would be unsolvable -> must roll back.
        response = self.post("/takes/6/toggle-lock")
        html = response.data.decode()
        self.assertIn("无法锁定", html)
        self.assertIn("原锁定与候选保持不变", html)

        after = json.dumps(self.analysis(), sort_keys=True, ensure_ascii=False)
        self.assertEqual(before, after)
        self.assertFalse(any(t["locked"] for t in self.analysis()["shots"][2]["takes"]))

    def test_lock_changes_candidates(self):
        self.build_gap_film()
        # With nothing locked, A on shot 1 is the only viable pick.
        # Lock shot 1 take B (id 2, 满->空) is itself unviable -> rejected.
        response = self.post("/takes/2/toggle-lock")
        self.assertIn("无法锁定", response.data.decode())
        self.assertEqual(self.analysis()["shots"][0]["locked_take_ids"], [])

        # Lock shot 2 take A (id 3); shot 1 A and shot 3 A stay viable.
        self.post("/takes/3/toggle-lock")
        report = self.analysis()
        self.assertTrue(report["valid"])
        self.assertEqual(report["shots"][1]["locked_take_ids"], [3])
        self.assertNotIn(4, report["shots"][1]["viable_take_ids"])

        # Unlock restores the choice in shot 2.
        self.post("/takes/3/toggle-lock")
        report = self.analysis()
        self.assertEqual(report["shots"][1]["viable_take_ids"], [3, 4])

    def test_demo_button_loads_gap_scenario(self):
        self.post("/demo")
        report = self.analysis()
        self.assertTrue(report["valid"])
        self.assertEqual(report["stats"]["shot_count"], 3)
        self.assertEqual(report["shots"][2]["viable_take_ids"], [5])

    def test_prop_limit(self):
        for name in ("杯子", "刀", "钥匙"):
            self.post("/props", {"name": name, "states": "有, 无"})
        response = self.post("/props", {"name": "伞", "states": "开, 合"})
        self.assertIn("最多只能跟踪 3 件道具", response.data.decode())
        self.assertEqual(len(self.analysis()["shots"]), 0)

    def test_invalid_state_is_rejected(self):
        self.post("/props", {"name": "杯子", "states": "满, 空"})
        self.post("/shots", {"title": "开场"})
        response = self.post(
            "/shots/1/takes",
            {"label": "A", "prop_1_present": "on", "prop_1_entry": "半", "prop_1_exit": "空"},
        )
        self.assertIn("状态无效", response.data.decode())
        self.assertEqual(self.analysis()["stats"]["take_count"], 0)


if __name__ == "__main__":
    unittest.main()
