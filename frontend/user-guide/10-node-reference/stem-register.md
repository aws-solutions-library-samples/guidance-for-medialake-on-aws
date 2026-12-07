# Register Stem

`stem-register` · latest **1.0.0** · runs as `lambda`

> Copies one separation stem into the managed Derived plane and registers it as a derived representation (audio-intelligence B3).

Copies one separation stem into the managed Derived plane and registers it as a derived representation. Runs as the processor of a map-items fan-out over separation-collect's stem_items, one stem per invocation. Exists because the copy+register pair it replaces cannot run under a Map: s3-copy and representation-register both read assetId/sourceUri from their own static configuration and declare no write_scope, so they are Map-INELIGIBLE (undeclared defaults to shared_resource and is rejected fail-closed), and a Map processor's configuration cannot carry a runtime {{nodes.*}} reference either -- the compiler's ItemSelector threads only {chunk_index, context, map} into the iterator, so $.nodes is not in scope. This node therefore takes every per-stem value from the chunk item instead of from configuration, which is what makes it safe to fan out: each invocation writes only its own identity-addressed representation prefix, so write isolation is a property of the data rather than a promise. Lineage rides in the item as derivedFrom, stamped by separation-collect, for the same reason.

A stem's identity includes its producer when the item names one, so AudioShake's vocals and the internal Demucs endpoint's vocals of the same asset are two representations rather than versions of one; a consumer that wants "the vocals" chooses a producer. Speaker tracks are also identified per job, because speaker numbering only holds within one job. A stem without a producer (Demucs) is identified without one. Pair it with Separation Collect.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The map-items chunk document holding exactly one separation-collect stem item. A producer on the item (set by separation-collect) gives the stem a producer-qualified identity, so two providers' stems of one asset register side by side |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | The registered representation id, purpose and managed destination for this stem |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |
| `contentType` | Content Type | `text` | wired | `audio/wav` |  | Content type stamped on the copied object. The separation container writes WAV, which is also what the structure and lyrics stages read. |
| `componentFormat` | Component Format | `text` | wired | `wav` |  | Component format recorded on the registered representation. Must describe the bytes the model actually wrote -- it is what a downstream reader dispatches on. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Copies one separation stem into the managed Derived plane and registers it as |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
