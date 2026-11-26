import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reshoot import (  # noqa: E402
    Item,
    ReshootInputError,
    ReshootShot,
    ResetRule,
    plan_reshoot,
)

STATES = ("满", "半", "空")
RULES = (
    ResetRule("满", "半", 5),
    ResetRule("半", "满", 5),
    ResetRule("半", "空", 4),
    ResetRule("空", "半", 4),
    ResetRule("满", "空", 9),
    ResetRule("空", "满", 9),
)


def items(a="满", b="满"):
    return (Item("A", "实物 A", a), Item("B", "实物 B", b))


def shot(shot_id, title, entry, exit_state, label="A"):
    return ReshootShot(shot_id, title, label, entry, exit_state)


class ReshootSolverTests(unittest.TestCase):
    def test_no_shots_is_trivially_feasible(self):
        report = plan_reshoot(STATES, items(), (), RULES, ())
        self.assertTrue(report["feasible"])
        self.assertEqual(report["total_minutes"], 0)
        self.assertEqual(report["steps"], [])

    def test_both_items_ready_uses_no_reset(self):
        # A and B both start 满; shot1 满->半 leaves one item at 半, which
        # shot2 can pick up with zero resets.
        report = plan_reshoot(
            STATES,
            items("满", "满"),
            (shot(1, "补拍一", "满", "半"), shot(2, "补拍二", "半", "空")),
            RULES,
            (10, 10),
        )
        self.assertTrue(report["feasible"])
        self.assertEqual(report["total_minutes"], 0)
        self.assertEqual(report["total_resets"], 0)
        self.assertEqual(
            report["steps"][0]["item_key"], report["steps"][1]["item_key"]
        )
        self.assertEqual(report["steps"][1]["item_state_at_start"], "半")

    def test_standby_item_is_prepared_early(self):
        # Both items start 空. Shot1 needs 空 -> 满 and can only use A (B also
        # 空, so either works); after shot1 A=满, B=空. Shot2 needs 半 -> 空.
        # Cheap plan: A gets reset 满->半 (5) in gap2; B is left at 空 and used
        # for shot2 but needs to start at 半, so B must be prepared earlier.
        #
        # Concretely: shot2 wants an item at 半. Prepare B 空->半 (4) in the
        # prep gap (gap1), use A at 空 for shot1, and reset A? Let's lay out:
        # gap1 budget 4: B 空->半 (4). Shot1 uses A (空->满). A=满, B=半.
        # gap2 budget 0: shot2 uses B (半->空). Total 4 minutes.
        report = plan_reshoot(
            STATES,
            items("空", "空"),
            (shot(1, "补拍一", "空", "满"), shot(2, "补拍二", "半", "空")),
            RULES,
            (4, 0),
        )
        self.assertTrue(report["feasible"])
        self.assertEqual(report["total_minutes"], 4)
        self.assertEqual(report["steps"][0]["item_key"], "A")
        self.assertEqual(report["steps"][1]["item_key"], "B")
        self.assertEqual(report["steps"][1]["item_state_at_start"], "半")
        # The reset belongs to the prep gap before shot 1, not gap 2.
        first_gap = report["steps"][0]["gap"]["resets"]
        self.assertEqual(len(first_gap), 1)
        self.assertEqual(first_gap[0]["item_key"], "B")
        self.assertEqual(first_gap[0]["to"], "半")
        self.assertEqual(report["steps"][1]["gap"]["resets"], [])

    def test_shared_gap_budget_is_respected(self):
        # Both items start 空 and both must become 满 for shot1? A shot only
        # uses one item, so instead make them each need a reset in one gap for
        # two consecutive shots that alternate.
        # gap2 budget 8: A 空->半(4) and B 半->空(4) together = 8. That is the
        # only way to have A at 半 and B at 空 for shot3.
        report = plan_reshoot(
            STATES,
            items("空", "半"),
            (
                shot(1, "补拍一", "空", "半"),
                shot(2, "补拍二", "空", "半"),
                shot(3, "补拍三", "半", "空"),
            ),
            RULES,
            (10, 10, 8),
        )
        self.assertTrue(report["feasible"])
        for index, step in enumerate(report["steps"]):
            self.assertLessEqual(step["gap"]["used"], step["gap"]["minutes"])

    def test_gap_too_short_names_earliest_shot(self):
        # Both items 空, shot1 needs 满 and the prep gap only has 8 minutes
        # while every 空->满 reset takes 9.
        report = plan_reshoot(
            STATES,
            items("空", "空"),
            (shot(11, "补拍一", "满", "空"),),
            (ResetRule("空", "满", 9),),
            (8,),
        )
        self.assertFalse(report["feasible"])
        self.assertEqual(report["failing_index"], 1)
        self.assertEqual(report["failing_shot_id"], 11)
        self.assertIn("补拍一", report["reason"])

    def test_second_shot_can_fail_after_first_succeeds(self):
        # Shot1 works, but no listed reset reaches 满 for shot2 within 1 min.
        report = plan_reshoot(
            STATES,
            items("空", "空"),
            (shot(1, "能拍", "空", "空"), shot(2, "排不到", "满", "空")),
            (ResetRule("空", "满", 9),),
            (0, 1),
        )
        self.assertFalse(report["feasible"])
        self.assertEqual(report["failing_index"], 2)
        self.assertEqual(report["failing_shot_id"], 2)

    def test_only_listed_resets_are_used(self):
        # No rule 满->空: cannot reach 空 from 满 even with unlimited time.
        report = plan_reshoot(
            STATES,
            items("满", "满"),
            (shot(1, "补拍", "空", "满"),),
            (ResetRule("空", "满", 1),),
            (100,),
        )
        self.assertFalse(report["feasible"])
        self.assertEqual(report["failing_index"], 1)

    def test_multi_step_reset_waits_through_gaps(self):
        # 满 -> 空 has no direct rule; 满->半 (5) then 半->空 (4) = 9 across
        # two gaps. Both items start 满, so after shot1 one is at 半 and the
        # other still at 满. To have an item at 空 for shot2, the idle one is
        # reset 满->半 in gap1 and 半->空 in gap2 (5 + 4); budget 5 and 4.
        rules = (ResetRule("满", "半", 5), ResetRule("半", "空", 4))
        report = plan_reshoot(
            ("满", "半", "空"),
            items("满", "满"),
            (shot(1, "一", "满", "满"), shot(2, "二", "空", "满")),
            rules,
            (5, 4),
        )
        self.assertTrue(report["feasible"])
        self.assertEqual(report["total_minutes"], 9)
        self.assertEqual(report["steps"][1]["item_key"], "B")
        self.assertEqual(report["steps"][1]["item_state_at_start"], "空")
        # The two-step chain is split across the two gaps, one reset each.
        self.assertEqual(
            report["steps"][0]["gap"]["resets"][0]["to"], "半"
        )
        self.assertEqual(
            report["steps"][1]["gap"]["resets"][0]["to"], "空"
        )

    def test_validation_rejects_bad_input(self):
        with self.assertRaises(ReshootInputError):
            plan_reshoot(STATES, (Item("A", "A", "满"),), (), RULES, ())
        with self.assertRaises(ReshootInputError):
            plan_reshoot(STATES, items(), (shot(1, "x", "溢", "空"),), RULES, (0,))
        with self.assertRaises(ReshootInputError):
            plan_reshoot(
                STATES,
                items(),
                (),
                (ResetRule("满", "满", 3),),
                (),
            )
        with self.assertRaises(ReshootInputError):
            plan_reshoot(STATES, items(), (shot(1, "x", "满", "空"),), RULES, ())


if __name__ == "__main__":
    unittest.main()


class ReshootOptimalityTests(unittest.TestCase):
    """Cross-check the DP against an exhaustive search on small instances."""

    def brute_force(self, states, item_inits, shots, resets, gaps):
        rules = list(resets)
        best = None

        def actions(current, gap):
            options = [(current, 0, 0)]
            for rule in rules:
                if rule.from_state == current and rule.minutes <= gap:
                    options.append((rule.to_state, rule.minutes, 1))
            return options

        def walk(index, state, minutes, count):
            nonlocal best
            if best is not None and (minutes, count) >= best:
                return
            if index == len(shots):
                if best is None or (minutes, count) < best:
                    best = (minutes, count)
                return
            shot = shots[index]
            for a_to, a_minutes, a_count in actions(state[0], gaps[index]):
                for b_to, b_minutes, b_count in actions(state[1], gaps[index]):
                    used = a_minutes + b_minutes
                    if used > gaps[index]:
                        continue
                    after_gap = (a_to, b_to)
                    for item_index in (0, 1):
                        if after_gap[item_index] != shot.entry:
                            continue
                        after_shot = list(after_gap)
                        after_shot[item_index] = shot.exit
                        walk(
                            index + 1,
                            tuple(after_shot),
                            minutes + used,
                            count + a_count + b_count,
                        )

        walk(0, item_inits, 0, 0)
        return best

    def test_dp_matches_exhaustive_search(self):
        import itertools
        import random

        rng = random.Random(20261126)
        states = ("满", "半", "空")
        rule_pool = [
            ResetRule(a, b, rng.choice((1, 2, 3, 4, 5)))
            for a, b in itertools.permutations(states, 2)
        ]
        checked = 0
        for _ in range(400):
            chosen_rules = tuple(rng.sample(rule_pool, rng.randint(1, 4)))
            shot_count = rng.randint(1, 4)
            shots = tuple(
                ReshootShot(
                    index + 1,
                    f"镜头{index + 1}",
                    "T",
                    rng.choice(states),
                    rng.choice(states),
                )
                for index in range(shot_count)
            )
            item_inits = (rng.choice(states), rng.choice(states))
            gaps = tuple(rng.randint(0, 8) for _ in range(shot_count))
            expected = self.brute_force(
                states, item_inits, shots, chosen_rules, gaps
            )
            report = plan_reshoot(
                states,
                (
                    Item("A", "A", item_inits[0]),
                    Item("B", "B", item_inits[1]),
                ),
                shots,
                chosen_rules,
                gaps,
            )
            if expected is None:
                self.assertFalse(report["feasible"], (chosen_rules, shots, item_inits, gaps))
                continue
            self.assertTrue(report["feasible"], (chosen_rules, shots, item_inits, gaps))
            self.assertEqual(
                (report["total_minutes"], report["total_resets"]),
                expected,
                (chosen_rules, shots, item_inits, gaps),
            )
            # Reconstructed plan must itself respect every rule.
            state = list(item_inits)
            for index, step in enumerate(report["steps"]):
                gap = step["gap"]
                self.assertLessEqual(gap["used"], gap["minutes"])
                self.assertLessEqual(len(gap["resets"]), 2)
                for reset in gap["resets"]:
                    start = state[0] if reset["item_key"] == "A" else state[1]
                    self.assertEqual(reset["from"], start)
                    state[0 if reset["item_key"] == "A" else 1] = reset["to"]
                self.assertEqual(state[0 if step["item_key"] == "A" else 1], step["entry"])
                state[0 if step["item_key"] == "A" else 1] = step["exit"]
            checked += 1
        self.assertGreater(checked, 150)
