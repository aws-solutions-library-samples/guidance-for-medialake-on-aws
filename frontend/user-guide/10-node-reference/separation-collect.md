# Separation Collect

`separation-collect` · latest **1.0.0** · runs as `lambda`

> Reads a finished source-separation job and turns its result manifest into per-region, per-stem copy/register instructions plus the vocal-stem list the lyrics path transcribes.

Reads a finished source-separation job and turns its result manifest into per-region, per-stem copy/register instructions plus the vocal-stem list the lyrics path transcribes. Place it after Wait For Async Job. It copies nothing and writes no metadata itself: each emitted item is a complete instruction for a downstream Map Items → S3 Copy → Representation Register chain, which keeps every byte movement and every metadata write visible in the pipeline graph. Each item carries its music region's asset-relative offset, because a cropped stem's own timeline starts at zero while the music it came from starts somewhere else in the asset — without the offset every lyric cue and structure boundary in a multi-song asset lands in the wrong place. Also emits the stems manifest URI so structure analysis can reuse these stems rather than demixing again. A skipped upstream (no music detected) yields empty lists, so the fan-out iterates nothing.

Every item also names the separation's producer (null for the internal Demucs endpoint) and job, which Register Stem uses to keep two providers' stems of one asset apart. A provider job succeeds when at least one of its targets completed, so check missing_stems: it lists the targets that failed, and a step that needs a particular stem should fail on it rather than treat the stem as absent. A multi_voice separation's speaker diarization is emitted as diarization, with the offset of the region it describes.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `completion_result` |  | Output of Wait For Async Job for the separation submission (carries the job handle whose metadata holds the asset id and regions). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `stems` |  | output.stem_items (one per region×stem, shaped for S3 Copy + Representation Register, each carrying the producer, jobId and runScoped flag Register Stem builds its identity from), output.vocal_stems for the lyrics path, output.stems_manifest_uri for structure analysis, output.missing_stems for the targets the provider failed, and output.diarization for speaker separation. |
| `failure` |  | Emitted when the job failed or its result manifest is unreadable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | Asset the stems belong to. Defaults to the asset id carried on the job handle. |
| `derivedFromRepresentationId` | Derived From Representation Id | `text` | wired | `` |  | Representation id the stems were separated FROM — the analysis master. Stamped into every emitted stem item as derivedFrom so the registering node can record lineage. Threaded through the item rather than read by that node from its own configuration because the register step runs as a map-items PROCESSOR, and the compiler's ItemSelector puts only {chunk_index, context, map} in scope inside a Map — so $.nodes, and therefore any {{nodes.*}} reference, cannot resolve there. This node is an ordinary DAG node and can resolve it, so it does. Typically {{nodes.<register-master-alias>.output.representation_id}}. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a finished source-separation job and turns its result manifest into |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
