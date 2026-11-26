import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from continuity import Model, Prop, Shot, Take, analyze  # noqa: E402


def make_prop():
    return Prop(id=1, name="杯子", states=("满", "半", "空"))


def shot(shot_id, title, takes):
    return Shot(id=shot_id, title=title, position=shot_id, takes=takes)


def take(take_id, label, presence=None, locked=False):
    return Take(
        id=take_id,
        label=label,
        position=take_id,
        locked=locked,
        presence=presence or {},
    )


class ContinuitySolverTests(unittest.TestCase):
    def test_gap_continuity_respected(self):
        model = Model(
            props=[make_prop()],
            shots=[
                shot(1, "开场", [take(1, "A", {1: ("满", "半")}), take(2, "B", {1: ("满", "空")})]),
                shot(2, "空镜", [take(3, "A")]),
                shot(3, "特写", [take(4, "A", {1: ("半", "空")}), take(5, "B", {1: ("满", "半")})]),
            ],
        )
        report = analyze(model)
        self.assertTrue(report["valid"])
        # Take B in shot 3 enters with 满, which never matches a 半/空 exit.
        self.assertNotIn(5, [t["take_id"] for t in report["shots"][2]["takes"] if t["viable"]])
        # Take A in shot 3 is viable across the gap; take B in shot 1 is not
        # (it ends 空, and no shot-3 take enters 空).
        self.assertIn(4, report["shots"][2]["viable_take_ids"])
        self.assertEqual(report["shots"][2]["viable_take_ids"], [4])
        self.assertNotIn(2, report["shots"][0]["viable_take_ids"])
        self.assertIn(1, report["shots"][0]["viable_take_ids"])

    def test_selection_is_complete_and_contiguous(self):
        model = Model(
            props=[make_prop()],
            shots=[
                shot(1, "s1", [take(1, "A", {1: ("满", "半")})]),
                shot(2, "s2", [take(2, "A")]),
                shot(3, "s3", [take(3, "A", {1: ("半", "空")})]),
            ],
        )
        report = analyze(model)
        self.assertTrue(report["valid"])
        self.assertEqual([item["take_id"] for item in report["selection"]], [1, 2, 3])

    def test_absent_prop_keeps_last_exit(self):
        # Cup exits 半 in shot 1, absent in 2 and 3, re-enters 半 in shot 4.
        model = Model(
            props=[make_prop()],
            shots=[
                shot(1, "s1", [take(1, "A", {1: ("满", "半")})]),
                shot(2, "s2", [take(2, "A")]),
                shot(3, "s3", [take(3, "A")]),
                shot(4, "s4", [take(4, "A", {1: ("半", "空")}), take(5, "B", {1: ("满", "空")})]),
            ],
        )
        report = analyze(model)
        self.assertTrue(report["valid"])
        self.assertEqual(report["shots"][3]["viable_take_ids"], [4])

    def test_entry_mismatch_makes_shot_unviable(self):
        model = Model(
            props=[make_prop()],
            shots=[
                shot(1, "s1", [take(1, "A", {1: ("满", "空")})]),
                shot(2, "s2", [take(2, "A", {1: ("半", "空")})]),
            ],
        )
        report = analyze(model)
        self.assertFalse(report["valid"])
        self.assertEqual(report["shots"][1]["viable_take_ids"], [])
        self.assertIsNone(report["shots"][1]["selected_take_id"])

    def test_unsolvable_reports_first_failing_shot(self):
        model = Model(
            props=[make_prop()],
            shots=[
                shot(1, "s1", [take(1, "A", {1: ("满", "半")})]),
                shot(2, "s2", [take(2, "A", {1: ("空", "满")})]),
                shot(3, "s3", [take(3, "A", {1: ("半", "空")})]),
            ],
        )
        report = analyze(model)
        self.assertFalse(report["valid"])
        self.assertEqual(report["failing_shot_id"], 2)
        self.assertFalse(report["shots"][0]["failing"])
        self.assertTrue(report["shots"][1]["failing"])
        self.assertIn("s2", report["reason"])

    def test_locked_take_forces_candidates(self):
        model = Model(
            props=[make_prop()],
            shots=[
                shot(1, "s1", [take(1, "A", {1: ("满", "半")}, locked=True),
                               take(2, "B", {1: ("满", "空")})]),
                shot(2, "s2", [take(3, "A", {1: ("半", "空")}), take(4, "B", {1: ("空", "满")})]),
            ],
        )
        report = analyze(model)
        self.assertTrue(report["valid"])
        self.assertEqual(report["shots"][0]["selected_take_id"], 1)
        self.assertEqual(report["shots"][1]["viable_take_ids"], [3])
        self.assertNotIn(2, report["shots"][0]["viable_take_ids"])

    def test_conflicting_locks_unsolvable(self):
        model = Model(
            props=[make_prop()],
            shots=[
                shot(1, "s1", [take(1, "A", {1: ("满", "半")}, locked=True),
                               take(2, "B", {1: ("满", "空")}, locked=True)]),
                shot(2, "s2", [take(3, "A", {1: ("半", "空")})]),
            ],
        )
        report = analyze(model)
        self.assertFalse(report["valid"])
        self.assertIn("锁定", report["reason"])

    def test_two_props_independent_continuity(self):
        cup = Prop(id=1, name="杯子", states=("满", "空"))
        knife = Prop(id=2, name="刀", states=("入鞘", "出鞘"))
        model = Model(
            props=[cup, knife],
            shots=[
                shot(1, "s1", [take(1, "A", {1: ("满", "空"), 2: ("入鞘", "出鞘")})]),
                shot(2, "s2", [take(2, "A"), take(3, "B", {1: ("满", "空")})]),
                shot(3, "s3", [take(4, "A", {1: ("空", "满"), 2: ("出鞘", "入鞘")})]),
            ],
        )
        report = analyze(model)
        self.assertTrue(report["valid"])
        self.assertEqual(report["shots"][1]["viable_take_ids"], [2])

    def test_no_shots_is_trivially_valid(self):
        report = analyze(Model(props=[make_prop()], shots=[]))
        self.assertTrue(report["valid"])
        self.assertEqual(report["selection"], [])

    def test_shot_with_no_takes_blocks(self):
        model = Model(props=[make_prop()], shots=[shot(1, "空镜头位", [])])
        report = analyze(model)
        self.assertFalse(report["valid"])
        self.assertIn("还没有录入", report["reason"])


if __name__ == "__main__":
    unittest.main()
