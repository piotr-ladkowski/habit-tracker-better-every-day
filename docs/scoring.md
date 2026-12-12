# Scoring specification

All scores come from one deterministic module, `app/domain/scoring.py`. It has no database,
clock or HTTP dependency, so every view (Today, Dashboard, Calendar, Analytics, challenges,
exports) produces the same number for the same facts. Rounding happens only when displaying.
The tests in `tests/test_scoring_core.py` and `tests/test_streaks_goals.py` encode every worked
example below.

## Entries and credit

| Entry | Credit `E` | Counts as qualifying `Q` |
|---|---:|---:|
| Full | 1 | 1 |
| Minimum | the habit's minimum credit (default **0.5**, a product choice, set 10-90% per habit) | 1 |
| Missed (an explicit "not today") | 0 | 0 |
| Nothing recorded | 0 | 0, and the day is **unresolved** |

"Missed" and "nothing recorded" are different on purpose. A missed day is a confirmed fact. A day
with no entry is unknown, and unknown data never improves a score or a streak.

## Formulas

```
habit rate        = min(1, E / T)       T = target repetitions in the window
consistency rate  = min(1, Q / T)
Habit Score       = 100 * sum(weight * habit rate)       / sum(weight)
Consistency Score = 100 * sum(weight * consistency rate) / sum(weight)
Team Score        = (Habit Score of A + Habit Score of B) / 2
```

* Weight is the priority (1-5). **A habit contributes its weight once**, however many scheduled
  days it has, so a 7-day habit does not outweigh a once-a-month habit of the same priority.
* If a habit's rules changed inside the window, each version's slice is scored with *that
  version's* weight, target and credit, and slices are combined in proportion to their targets.
  History is never rewritten by a later edit.
* The rate is capped at 1, so extra repetitions beyond a target do not push a score over 100%
  (they are still recorded and shown).
* A window with no due repetitions has **no score** (shown as N/A), never 0% and never 100%.
* Team Score is undefined unless both people have a personal score, and is *final* only when both
  windows are final.

## Worked examples

1. **All Full.** Seven daily Fulls: E = 7, T = 7 → Habit 100%, Consistency 100%.
2. **All Minimum.** Seven Minimums at 50%: E = 3.5 → **Habit 50%**, Q = 7 → **Consistency 100%**.
3. **Mixed week.** 4 Full + 3 Minimum: E = 4 + 3 × 0.5 = 5.5 → **Habit 78.57%**; Q = 7 → **Consistency 100%**.
4. **Weights.** Habit A (priority 5) at 100% and habit B (priority 1) at 0% → (5 × 100 + 1 × 0) / 6 = **83.3%**.
   Missing the important habit costs five times more than missing the small one.
5. **Minimum-credit sensitivity** (the same 4 Full + 3 Minimum week):

   | Minimum credit | Habit Score |
   |---:|---:|
   | 30% | 70.0% |
   | 50% | 78.6% |
   | 70% | 87.1% |

   Reaching an 85% target with this week needs a minimum credit of at least 65%. The default 50%
   and the 85% season target are **product choices**, not scientific constants.

## Schedules and quotas

* **Daily / selected weekdays**: each scheduled, non-paused day is one opportunity, judged by the
  version in force *that day*.
* **Weekly N / monthly N** (flexible quotas): the target for a period is
  `min(eligible, ceil(N * eligible / days_in_period))`, where *eligible* excludes paused days.
  Example: "3 times a week" with a pause covering three days leaves 4 eligible days →
  min(4, ceil(3 × 4 / 7)) = min(4, 2) = **2**.
* A quota is attributed **once, to the period in which it ends**. A report window that cuts through
  a week does not score half of it. Open (current) periods are shown as "in progress" and never scored.
* Within a quota the highest-credit repetitions count first (Full before Minimum).
* Weeks start on the day you choose (Monday by default); months are calendar months. Dates are local
  *activity dates* in your time zone, independent of UTC timestamps, so DST changes never create
  or lose a day.
* A habit that changes between schedule types (for example daily to weekly) classifies each calendar
  day by the version in force that day, so no day is counted twice. Edits to a quota habit take effect
  at the next quota boundary.

## Completeness is separate from success

`completeness = resolved items / due items`. A fixed day is resolved when it has Full, Minimum or
Missed. A closed quota is resolved when it met its target or you confirmed "nothing more happened
that period" in the Weekly Review.

| State | Meaning |
|---|---|
| open | the window includes today or the future |
| incomplete | the window is over but some days or quotas are unresolved. Unresolved items count as zero credit and the figure is labelled provisional |
| final | the window is over and everything due is resolved |
| no data | nothing was due |

Achievements, challenge wins and season results require **final** evidence.

## Pauses

A pause removes days from the denominator for the habits it covers (or all habits). A future or
current pause needs no confirmation. A **retroactive** pause needs explicit confirmation and is
written to the audit log, because it changes history. Removing a pause is audited too.

## Streaks and recovery

* A streak counts consecutive successful occurrences (Full or Minimum). Unscheduled and paused days
  neither extend nor break it.
* A day with nothing recorded does not extend a streak, and unknown evidence is never bridged: the
  run before it and the run after it are not joined. It is *not* a confirmed miss, so it is
  excluded from Comeback Rate until you resolve it. Today, still open, never ends a streak.
* **Comeback Rate** = after a *confirmed* miss, how often the next occurrence succeeded. Unknown
  days are excluded from both numerator and denominator.
* Flexible habits have period streaks: consecutive closed periods that met their target.

## Goals

Goals are scored separately from habits. Numeric goals work in both directions:
`increase`: (current - start) / (target - start); `decrease`: (start - current) / (start - target).
Progress is bounded to 0-100% for display and the raw value is kept. Milestone goals use weighted
milestones. A goal with no data has no progress (N/A). Equal start and target values are handled
explicitly instead of dividing by zero.

## Achievements

No points, levels, currency or leaderboards. Each award has a stable *occurrence key*, so
re-evaluation after a correction is idempotent. Facts that still hold keep their award. If a
correction removes the facts, the award is *invalidated* (kept in the audit trail, hidden from the
UI), and revived if the facts return. A broken streak never removes an award for a run that
really happened.

| Id | Name (Polish UI) | Scope | Rule |
|---|---|---|---|
| first_step | Pierwszy krok | habit, once | the first Full or Minimum |
| on_fire | W rytmie | habit, repeatable | 7 consecutive successes (each separate run once) |
| comeback | Powrót | habit, repeatable | a success after a confirmed miss |
| foundation | Fundament | habit, once | 30 qualifying repetitions |
| level_up | Nowy poziom | person, repeatable | a record, final weekly Habit Score after at least 4 earlier weeks |
| power_duo | Duet | team, repeatable | both people at 85% or more in a final week |
| locked_in | Pewniak | habit, once | a priority-5 habit done in full for 4 consecutive weeks |
| milestone | Kamień milowy | person, repeatable | a completed goal milestone |
| consistency_master | Mistrz regularności | person, repeatable | 6 consecutive final weeks at 90% Consistency or more |
| season_complete | Sezon ukończony | person, repeatable | a finished season with at least 80% completeness |

Thresholds are product choices.
