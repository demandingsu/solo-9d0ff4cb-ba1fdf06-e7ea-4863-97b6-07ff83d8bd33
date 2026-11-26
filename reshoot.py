"""Reshoot (pickup) scheduling for one prop and two matching physical items.

The cut order is fixed, but reshoots are grouped by location and may be shot
in a different order. For one prop, this module takes the reshoot order of the
shots in which the prop appears in the current complete selection, together
with the prop's entry / exit state in each reference take, and schedules which
of the two identical physical items is used for each shot.

Rules modelled
--------------
* Each shot uses exactly one item. At the start of the shot the item must be in
  the reference take's entry state; after the shot the item is in the take's
  exit state.
* A reset is a listed direct transition ``from -> to`` with a duration in
  minutes. Only listed transitions are possible.
* In every gap (before the first reshoot shot and between consecutive shots)
  each item may be reset at most once. The sum of the reset durations of the
  two items in one gap may not exceed that gap's available minutes. An item
  that is not needed for the next shot may nevertheless be reset early in an
  earlier gap (this is how the standby item gets prepared).
* The objective is the smallest total reset time. Ties prefer fewer resets and
  then a deterministic lexicographic order.

The solver is a shortest-path dynamic program over ``(state_A, state_B)``.
Because every gap can only be crossed by the identity or one listed reset per
item, and the gap budget is small, the state space is tiny.

No solution: the report names the earliest reshoot shot that cannot be
scheduled, together with the state combinations still reachable before it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

Cost = tuple[int, int]  # (total reset minutes, number of resets)


@dataclass(frozen=True)
class ResetRule:
    """A directly preparable reset: from one state to another in N minutes."""

    from_state: str
    to_state: str
    minutes: int


@dataclass(frozen=True)
class Item:
    """One physical copy of the prop."""

    key: str  # short label, e.g. "A"
    name: str  # display name, e.g. "实物 A"
    initial: str  # state before the prep gap of the first shot


@dataclass(frozen=True)
class ReshootShot:
    """One shot of the reshoot schedule, annotated with its reference take."""

    shot_id: int
    title: str
    take_label: str
    entry: str
    exit: str


class ReshootInputError(ValueError):
    """Raised when the scheduling input is malformed."""


def _validate(
    states: tuple[str, ...],
    items: tuple[Item, ...],
    shots: tuple[ReshootShot, ...],
    resets: tuple[ResetRule, ...],
    gaps: tuple[int, ...],
) -> None:
    known = set(states)
    if not states:
        raise ReshootInputError("道具至少需要一个状态。")
    if len(items) != 2:
        raise ReshootInputError("补拍排单需要恰好两件同款实物。")
    if len({item.key for item in items}) != len(items):
        raise ReshootInputError("两件实物的标识不能重复。")
    for item in items:
        if item.initial not in known:
            raise ReshootInputError(
                f"「{item.name}」的初始状态「{item.initial}」不在道具状态里。"
            )
    for shot in shots:
        if shot.entry not in known or shot.exit not in known:
            raise ReshootInputError(
                f"镜头「{shot.title}」的入镜/离镜状态不在道具状态里。"
            )
    for rule in resets:
        if rule.from_state not in known or rule.to_state not in known:
            raise ReshootInputError("复位规则的起止状态不在道具状态里。")
        if rule.from_state == rule.to_state:
            raise ReshootInputError("复位规则的起止状态不能相同。")
        if rule.minutes < 0:
            raise ReshootInputError("复位用时不能为负数。")
    if len(gaps) != len(shots):
        raise ReshootInputError("空档数量必须等于补拍镜头数量。")
    for minutes in gaps:
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise ReshootInputError("空档分钟数必须是非负整数。")


def _gap_options(
    current: str, rules_by_from: dict[str, tuple[ResetRule, ...]], gap: int
):
    """Return ``[(to_state, minutes, rule_or_None), ...]`` for one item/gap.

    The identity transition is always available. At most one listed reset can
    be applied per item per gap, so chained resets never appear here; chains
    happen across consecutive gaps.
    """
    best: dict[str, ResetRule] = {}
    for rule in rules_by_from.get(current, ()):
        if rule.minutes > gap:
            continue
        existing = best.get(rule.to_state)
        if existing is None or rule.minutes < existing.minutes:
            best[rule.to_state] = rule
    options = [(current, 0, None)]
    for to_state in sorted(best):
        rule = best[to_state]
        if to_state == current:
            continue  # pointless; identity already covers it
        options.append((to_state, rule.minutes, rule))
    options.sort(key=lambda option: (option[1], option[0]))
    return options


def _describe_state(state: tuple[str, ...], items: tuple[Item, ...]) -> str:
    return "、".join(f"{item.name}={value}" for item, value in zip(items, state))


def plan_reshoot(
    states,
    items,
    shots,
    resets,
    gaps,
) -> dict:
    """Compute the minimum-reset-time schedule.

    Parameters
    ----------
    states:
        Ordered state names of the prop.
    items:
        Exactly two :class:`Item` values.
    shots:
        Reshoot shots in call-sheet order, each with entry/exit from its
        reference take in the current complete selection.
    resets:
        Directly preparable reset transitions (shared by both items).
    gaps:
        ``gaps[0]`` minutes before the first shot, ``gaps[i]`` minutes between
        shot ``i - 1`` and shot ``i``; length equals ``len(shots)``. There is no
        gap after the final shot.

    Ordering
    --------
    Two objectives are tried in order, each as a shortest path:

    1. minimise the total reset minutes;
    2. among those, minimise the number of resets.

    Ties are broken lexicographically over the per-item action choices, so the
    result is deterministic.
    """
    states = tuple(states)
    items = tuple(items)
    shots = tuple(shots)
    resets = tuple(resets)
    gaps = tuple(gaps)
    _validate(states, items, shots, resets, gaps)

    item_keys = [item.key for item in items]
    item_names = [item.name for item in items]
    initial = tuple(item.initial for item in items)
    empty_plan = {
        "feasible": True,
        "total_minutes": 0,
        "total_resets": 0,
        "steps": [],
        "failing_index": None,
        "failing_shot_id": None,
        "reason": None,
        "reachable_states": [],
        "final_states": {
            item.key: value for item, value in zip(items, initial)
        },
    }
    if not shots:
        return empty_plan

    rules_by_from: dict[str, tuple[ResetRule, ...]] = {}
    for rule in resets:
        rules_by_from[rule.from_state] = rules_by_from.get(rule.from_state, ()) + (
            rule,
        )

    # dp[state] = best (minutes, reset_count) to be in this state at the start
    # of the current shot, after that shot's prep gap.
    dp: dict[tuple[str, ...], Cost] = {initial: (0, 0)}
    gap_bps: list[dict] = []  # gap_bps[i][state_after_gap] = (before, resetA, resetB, used)
    shot_bps: list[dict] = []  # shot_bps[i][state_after_shot] = (state_after_gap, item_index)

    for index, shot in enumerate(shots):
        gap = gaps[index]
        options_cache: dict[str, list] = {}
        gap_dp: dict[tuple[str, ...], Cost] = {}
        gap_bp: dict[tuple[str, ...], tuple] = {}

        for state in sorted(dp):
            options = []
            for current in state:
                if current not in options_cache:
                    options_cache[current] = _gap_options(
                        current, rules_by_from, gap
                    )
                options.append(options_cache[current])
            base_minutes, base_count = dp[state]
            for a_to, a_minutes, a_rule in options[0]:
                for b_to, b_minutes, b_rule in options[1]:
                    used = a_minutes + b_minutes
                    if used > gap:
                        continue
                    new_state = (a_to, b_to)
                    candidate = (
                        base_minutes + used,
                        base_count
                        + (1 if a_rule is not None else 0)
                        + (1 if b_rule is not None else 0),
                    )
                    if new_state not in gap_dp or candidate < gap_dp[new_state]:
                        gap_dp[new_state] = candidate
                        gap_bp[new_state] = (state, a_rule, b_rule, used)

        shot_dp: dict[tuple[str, ...], Cost] = {}
        shot_bp: dict[tuple[str, ...], tuple] = {}
        for state in sorted(gap_dp):
            for item_index in range(len(items)):
                if state[item_index] != shot.entry:
                    continue
                new_state = list(state)
                new_state[item_index] = shot.exit
                new_state = tuple(new_state)
                candidate = gap_dp[state]
                if new_state not in shot_dp or candidate < shot_dp[new_state]:
                    shot_dp[new_state] = candidate
                    shot_bp[new_state] = (state, item_index)

        if not shot_dp:
            # Earliest shot that cannot be reached.
            reachable = sorted(gap_dp)
            states_text = "；".join(
                _describe_state(state, items) for state in reachable[:8]
            )
            if len(reachable) > 8:
                states_text += " 等"
            reason = (
                f"最早排不到的是第 {index + 1} 个补拍镜头「{shot.title}」"
                f"（参考条次 {shot.take_label}，需要入镜状态「{shot.entry}」）："
                f"开拍前两件实物都到不了「{shot.entry}」。"
            )
            if states_text:
                reason += f"开拍前可达的状态组合：{states_text}。"
            return {
                "feasible": False,
                "total_minutes": None,
                "total_resets": None,
                "steps": [],
                "failing_index": index + 1,
                "failing_shot_id": shot.shot_id,
                "reason": reason,
                "reachable_states": [
                    {
                        item.key: value
                        for item, value in zip(items, state)
                    }
                    for state in reachable
                ],
                "final_states": None,
            }

        dp = shot_dp
        gap_bps.append(gap_bp)
        shot_bps.append(shot_bp)

    best_state = min(dp, key=lambda state: (dp[state][0], dp[state][1], state))
    total_minutes, total_resets = dp[best_state]

    steps: list[Optional[dict]] = [None] * len(shots)
    state = best_state
    for index in range(len(shots) - 1, -1, -1):
        gap_state, item_index = shot_bps[index][state]
        previous_state, a_rule, b_rule, used = gap_bps[index][gap_state]
        reset_views = []
        for reset_index, rule in enumerate((a_rule, b_rule)):
            if rule is None:
                continue
            reset_views.append(
                {
                    "item_key": item_keys[reset_index],
                    "item_name": item_names[reset_index],
                    "from": rule.from_state,
                    "to": rule.to_state,
                    "minutes": rule.minutes,
                }
            )
        item = items[item_index]
        steps[index] = {
            "index": index + 1,
            "shot_id": shots[index].shot_id,
            "title": shots[index].title,
            "take_label": shots[index].take_label,
            "entry": shots[index].entry,
            "exit": shots[index].exit,
            "item_key": item.key,
            "item_name": item.name,
            "item_state_at_start": gap_state[item_index],
            "gap": {
                "index": index + 1,
                "minutes": gaps[index],
                "used": used,
                "resets": reset_views,
                "states_before": {
                    item.key: value
                    for item, value in zip(items, previous_state)
                },
                "states_after": {
                    item.key: value for item, value in zip(items, gap_state)
                },
            },
            "states_after_shot": {
                item.key: value for item, value in zip(items, state)
            },
        }
        state = previous_state

    return {
        "feasible": True,
        "total_minutes": total_minutes,
        "total_resets": total_resets,
        "steps": steps,
        "failing_index": None,
        "failing_shot_id": None,
        "reason": None,
        "reachable_states": [],
        "final_states": {
            item.key: value for item, value in zip(items, best_state)
        },
    }
