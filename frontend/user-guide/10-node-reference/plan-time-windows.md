# Plan Time Windows

`plan-time-windows` · latest **1.0.0** · runs as `lambda`

> Splits a long timeline into bounded windows and emits them as 'items', the list the Map Items node fans out over.

Splits a long timeline into bounded windows and emits them as 'items', the list the Map Items node fans out over. Use it wherever a stage cannot process a whole asset in one invocation: a Lambda wall is 900 s and this deployment's ASR runs at a real-time factor of 1.121, so one invocation fits about 803 s of audio. Modality-agnostic — it plans a timeline, not audio — so the same node serves transcription, VAD, video analysis or any series that has to be processed in parts.

### Inputs

- `input` — any. Carries the regions or the duration to plan over.

### Outputs

- `items` — any. items: [{index, start, end, extent_sec, regions?}] plus window_count and oversized_windows. 'items' is the name Map Items reads by default, so the two compose with no configuration between them.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Carries the regions or the duration to plan over. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | items: [{index, start, end, extent_sec, regions?}] plus window_count and oversized_windows. 'items' is the name Map Items reads by default, so the two compose with no configuration between them. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mode` | Mode | `text` | config | `regions` |  | 'regions' groups whole regions so each window's extent stays within the budget and never splits one — required when a partial unit yields a plausible wrong answer rather than an error, which is true of any decoder. 'fixed' divides [0, duration] arithmetically, so a boundary can land inside anything; use it only when the consumer is position-independent (a VAD reading raw audio). m2cv6 uses both: fixed at 720 s for VAD, region grouping at 360 s for transcription. |
| `windowSeconds` | Window budget (seconds) | `number` | config |  |  | Maximum EXTENT of one window, in seconds — the span the consumer has to load and traverse, gaps included. Not summed region duration: budgeting on that would let a handful of brief regions spread over an hour pass a 360 s budget. |
| `overlapSeconds` | Overlap (seconds) | `number` | config | `0` |  | Extends each window's end past its boundary in 'fixed' mode, so consecutive windows share that much timeline. Default 0, matching m2cv6's exact boundaries. Overlap makes the consumer's job easier and the MERGE harder, so it is off unless a consumer's output near an edge is genuinely unreliable. |
| `regionsPath` | Regions path | `text` | config | `regions` |  | Dot path to the region list in the primary input ('regions' mode). |
| `regions` | Regions (reference) | `text` | config |  |  | The region list as a whole-value reference, preferred when the producer is not this node's primary upstream. An unresolved reference is REFUSED rather than treated as empty, which would plan one window covering nothing. |
| `durationSeconds` | Duration (seconds) | `number` | config |  |  | Timeline length for 'fixed' mode. |
| `durationPath` | Duration path | `text` | config | `duration_seconds` |  | Dot path to the duration in the primary input ('fixed' mode). |
| `splitOversized` | Split oversized regions | `boolean` | config | `false` |  | When a single region exceeds the budget, cut it at the budget instead of emitting one oversized window. The cut lands MID-CONTENT, which is the thing 'regions' mode exists to avoid — so this is off by default and is a deliberate trade of a seam for a failure. Needed for continuously-speaking assets: a 30-minute monologue with no pause the segmenter can see is ONE region, and no amount of grouping bounds it. Windows carrying a seam are reported in seamed_windows, and overlapSeconds gives the consumer context either side of the cut. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Splits a long timeline into bounded windows and emits them as 'items', the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
