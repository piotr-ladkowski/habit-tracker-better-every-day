"""Goal progress. Goals are outcomes/projects and are independent of habit scoring."""

from __future__ import annotations

from dataclasses import dataclass

NUMERIC = "numeric"
BINARY = "binary"
PROJECT = "project"
MILESTONE = "milestone"
QUALITATIVE = "qualitative"
GOAL_KINDS = (NUMERIC, BINARY, PROJECT, MILESTONE, QUALITATIVE)
INCREASE = "increase"
DECREASE = "decrease"


@dataclass(frozen=True)
class Progress:
    raw: float | None  # unbounded fraction; overshoot is kept (1.2 = 120%)
    percent: float | None  # bounded 0..100 for display
    complete: bool


def numeric_progress(
    initial: float, current: float, target: float, direction: str = INCREASE
) -> Progress:
    """``(current - initial) / (target - initial)`` for either direction.

    Equal endpoints have no scale, so they are explicit: complete iff the current value has
    reached the target on the stated side of it.
    """
    span = target - initial
    if span == 0:
        met = current >= target if direction == INCREASE else current <= target
        return Progress(1.0 if met else 0.0, 100.0 if met else 0.0, met)
    raw = (current - initial) / span
    return Progress(raw, max(0.0, min(1.0, raw)) * 100.0, raw >= 1.0)


def milestone_progress(weights_done: list[tuple[float, bool]]) -> Progress:
    """Weighted share of completed milestones. No milestones: nothing to measure."""
    total = sum(w for w, _ in weights_done)
    if total <= 0:
        return Progress(None, None, False)
    done = sum(w for w, d in weights_done if d)
    raw = done / total
    return Progress(raw, raw * 100.0, raw >= 1.0)


def goal_progress(
    kind: str,
    *,
    direction: str = INCREASE,
    initial: float | None = None,
    current: float | None = None,
    target: float | None = None,
    milestones: list[tuple[float, bool]] | None = None,
    done: bool = False,
    assessed_percent: float | None = None,
) -> Progress:
    """Progress by goal kind.

    * numeric      - formula above
    * binary       - done or not
    * project / milestone - weighted milestones (an explicit ``done`` also completes it)
    * qualitative  - self-assessed 0..100 against written criteria
    """
    if kind == NUMERIC:
        if initial is None or current is None or target is None:
            return Progress(None, None, False)
        return numeric_progress(initial, current, target, direction)
    if kind == BINARY:
        return Progress(1.0 if done else 0.0, 100.0 if done else 0.0, done)
    if kind in (PROJECT, MILESTONE):
        p = milestone_progress(milestones or [])
        if done:
            return Progress(1.0, 100.0, True)
        return p if p.raw is not None else Progress(0.0, 0.0, False)
    if kind == QUALITATIVE:
        if done:
            return Progress(1.0, 100.0, True)
        if assessed_percent is None:
            return Progress(None, None, False)
        pct = max(0.0, min(100.0, assessed_percent))
        return Progress(assessed_percent / 100.0, pct, pct >= 100.0)
    raise ValueError(f"unknown goal kind {kind!r}")


def goal_score(items: list[tuple[float, float | None]]) -> float | None:
    """Weighted mean of display percentages over applicable goals. Separate from Habit Score."""
    num = den = 0.0
    for weight, pct in items:
        if pct is None or weight <= 0:
            continue
        num += weight * pct
        den += weight
    return num / den if den else None
