# Send Notification

`send-notification` · latest **1.0.0** · runs as `lambda`

Sends an in-app message to people and teams as the pipeline.

> Sends an in-app message to named people, teams and the person who started the run. Held to the tenant's recipient limit; a retried step sends no second message.

Sends an in-app message to people and teams as the pipeline. "Tell the review team when a
batch is archived" or "tell me when my upload is processed" becomes a step.

The node makes one `POST /notifications/send` call per step **as the `pipeline-node`
service identity**. The message type is `pipeline_message`, so each person can turn pipeline
messages off in their own preferences; they show up under `filtered`.

### Who gets it

- `users`: user ids.
- `teams`: team ids. The Notifications Service expands each team to its members and sends
  once per person, however many lists name them. **An unknown team id adds nobody and raises
  no error**: a typo looks like success with fewer people reached. Check `counts`.
- `notify_run_starter`: also the person who started the run. When an event started it
  (a schedule, an upload) there is no such person: the node skips it and says
  `run_starter: skipped_no_starter` on its output. If nobody else is named, the step fails
  with that reason and is not retried.

Each person gets one outcome: `delivered`, `filtered` (they turned pipeline messages off) or
`not_found` (no such user, an inactive member, or another tenant).

### Recipient limit

The most people one step may reach is the tenant setting
`pipelineMaxNotificationRecipients` (default 50, at most 200), changed with
`PATCH /tenants/{id}/settings`. `max_recipients` can only lower it. The count is taken
after teams are expanded, so the service checks it: over the limit the step fails
(`RECIPIENT_LIMIT_EXCEEDED`), is not retried, and nobody got the message. If the tenant
setting cannot be read, the step fails and nothing is sent.

### Link

`action_url` must be an in-app path that starts with one `/`, such as `/assets/<id>`.
A full URL, `//host` or a path with a scheme fails the step. Empty links to
the page of the run's asset (`/assets/<id>`), or to nothing when the run has no asset.

### Retries

The message carries an `idempotencyKey` built from the execution and the step. A retried or
redriven step gives each person the one message they already have. A new run sends again.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Any upstream output; wire values into the title, body or recipients with {{...}} references. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `sent` |  | Who got the message, who turned pipeline messages off, and who was not found. |
| `failure` |  | Emitted when there is no recipient, the recipient limit is exceeded, or the send is refused. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `users` | Users | `array` | either |  | User ids to send the message to. | User ids to notify. |
| `teams` | Teams | `array` | either |  | Team ids. Each team's members get the message. | Team ids; each team is expanded to its members. An unknown team adds nobody. |
| `notify_run_starter` | Notify Run Starter | `boolean` | config | `false` | Also send to the person who started the run, if a person did. | Also send to the person who started the run. Skipped when an event started it. |
| `title` | Title | `text` | config |  | The message title. | The message title, 1 to 500 characters. |
| `body` | Message | `textarea` | config |  | The message text. | The message text, 1 to 5000 characters. |
| `priority` | Priority | `select` | config | `normal` | Low stays in the inbox; high always pops up. | low: inbox only. normal: the type's default. high: always shows a toast. |
| `action_url` | Link | `text` | config |  | In-app path to open, starting with one /. Empty: the run's asset page. | An in-app path the message opens, such as /assets/<id>. Empty: the run's asset page. |
| `group_key` | Group Key | `text` | config |  | Messages with the same key are grouped together. | Messages with the same key are grouped in the inbox. |
| `max_recipients` | Max Recipients | `number (integer)` | config |  | Most people one step may reach. Can only lower the tenant limit. | Most people one step may reach, after teams are expanded. Can only lower the tenant limit. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Sends an in-app message to people, teams and the person who started the run, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
