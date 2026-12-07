# Generate Items

`generate-items` · latest **1.0.0** · runs as `lambda`

> Deterministic test-item generation for exercising Map/Reduce and playback end-to-end.

Deterministic test-item generation for exercising Map/Reduce and playback end-to-end. Produces a bounded array of synthetic items (count + serialized-byte caps enforced); optional burst mode packs sub-second timestamps to stress event ordering ties.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Any upstream output (content unused; presence drives execution order). Optional: a Map chunk processor receives its input from the map-run chunk payload, not a canvas edge. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | The generated item array under 'items', plus item_count |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `count` | Item Count | `number (integer)` | config |  |  | How many synthetic items to generate. |
| `seed` | Seed | `number (integer)` | config | `0` |  | Deterministic seed — the same seed yields the same items. |
| `burst_mode` | Burst Mode | `boolean` | config | `false` |  | Pack timestamps sub-second so many items share a wall-clock second. |
| `item_bytes` | Item Size (bytes) | `number (integer)` | config | `0` |  | Pad each item to roughly this size. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Deterministic test-item generation for exercising Map/Reduce and playback |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
