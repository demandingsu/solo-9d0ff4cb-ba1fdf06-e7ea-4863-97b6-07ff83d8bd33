"""Prop-continuity solver.

A film is a list of shots in screening order. Each shot has one or more
candidate takes. A take may show any subset of the tracked props, and for each
shown prop it records the state at which the prop enters and leaves the frame.

A selection picks exactly one take per shot. It is valid when every prop
appearance continues the prop's most recent on-screen exit state, even if the
prop skipped several shots in between. A prop's first appearance is
unconstrained.

The solver returns:
  * whether a complete selection exists,
  * one deterministic complete selection (lexicographic over take order),
  * for every take, whether it occurs in at least one complete selection,
  * a human-readable reason when no selection exists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Prop:
    id: int
    name: str
    states: tuple[str, ...]


@dataclass(frozen=True)
class Take:
    id: int
    label: str
    position: int
    locked: bool
    # prop_id -> (entry state, exit state); a missing prop is absent from frame
    presence: dict[int, tuple[str, str]] = field(default_factory=dict)


@dataclass
class Shot:
    id: int
    title: str
    position: int
    takes: list[Take] = field(default_factory=list)


@dataclass
class Model:
    props: list[Prop] = field(default_factory=list)
    shots: list[Shot] = field(default_factory=list)


State = tuple[Optional[str], ...]


def _apply(state: State, take: Take, prop_ids: list[int]) -> Optional[State]:
    """Apply a take to the running prop-state vector.

    Returns the new state vector, or None when an appearance enters with a
    state that does not match the prop's last exit state.
    """
    new_state = list(state)
    for index, prop_id in enumerate(prop_ids):
        pair = take.presence.get(prop_id)
        if pair is None:
            continue
        entry, exit_state = pair
        previous = state[index]
        if previous is not None and previous != entry:
            return None
        new_state[index] = exit_state
    return tuple(new_state)


def _allowed_takes(shot: Shot) -> list[Take]:
    locked = [take for take in shot.takes if take.locked]
    if len(locked) == 1:
        return locked
    if len(locked) > 1:
        # Two takes locked in one shot is an immediate contradiction.
        return []
    return list(shot.takes)


def analyze(model: Model) -> dict:
    prop_ids = [prop.id for prop in model.props]
    shots = model.shots
    shot_count = len(shots)
    initial: State = tuple([None] * len(prop_ids))

    allowed = [_allowed_takes(shot) for shot in shots]

    # Forward reachability: reach[i] = states possible after shots 0..i-1.
    reach: list[set[State]] = [set() for _ in range(shot_count + 1)]
    reach[0].add(initial)
    for index, takes in enumerate(allowed):
        next_states: set[State] = set()
        for state in reach[index]:
            for take in takes:
                applied = _apply(state, take, prop_ids)
                if applied is not None:
                    next_states.add(applied)
        reach[index + 1] = next_states

    valid = bool(reach[shot_count]) if shot_count else True

    # Backward feasibility: good[i] = reachable states after shot i-1 that can
    # still be completed through the remaining shots.
    good: list[set[State]] = [set() for _ in range(shot_count + 1)]
    good[shot_count] = set(reach[shot_count])
    for index in range(shot_count - 1, -1, -1):
        for state in reach[index]:
            for take in allowed[index]:
                applied = _apply(state, take, prop_ids)
                if applied is not None and applied in good[index + 1]:
                    good[index].add(state)
                    break

    # Viable take ids and the deterministic example selection.
    viable_ids: list[set[int]] = [set() for _ in range(shot_count)]
    for index, shot in enumerate(shots):
        for take in allowed[index]:
            for state in reach[index]:
                applied = _apply(state, take, prop_ids)
                if applied is not None and applied in good[index + 1]:
                    viable_ids[index].add(take.id)
                    break

    selected: list[Optional[int]] = [None] * shot_count
    if valid:
        state = initial
        for index, shot in enumerate(shots):
            for take in allowed[index]:
                applied = _apply(state, take, prop_ids)
                if applied is not None and applied in good[index + 1]:
                    selected[index] = take.id
                    state = applied
                    break
            if selected[index] is None:  # defensive; valid guarantees a path
                break

    # Locate the first shot where the forward search runs dry for diagnostics.
    failing_index: Optional[int] = None
    if not valid:
        for index in range(shot_count):
            if reach[index] and not reach[index + 1]:
                failing_index = index
                break

    reason: Optional[str] = None
    if not valid and failing_index is not None:
        shot = shots[failing_index]
        locked = [take for take in shot.takes if take.locked]
        quoted = f"镜头「{shot.title}」"
        if not shot.takes:
            reason = f"{quoted}还没有录入任何素材条次。"
        elif len(locked) > 1:
            labels = "、".join(take.label for take in locked)
            reason = (
                f"{quoted}有 {len(locked)} 条锁定条次（{labels}），"
                "但每个镜头只能选一条素材。"
            )
        elif locked:
            reason = (
                f"{quoted}锁定的条次「{locked[0].label}」无法接上前文："
                "道具入镜状态与上次离镜状态不一致。"
            )
        else:
            reason = (
                f"{quoted}的所有条次都无法接上前文：道具入镜状态与上次"
                "离镜状态不一致。"
            )
    elif not valid:
        reason = "全片无解。"

    shot_reports = []
    for index, shot in enumerate(shots):
        locked_ids = [take.id for take in shot.takes if take.locked]
        take_status = {}
        take_reports = []
        for take in shot.takes:
            status = {
                "take_id": take.id,
                "label": take.label,
                "locked": take.locked,
                "viable": take.id in viable_ids[index],
                "selected": take.id == selected[index],
            }
            take_status[take.id] = status
            take_reports.append(status)
        shot_reports.append(
            {
                "shot_id": shot.id,
                "title": shot.title,
                "position": shot.position,
                "locked_take_ids": locked_ids,
                "locked_take_id": locked_ids[0] if len(locked_ids) == 1 else None,
                "selected_take_id": selected[index],
                "viable_take_ids": sorted(viable_ids[index]),
                "failing": index == failing_index,
                "takes": take_reports,
                "take_status": take_status,
            }
        )

    selection = [
        {"shot_id": shots[index].id, "take_id": selected[index]}
        for index in range(shot_count)
        if selected[index] is not None
    ]

    return {
        "valid": valid,
        "reason": reason,
        "failing_shot_id": (
            shots[failing_index].id if failing_index is not None else None
        ),
        "selection": selection,
        "locked_take_ids": sorted(
            take.id for shot in shots for take in shot.takes if take.locked
        ),
        "shots": shot_reports,
        "stats": {
            "shot_count": shot_count,
            "take_count": sum(len(shot.takes) for shot in shots),
            "locked_take_count": sum(
                1 for shot in shots for take in shot.takes if take.locked
            ),
            "viable_take_count": sum(len(ids) for ids in viable_ids),
        },
    }
