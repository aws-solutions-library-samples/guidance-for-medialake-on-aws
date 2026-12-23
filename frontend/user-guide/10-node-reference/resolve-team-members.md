# Resolve Team Members

`resolve-team-members` · latest **1.0.0** · runs as `lambda`

Lists the members of one or more teams as user ids.

> Reads the members of up to 50 teams and returns their user ids, de-duplicated. Emails only when asked. More than 500 members fails the step.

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

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data. Team ids arrive through the Team IDs setting. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `members` |  | At least one team was read. Teams that do not exist are listed in missing_team_ids. |
| `not_found` |  | No requested team exists, or no team was given and Fail When Empty is off. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `team_ids` | Team IDs | `array` | either |  | Up to 50 team ids. | The teams to read, 1 to 50 ids. |
| `include_email` | Include Email | `boolean` | config | `false` | Off: only user ids leave this step. | Add each member's email. Off by default: only user ids are passed on. |
| `fail_when_missing` | Fail When Missing | `boolean` | config | `false` | Off: missing teams are listed and the step goes on. | Fail the step when any requested team does not exist. |
| `fail_when_empty` | Fail When No Teams | `boolean` | config | `true` |  | Fail the step when no team is given (the default). Off: the step goes out on Not Found with no members. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Lists the members of up to 50 teams as user ids, de-duplicated, with |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
