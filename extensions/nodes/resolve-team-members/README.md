# Resolve Team Members

Lists the members of one or more teams as user ids. Use it to turn a team into people, for
example before a step that needs one entry per person.

The node reads `GET /teams/{id}/members` for each team (up to 50), every page. Members are
de-duplicated across teams, in the order first seen.

- **Emails are off by default.** Each member is `{user_id}`. Turn on **Include Email** to add
  `email`. Names are never passed on.
- **500 members at most.** More than 500, in one team or in all teams together, fails the step.
  The list is never cut short, because a partial list reads as a whole one downstream.
- **Missing teams.** A team that does not exist is listed in `missing_team_ids` and the others
  go on. The step goes out on **Members** when at least one team was read, and on
  **Not Found** when none was. Turn on **Fail When Missing** to fail the step instead.
- **No teams.** An empty **Team IDs** fails the step unless **Fail When No Teams** is off; then
  it goes out on **Not Found**.

Read-only, as the service identity (`pipeline-node`), which holds `teams.members:list`.
