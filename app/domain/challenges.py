"""Challenge rules. Each participant is evaluated against the frozen criteria, not the mean."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.domain.dates import periods_ending_in
from app.domain.schedule import Facts
from app.domain.scoring import WindowScore, score_window
from app.domain.types import FULL, MINIMUM

KINDS = {
    "both_habit_score": "Oboje osiągamy Habit Score co najmniej X%",
    "both_consistency": "Oboje osiągamy Consistency Score co najmniej X%",
    "habit_days": "Oboje wykonujemy wspólny nawyk co najmniej N dni",
    "improve": "Oboje poprawiamy Habit Score o co najmniej X pp względem poprzedniego okresu",
    "sustained_weeks": "Oboje utrzymujemy Habit Score co najmniej X% przez N kolejnych tygodni",
    "finish_season": "Oboje kończymy sezon z kompletnością danych co najmniej 80%",
}


@dataclass
class ParticipantResult:
    user_id: int
    value: float | None  # the measured figure (percent, days, pp, weeks...)
    target: float | None
    passed: bool | None  # None = cannot tell yet
    final: bool
    note: str = ""


@dataclass
class ChallengeResult:
    participants: list[ParticipantResult] = field(default_factory=list)
    ended: bool = False

    @property
    def all_final(self) -> bool:
        return all(p.final for p in self.participants)

    @property
    def outcome(self) -> str:
        """won | not_won | awaiting_data | in_progress. Wins wait for complete evidence."""
        if any(p.passed is False and p.final for p in self.participants) and self.ended:
            return "not_won"
        if not self.ended:
            return "in_progress"
        if not self.all_final or any(p.passed is None for p in self.participants):
            return "awaiting_data"
        return "won" if all(p.passed for p in self.participants) else "not_won"


def validate_rule(rule: dict, start: date, end: date) -> list[str]:
    errs: list[str] = []
    kind = rule.get("kind")
    if kind not in KINDS:
        return ["Nieznany rodzaj wyzwania."]
    thr = rule.get("threshold")
    if kind in ("both_habit_score", "both_consistency", "sustained_weeks") and not (
        isinstance(thr, (int, float)) and 1 <= thr <= 100
    ):
        errs.append("Próg: od 1 do 100%.")
    if kind == "improve" and not (
        isinstance(rule.get("pp"), (int, float)) and 0 < rule["pp"] <= 100
    ):
        errs.append("Poprawa: od 0,1 do 100 pp.")
    if kind == "habit_days":
        days = rule.get("days")
        if not isinstance(days, int) or not 1 <= days <= (end - start).days + 1:
            errs.append("Liczba dni musi mieścić się w okresie wyzwania.")
        if not rule.get("common_habit_id"):
            errs.append("Wybierz wspólny nawyk.")
    if kind == "sustained_weeks":
        weeks = rule.get("weeks")
        if not isinstance(weeks, int) or not 1 <= weeks <= (end - start).days // 7:
            errs.append("Liczba tygodni musi mieścić się w okresie wyzwania.")
    return errs


def describe(rule: dict) -> str:
    k = rule.get("kind")
    if k == "both_habit_score":
        return f"Habit Score co najmniej {rule['threshold']:g}% u obu osób"
    if k == "both_consistency":
        return f"Consistency Score co najmniej {rule['threshold']:g}% u obu osób"
    if k == "habit_days":
        return f"wspólny nawyk wykonany co najmniej {rule['days']} dni przez każdą osobę"
    if k == "improve":
        return f"poprawa Habit Score o co najmniej {rule['pp']:g} pp względem poprzedniego okresu"
    if k == "sustained_weeks":
        return (
            f"Habit Score co najmniej {rule['threshold']:g}% przez {rule['weeks']} kolejne tygodnie"
        )
    return "ukończenie sezonu z kompletnością danych co najmniej 80%"


def evaluate(
    frozen: dict, facts_by_user: dict[int, Facts], week_start: dict[int, int], today: date
) -> ChallengeResult:
    start = date.fromisoformat(frozen["start"])
    end = date.fromisoformat(frozen["end"])
    rule = frozen["rule"]
    res = ChallengeResult(ended=end < today)
    kind = rule["kind"]
    for uid in frozen["participants"]:
        facts = facts_by_user[uid]
        if start > today:
            res.participants.append(
                ParticipantResult(uid, None, None, None, False, "jeszcze się nie zaczęło")
            )
            continue
        ws = score_window(facts, start, end)
        if kind in ("both_habit_score", "both_consistency"):
            val = ws.habit_score if kind == "both_habit_score" else ws.consistency_score
            thr = float(rule["threshold"])
            passed = None if val is None else val >= thr
            res.participants.append(ParticipantResult(uid, val, thr, passed, ws.is_final))
        elif kind == "habit_days":
            hid = frozen["habits"].get(str(uid))
            days = sum(
                1
                for d, st in facts.entry_index.get(hid, {}).items()
                if start <= d <= min(end, today) and st in (FULL, MINIMUM)
            )
            need = float(rule["days"])
            done = days >= need
            # reaching the number of days early is a definite pass; failing needs the window over
            res.participants.append(
                ParticipantResult(
                    uid,
                    float(days),
                    need,
                    True if done else (False if res.ended else None),
                    final=done or res.ended,
                )
            )
        elif kind == "improve":
            length = (end - start).days + 1
            prev_end = start - timedelta(days=1)
            prev = score_window(facts, prev_end - timedelta(days=length - 1), prev_end)
            if ws.habit_score is None or prev.habit_score is None:
                res.participants.append(
                    ParticipantResult(
                        uid, None, float(rule["pp"]), None, False, "brak danych w jednym z okresów"
                    )
                )
            else:
                delta = ws.habit_score - prev.habit_score
                res.participants.append(
                    ParticipantResult(
                        uid,
                        delta,
                        float(rule["pp"]),
                        delta >= float(rule["pp"]),
                        ws.is_final and prev.is_final,
                    )
                )
        elif kind == "sustained_weeks":
            need_w, thr = int(rule["weeks"]), float(rule["threshold"])
            best = run = 0
            all_final = True
            for p in periods_ending_in("week", start, end, week_start[uid]):
                if p.start < start:
                    continue  # only whole weeks inside the challenge window
                w = score_window(facts, p.start, p.end)
                all_final &= w.is_final
                ok = w.is_final and w.habit_score is not None and w.habit_score >= thr
                run = run + 1 if ok else 0
                best = max(best, run)
            passed = True if best >= need_w else (False if res.ended and all_final else None)
            res.participants.append(
                ParticipantResult(
                    uid,
                    float(best),
                    float(need_w),
                    passed,
                    final=best >= need_w or (res.ended and all_final),
                )
            )
        elif kind == "finish_season":
            comp = ws.completeness
            ok = comp is not None and comp >= 0.8
            res.participants.append(
                ParticipantResult(
                    uid,
                    None if comp is None else comp * 100,
                    80.0,
                    None if comp is None else ok,
                    ws.is_final,
                )
            )
    return res


__all__ = [
    "KINDS",
    "ChallengeResult",
    "ParticipantResult",
    "WindowScore",
    "describe",
    "evaluate",
    "validate_rule",
]
