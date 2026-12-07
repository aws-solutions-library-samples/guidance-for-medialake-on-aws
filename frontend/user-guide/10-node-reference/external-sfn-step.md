# External State Machine

`external-sfn-step` · latest **1.0.0** · runs as `task_token`

> Invoke a Step Functions state machine in the tenant's own AWS account. Targets must be registered via the Integration Service; free-form ARN entry is prohibited.

Invoke a Step Functions state machine in the tenant's own AWS account. Targets must be registered via the Integration Service; free-form ARN entry is prohibited.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Input |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | Result |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `target_registration_id` | State Machine | `select` | config |  |  | The state machine to invoke, chosen by name from those in this AWS account plus any target an administrator registered explicitly. Saving the pipeline registers the selection and grants this platform permission to start that one machine and nothing else; an administrator can revoke it afterwards, which removes it from this list. The list is fetched on your behalf, so choosing never requires integration permissions and never exposes an ARN. |
| `input_template` | Input Template | `json` | config |  |  | JSON sent to the external state machine. {{asset_id}} and {{uri}} are rendered node-locally by this step from the upstream output — they are NOT the generic {{nodes.*}} variable syntax and must not be rewritten into it. |
| `input_staging` | Input Staging | `json` | config |  |  | Optionally copy the referenced input object into a bucket the target can read, since targets run under their own role and usually cannot read Media Lake's private buckets. Keys: source_pointer (dot-path to the s3:// URI, default input.s3uri), destination_bucket (staging is enabled only when set), destination_prefix. The copy uses this node's role; the target is never modified. |
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `900` |  | Maximum time to wait for external completion. |
| `heartbeat_seconds` | Heartbeat (seconds) | `number (integer)` | config | `1200` |  | Task-token heartbeat window. Must exceed the stale-job sweeper cadence (15 min) so long external runs are kept alive. |
| `validate_output` | Validate Output | `boolean` | config | `true` |  | Validate the external machine's result as untrusted input. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Invoke a Step Functions state machine in the tenant's own AWS account. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
