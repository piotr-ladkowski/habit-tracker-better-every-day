"""Compose the Dashboard from the same facts and scoring used everywhere else."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.deps import Ctx
from app.domain.scoring import team_score
from app.services import achievements as ach_svc
from app.services import challenges as ch_svc
from app.services import goals as goal_svc
from app.services import insights, reports, reviews
from app.services import seasons as season_svc
from app.services.loader import Loaded, load_user


@dataclass
class Focus:
    text: str
    link: str | None = None
    link_label: str | None = None


@dataclass
class CommonRow:
    name: str
    mine: tuple[float | None, float | None]
    theirs: tuple[float | None, float | None] | None


@dataclass
class Dashboard:
    window: reports.Window
    me: reports.PersonResult
    friend: reports.PersonResult | None
    friend_hidden: bool
    team: float | None
    team_change: float | None
    team_final: bool
    series: list[tuple[str, float | None, float | None, float | None]] = field(default_factory=list)
    challenges: list = field(default_factory=list)
    goals: list = field(default_factory=list)
    friend_goals: list = field(default_factory=list)
    goal_score: float | None = None
    records: reports.Records | None = None
    awards: list = field(default_factory=list)
    award_names: dict = field(default_factory=dict)
    focus: Focus | None = None
    common: list[CommonRow] = field(default_factory=list)
    season: m.Season | None = None
    season_week: int | None = None
    season_phase: tuple[str, str] | None = None
    comebacks: tuple[int, int] = (0, 0)
    streak_summary: tuple[str, int] | None = None


def _comeback_totals(loaded: Loaded) -> tuple[int, int]:
    from app.domain import streaks

    ok = total = 0
    for info in loaded.habits.values():
        a, b = streaks.comeback_counts(streaks.occurrences(loaded.facts, info.domain))
        ok, total = ok + a, total + b
    return ok, total


def build(db, ctx: Ctx, key: str, custom: tuple[date, date] | None) -> Dashboard:
    ach_svc.reconcile_if_dirty(db, ctx.today)
    with db.read() as s:
        season = season_svc.current_season(s, ctx.today)
        win = reports.resolve_window(
            key if (key != "season" or season) else "week",
            ctx.today,
            ctx.week_start,
            custom,
            (season.start_date, season.end_date) if season else None,
        )
        me_loaded = load_user(s, ctx.user.id, ctx.today, ctx.week_start)
        me = reports.person_result(me_loaded.facts, win, ctx.week_start)
        friend_res = None
        friend_loaded = None
        hidden = False
        if ctx.friend:
            if ctx.friend.share_scores:
                friend_loaded = load_user(s, ctx.friend.id, ctx.today, ctx.friend.week_start)
                friend_res = reports.person_result(friend_loaded.facts, win, ctx.friend.week_start)
            else:
                hidden = True
        team = (
            team_score(me.score.habit_score, friend_res.score.habit_score) if friend_res else None
        )
        prev_team = (
            team_score(me.prev.habit_score, friend_res.prev.habit_score)
            if friend_res and me.prev and friend_res.prev
            else None
        )
        team_change = team - prev_team if team is not None and prev_team is not None else None
        team_final = bool(friend_res and me.score.is_final and friend_res.score.is_final)

        d = Dashboard(win, me, friend_res, hidden, team, team_change, team_final)
        # joint weekly trend (12 weeks): mine, friend's and the Team Score of equal weeks
        mine_s = reports.weekly_series(me_loaded.facts, 12, ctx.week_start)
        fr_s = (
            reports.weekly_series(friend_loaded.facts, 12, ctx.friend.week_start)
            if friend_loaded
            else None
        )
        for i, p in enumerate(mine_s):
            fv = fr_s[i].score.habit_score if fr_s else None
            tv = team_score(p.score.habit_score, fv) if fr_s else None
            d.series.append((p.label, p.score.habit_score, fv, tv))
        d.records = reports.records(me_loaded, mine_s)
        d.comebacks = _comeback_totals(me_loaded)
        # challenges: active ones with live status
        ids = [
            c
            for (c,) in s.execute(
                select(m.ChallengeParticipant.challenge_id).where(
                    m.ChallengeParticipant.user_id == ctx.user.id
                )
            )
        ]
        for ch in s.scalars(
            select(m.Challenge).where(
                m.Challenge.id.in_(ids or [-1]), m.Challenge.status == "active"
            )
        ):
            d.challenges.append((ch, ch_svc.evaluate_challenge(s, ch, ctx.today)))
        # goals
        mine = list(
            s.scalars(
                select(m.Goal)
                .where(m.Goal.user_id == ctx.user.id, m.Goal.status == "active")
                .order_by(m.Goal.weight.desc(), m.Goal.title)
                .limit(20)
            )
        )
        d.goal_score = goal_svc.goal_score_for(mine, ctx.today)
        d.goals = [(g, goal_svc.progress_of(g)) for g in mine[:3]]
        if ctx.friend:
            theirs = s.scalars(
                select(m.Goal)
                .where(
                    m.Goal.user_id == ctx.friend.id,
                    m.Goal.visibility == "shared",
                    m.Goal.status == "active",
                )
                .order_by(m.Goal.weight.desc())
                .limit(2)
            )
            d.friend_goals = [(g, goal_svc.progress_of(g)) for g in theirs]
        d.awards = ach_svc.list_awards(s, ctx.user.id, 6)
        d.season = season
        if season:
            d.season_week = max(
                1,
                min(
                    (ctx.today - season.start_date).days // 7 + 1, season.settings.get("weeks", 12)
                ),
            )
            d.season_phase = season_svc.season_phase(
                d.season_week, season.settings.get("weeks", 12)
            )
        d.common = _common_rows(s, ctx, me_loaded, friend_loaded, win)
        d.focus = _focus(ctx, me_loaded, me, win)
    return d


def _common_rows(s: Session, ctx: Ctx, me: Loaded, fr: Loaded | None, win: reports.Window):
    rows: list[CommonRow] = []
    if fr is None:
        return rows
    mine = {
        i.row.common_habit_id: i
        for i in me.habits.values()
        if i.row.common_habit_id and not i.row.archived_at
    }
    theirs = {
        i.row.common_habit_id: i
        for i in fr.habits.values()
        if i.row.common_habit_id and not i.row.archived_at
    }
    for cid in sorted(set(mine) & set(theirs)):
        a, b = mine[cid], theirs[cid]
        if b.latest().visibility != "shared":
            continue  # a private habit is never published through a shared template/link
        wa = reports.score_window(me.facts, win.start, win.end, {a.id}).habits.get(a.id)
        wb = reports.score_window(fr.facts, win.start, win.end, {b.id}).habits.get(b.id)
        name = s.get(m.CommonHabit, cid).name
        rows.append(
            CommonRow(
                name,
                (wa.habit_rate if wa else None, wa.consistency_rate if wa else None),
                (wb.habit_rate if wb else None, wb.consistency_rate if wb else None),
            )
        )
    return rows


def _focus(ctx: Ctx, me: Loaded, res: reports.PersonResult, win: reports.Window) -> Focus | None:
    un = reviews.unresolved_for(me, ctx.today - timedelta(days=13), ctx.today - timedelta(days=1))
    if un.days or un.quotas:
        n = len(un.days) + len(un.quotas)
        return Focus(
            f"Masz {n} niepotwierdzonych pozycji z ostatnich dni. Uzupełnienie ich da pełny obraz, a brakujące dane niczego nie poprawiają.",
            "/review",
            "Przejdź do przeglądu",
        )
    worst = None
    for hid, st in res.score.habits.items():
        if st.target >= 3 and st.habit_rate is not None:
            info = me.habits[hid]
            w = info.current(ctx.today).weight
            if w >= 3 and (worst is None or st.habit_rate < worst[1]):
                worst = (hid, st.habit_rate)
    if worst and worst[1] < 0.7:
        info = me.habits[worst[0]]
        v = info.current(ctx.today)
        miss = insights.recent_misses(me.facts, worst[0], info)
        tips = insights.suggestions_after_misses(v.name, v.minimum_text, miss)
        text = f"Do poprawy: „{v.name}” ({worst[1] * 100:.0f}% w tym okresie)."
        text += " " + (tips[1] if len(tips) > 1 else "Spróbuj dziś wersji minimalnej.")
        return Focus(text, f"/habits/{worst[0]}", "Dopracuj plan nawyku")
    return None
