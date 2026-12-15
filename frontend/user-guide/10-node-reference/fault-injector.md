# Fault Injector

`fault-injector` · latest **1.0.0** · runs as `lambda`

> Permanent test node with a fixed, allowlisted failure repertoire: raise one of the six contract error classes, succeed on attempt N (retry-path testing), sleep-then-timeout, or long-sleep for abort…

Permanent test node with a fixed, allowlisted failure repertoire: raise one of the six contract error classes, succeed on attempt N (retry-path testing), fail until redriven (`succeed_after_redrive`: fails the run permanently on the first run, succeeds after a redrive), sleep-then-timeout, or long-sleep for abort testing. Sleep/timeout durations are capped; every activation is auditable through ordinary config history. deterministic=false — excluded from reuse caching. Ungated for now (safety = bounded config + audit + tenant quotas + pipeline authorization).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Passed through unchanged when the configured behavior succeeds. Optional: a Map chunk processor receives its input from the map-run chunk payload, not a canvas edge. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | The upstream payload plus fault-injection bookkeeping |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `behavior` | Behavior | `select` | config |  |  | The fixed allowlisted behavior this node performs. |
| `succeed_on_attempt` | Succeed On Attempt | `number (integer)` | config | `2` |  | For "Succeed on Nth attempt": the 1-based retry that succeeds. |
| `sleep_seconds` | Sleep Seconds | `number (integer)` | config | `10` |  | For the sleep behaviors. |
| `message` | Message | `text` | config | `Injected fault` |  | Optional message carried into the failure or output. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Permanent test node with a fixed, allowlisted failure repertoire: raise one |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
