# Privacy rules

The app has two people. What each can see is decided by explicit rules, not by hiding things in the UI.

| Data | Owner sees | The other person sees |
|---|---|---|
| Habit names, rules, entries, notes, history | all | **never**, except a *common* habit you both linked (name of the common habit and its score only), and only if the other person's version is marked shared |
| Aggregate scores (Habit, Consistency, Team) | all | only if the owner leaves "share scores" on |
| Private habits | all, and they count in the owner's aggregate scores | never visible by name or detail |
| Check-ins (mood, energy, notes) | all | **never** |
| Weekly review answers | all | only after you finish *and* tick "share", and withdrawn if you reopen it as a draft |
| Goals | all | only goals marked shared (title and progress) |
| Achievements | own, and team ones | team achievements (earned by both of you). Personal achievements are shown only to their owner |
| Exports (CSV, JSON) | own data only | n/a |

Because a private habit still counts in your aggregate score, your aggregate can reflect things
the other person cannot see. That is deliberate: hiding a habit should not let you game a shared figure.

## What leaves the app

Nothing is sent to third parties. There is no analytics, no CDN, no web fonts, no external scripts.
Traces, logs and metrics carry only allowlisted technical fields. Never emails, names, habit names,
notes, scores, ids, cookies, tokens, raw URLs or query strings (tested with synthetic secrets across
logs, spans and metrics).

## Retention and deletion

Data stays until you delete it. Archiving a habit keeps its history. Corrections keep an audit
trail (`entry_events`). Personal export: `/export/habits.csv` and `/export/data.json`, or
`python -m app.cli export-user`. Deleting a person's data entirely is an operator action on the
database and backups, which must be repeated for off-cluster copies.
