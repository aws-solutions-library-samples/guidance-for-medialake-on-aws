# Schedule Trigger

`schedule-trigger` · latest **1.0.0** · runs as `eventbridge`

> Triggers a pipeline on a recurring schedule using EventBridge cron expressions. Adds custom trigger payload overrides and concurrent execution limits.

Triggers a pipeline on a recurring schedule using EventBridge cron expressions. Adds custom trigger payload overrides and concurrent execution limits.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when the schedule fires |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `cron_expression` | Cron Expression | `text` | config | `` |  | EventBridge cron expression (e.g. cron(0 12 * * ? *)) |
| `timezone` | Timezone | `select` | config | `UTC` |  | Timezone for the schedule |
| `start_date` | Start Date | `text` | config | `` |  | Optional ISO 8601 datetime. Schedule won't fire before this time. |
| `end_date` | End Date | `text` | config | `` |  | Optional ISO 8601 datetime. Schedule stops firing after this time. |
| `payload_override` | Payload Override | `json` | config | `{}` |  | Optional JSON payload merged into the trigger event |
| `max_concurrent_executions` | Max Concurrent Executions | `number (integer)` | config | `0` |  | Skip firing if this many executions are already in flight. 0 disables the limit. |
| `enabled` | Enabled | `boolean` | config | `true` |  | Whether the schedule is active |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Triggers a pipeline on a recurring schedule using EventBridge cron |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
