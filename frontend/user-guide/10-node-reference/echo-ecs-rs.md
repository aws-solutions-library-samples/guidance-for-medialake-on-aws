# Echo on Fargate (Rust)

`echo-ecs-rs` · latest **1.0.0** · runs as `ecs_fargate`

> Reference Rust ECS Fargate node.

Reference Rust ECS Fargate node. Runs as a Fargate task whose container ENTRYPOINT is the shared Rust node-middleware ECS adapter — it loads the dispatch event, pumps the task-token heartbeat, runs the handler, and redeems the token via SendTaskSuccess/SendTaskFailure. Demonstrates the long-running (hours, not 15 minutes) container tier for Rust.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Any JSON payload; echoed back unchanged after the task runs. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `success` |  | The context plus its canonical digest, delivered via SendTaskSuccess. |
| `failure` |  | Emitted (SendTaskFailure) with a taxonomy error name when the node fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `timeout_seconds` | Timeout seconds | `number (integer)` | wired |  |  | Wall-clock budget for the Fargate task (parked on the task token). |
| `heartbeat_seconds` | Heartbeat seconds | `number (integer)` | wired |  |  | SendTaskHeartbeat cadence. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reference Rust ECS Fargate node. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
