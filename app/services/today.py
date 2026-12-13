"""Everything the Today page needs, built from the same facts as every score."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.domain.dates import period_containing
from app.domain.schedule import FIXED, Facts, QuotaPeriod, day_class, quota_for_period
from app.domain.types import FLEX_KIND, FULL, MINIMUM, MISSED
from app.services.habits import PRIORITIES
from app.services.loader import HabitInfo, Loaded
from app.ui import plural


@dataclass
class Row:
    habit_id: int
    name: str
    minimum_text: str
    full_text: str
    trigger: str
    identity: str
    state: str | None
    revision: int
    note: str
    value: float | None
    unit: str
    kind: str  # fixed | quota
    weight: int
    quota: QuotaPeriod | None = None
    quota_text: str = ""
    can_minimum: bool = True
    schedule: str = "daily"
    obstacle: str = ""
    fallback: str = ""
    context: str = ""
    icon: str = ""
    habit_kind: str = "build"  # build | quit
    link_url: str = ""
    link_label: str = ""
    link_host: str = ""
    link_video: bool = False
    clean_days: int | None = None  # quit habits: days since the last logged slip
    clean_from_start: bool = False

    @property
    def done(self) -> bool:
        return self.state in (FULL, MINIMUM)

    @property
    def quit(self) -> bool:
        return self.habit_kind == "quit"


@dataclass
class Hint:
    text: str
    habit_id: int | None = None


@dataclass
class TodayView:
    day: date
    is_today: bool
    rows: list[Row] = field(default_factory=list)
    paused: list[str] = field(default_factory=list)
    done: int = 0
    due: int = 0
    remaining: int = 0
    open_quotas: list[Row] = field(default_factory=list)
    hint: Hint | None = None

    @property
    def fixed_rows(self) -> list[Row]:
        return [r for r in self.rows if r.kind == "fixed"]

    @property
    def quota_rows(self) -> list[Row]:
        return [r for r in self.rows if r.kind == "quota"]


def quota_text(q: QuotaPeriod, day: date, today: date) -> str:
    unit = "w tym tygodniu" if q.period.kind == "week" else "w tym miesiącu"
    if q.period.end < today or q.period.start > today:
        unit = "w tygodniu" if q.period.kind == "week" else "w miesiącu"
        label = f"{q.period.start.day}.{q.period.start.month:02d}–{q.period.end.day}.{q.period.end.month:02d}"
        unit = f"{unit} {label}"
    text = f"{q.counted} z {q.target} {unit}"
    if q.period.end >= today >= q.period.start:
        left = (q.period.end - today).days + 1
        text += f" · {plural(left, 'został', 'zostały', 'zostało')} {left} {plural(left, 'dzień', 'dni', 'dni')}"
    if q.extras:
        text += f" · +{q.extras} ponad cel"
    return text


def build_row(
    info: HabitInfo,
    facts: Facts,
    day: date,
    entry_meta: dict,
    last_slip: date | None = None,
) -> Row | None:
    v = info.at(day)
    if v is None or not v.active:
        return None
    dv = info.domain.version_at(day)
    cls = day_class(dv, day)
    if cls is None:
        return None
    meta = entry_meta.get(day, {})
    row = Row(
        habit_id=info.id,
        name=v.name,
        minimum_text=v.minimum_text,
        full_text=v.full_text,
        trigger=v.trigger,
        identity=v.identity,
        state=facts.state_on(info.id, day),
        revision=meta.get("revision", 0),
        note=meta.get("note", "") or "",
        value=meta.get("value"),
        unit=v.measure_unit or "",
        kind="fixed" if cls == FIXED else "quota",
        weight=v.weight,
        can_minimum=bool(v.minimum_text.strip()),
        schedule=v.schedule,
        obstacle=v.obstacle,
        fallback=v.fallback,
        context=v.context,
        icon=info.row.icon,
        habit_kind=info.row.kind,
        link_url=info.row.link_url,
        link_label=info.row.link_label,
    )
    if row.link_url:
        from app.links import is_video, link_host  # noqa: PLC0415

        row.link_host, row.link_video = link_host(row.link_url), is_video(row.link_url)
    if row.quit:
        first = info.domain.first_day or day
        if last_slip is not None and last_slip <= day:
            row.clean_days = (day - last_slip).days
        else:
            row.clean_days, row.clean_from_start = (day - first).days, True
    if row.state == MINIMUM:
        row.can_minimum = True
    if cls != FIXED:
        kind = FLEX_KIND[cls]
        q = quota_for_period(
            facts, info.domain, period_containing(kind, day, facts.week_start), cls
        )
        row.quota = q
        if q is not None:
            row.quota_text = quota_text(q, day, facts.today)
    return row


def build_today(
    loaded: Loaded,
    day: date,
    entry_meta: dict[int, dict[date, dict]],
    slips: dict[int, date] | None = None,
) -> TodayView:
    facts = loaded.facts
    view = TodayView(day=day, is_today=day == facts.today)
    for hid, info in sorted(loaded.habits.items(), key=lambda kv: -kv[1].current(day).weight):
        v = info.at(day)
        if v is None or not v.active:
            continue
        dv = info.domain.version_at(day)
        if day_class(dv, day) is not None and facts.paused(hid, day):
            view.paused.append(v.name)
            continue
        row = build_row(info, facts, day, entry_meta.get(hid, {}), (slips or {}).get(hid))
        if row is None:
            continue
        view.rows.append(row)
        if row.kind == "fixed":
            view.due += 1
            view.done += 1 if row.done else 0
            if row.state is None:
                view.remaining += 1
        else:
            view.open_quotas.append(row)
    view.rows.sort(key=lambda r: (r.kind != "fixed", -r.weight, r.name.lower()))
    if view.is_today:
        view.hint = pick_hint(loaded, view)
    return view


def _recent_outcomes(facts: Facts, info: HabitInfo, days: int = 14) -> list:
    """Last due fixed occurrences before today (cheap: a two-week window only)."""
    from app.domain.schedule import fixed_opportunities

    out = []
    for opp in fixed_opportunities(
        facts, info.domain, facts.today - timedelta(days=days), facts.today - timedelta(days=1)
    ):
        st = facts.state_on(info.id, opp.day)
        out.append(
            (
                opp.day,
                "success" if st in (FULL, MINIMUM) else "miss" if st == MISSED else "unlogged",
            )
        )
    return out


def pick_hint(loaded: Loaded, view: TodayView) -> Hint | None:
    """At most one useful, deterministic hint based on real data (no model, no filler)."""
    facts = loaded.facts
    today = facts.today
    yesterday = today - timedelta(days=1)
    recent = {
        r.habit_id: _recent_outcomes(facts, loaded.habits[r.habit_id])
        for r in view.rows
        if r.kind == "fixed"
    }
    # 1. a comeback worth noticing: yesterday succeeded right after a confirmed miss
    for row in view.rows:
        occ = recent.get(row.habit_id, [])
        if len(occ) >= 2 and occ[-1] == (yesterday, "success") and occ[-2][1] == "miss":
            if row.quit:
                return Hint(
                    f"Wczoraj czysty dzień po wpadce z „{row.name}”. Oby tak dalej.",
                    row.habit_id,
                )
            return Hint(
                f"„{row.name}” znowu idzie po przerwie. To właśnie się liczy.", row.habit_id
            )
    # 2. never miss twice: yesterday missed or unlogged, today still open
    for row in view.rows:
        occ = recent.get(row.habit_id, [])
        if (
            row.state is None
            and occ
            and occ[-1][0] == yesterday
            and occ[-1][1] in ("miss", "unlogged")
        ):
            if row.quit:
                if occ[-1][1] == "unlogged":
                    return Hint(
                        f"Wczoraj nie ma wpisu przy „{row.name}”. Uzupełnij, jeśli pamiętasz, jak było.",
                        row.habit_id,
                    )
                return Hint(
                    f"Wczoraj była wpadka z „{row.name}”. Zdarza się, byle dziś nie było drugiej.",
                    row.habit_id,
                )
            mini = row.minimum_text or "wersja minimalna"
            return Hint(
                f"Wczoraj „{row.name}” nie wyszło. Dziś wystarczy minimum: {mini}.", row.habit_id
            )
    # 3. finish a quota that is running out of days
    for row in view.open_quotas:
        q = row.quota
        if q and q.status == "open" and q.remaining > 0:
            left = (q.period.end - today).days + 1
            if left <= q.remaining + 1:
                return Hint(
                    f"„{row.name}”: brakuje {q.remaining}, a zostało {left} "
                    f"{plural(left, 'dzień', 'dni', 'dni')} do końca okresu.",
                    row.habit_id,
                )
    # 4. focus on the most important open habit
    open_rows = [r for r in view.rows if r.kind == "fixed" and r.state is None and r.weight >= 4]
    if open_rows:
        r = open_rows[0]
        return Hint(f"Najpierw „{r.name}” (priorytet: {PRIORITIES[r.weight].lower()}).", r.habit_id)
    return None


@dataclass
class FriendToday:
    name: str
    done: int
    due: int


def friend_today(loaded: Loaded, name: str, day: date) -> FriendToday:
    """Aggregate counts only: no habit names, so private habits stay private."""
    done = due = 0
    for hid, info in loaded.habits.items():
        v = info.at(day)
        if v is None or not v.active:
            continue
        cls = day_class(info.domain.version_at(day), day)
        if cls != FIXED or loaded.facts.paused(hid, day):
            continue
        due += 1
        done += 1 if loaded.facts.state_on(hid, day) in (FULL, MINIMUM) else 0
    return FriendToday(name, done, due)


def last_slips(s, user_id: int, until: date) -> dict[int, date]:
    """Most recent logged slip (a "missed" entry) per quit habit, on or before ``until``."""
    from sqlalchemy import func, select

    from app import models as m

    return dict(
        s.execute(
            select(m.Entry.habit_id, func.max(m.Entry.local_date))
            .join(m.Habit, m.Habit.id == m.Entry.habit_id)
            .where(
                m.Entry.user_id == user_id,
                m.Habit.kind == "quit",
                m.Entry.state == "missed",
                m.Entry.local_date <= until,
            )
            .group_by(m.Entry.habit_id)
        ).all()
    )


def entry_meta(s, user_id: int, since: date, until: date) -> dict[int, dict[date, dict]]:
    """Revision, note and value per (habit, date) for rows that are about to be shown."""
    from sqlalchemy import select

    from app import models as m

    out: dict[int, dict[date, dict]] = {}
    for e in s.scalars(
        select(m.Entry).where(
            m.Entry.user_id == user_id, m.Entry.local_date >= since, m.Entry.local_date <= until
        )
    ):
        out.setdefault(e.habit_id, {})[e.local_date] = {
            "revision": e.revision,
            "note": e.note,
            "value": e.value,
        }
    return out
