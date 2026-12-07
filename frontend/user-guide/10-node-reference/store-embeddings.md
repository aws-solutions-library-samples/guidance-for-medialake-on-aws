# Store Embeddings

`store-embeddings` · latest **1.0.0** · runs as `lambda`

> Writes embedding vectors to the tenant's vector indexes through the vector route layer, routing each embedding family to its own index.

Writes embedding vectors to the tenant's vector indexes through the vector route layer, routing each embedding family to its own index. Marengo returns visual, audio and transcription vectors sharing the same time ranges from one invocation; this node splits them by family rather than writing all of them into one index. Emits the full L3 document — taxonomy, temporal bounds, segmentation, and model plus pipeline provenance — as first-class mapped fields rather than a free-form metadata bag.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `embeddings` |  | The embeddings envelope from 'Generate Embeddings' (execution=sync), or any producer's envelope carrying a vectors ARTIFACT reference when the vectors are too large to travel inline. Wire this OR 'Async Completion', never both. |
| `completion_result` |  | The completion result from 'Wait for Async Job' for an asynchronous embedding job (execution=async). The node fetches the finished job's vectors from the Models Service. Wire this OR 'Embeddings', never both. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `stored` |  | Carries output.asset_id, output.modality, output.vectors_written, output.vectors_deleted, output.unmapped and output.routes — one entry per vector index written, each with its alias, route_id, representation, granularity and per-route counts. PER-ROUTE rather than a single index id because one invocation now writes several corpora, and a consumer needs to know which. |
| `failure` |  | Emitted when a routeAlias does not exist or is not active, a rule points at a route serving a different family, a vector arrives for an unmapped family while onUnmapped is 'fail', a vector's width disagrees with its route's dimension, a segment vector is missing a time bound, a family or scope tag is absent when several were requested, or the Indexes Service rejects the write. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `vectorsArtifact` | Vectors Artifact (override) | `json` | config | `{}` |  | A run-artifact reference ({uri, sha256, total_items}) holding the vectors, for a producer whose vector count is a property of the CONTENT rather than of its own configuration. A Step Functions payload caps at 256 KB and one 384-dim vector record is roughly 5 KB, so an inline batch overflows at about 52 records — 'shot-detect' emits one centroid per shot, so a two-minute video already exceeds it. Leave empty unless the upstream envelope carries more than one artifact: the reference is read off the incoming data automatically. The artifact's rows are SERVICE-ENTRY shaped ({vector, metadata:{startMs,endMs,embeddingOption}}) and NOT pre-keyed, so that key construction stays in this node and all three input paths produce identical keys for the same content. |
| `replaceAssetVectors` | Replace Asset Vectors | `boolean` | config | `true` |  | Delete this asset's existing vectors in the index before writing. Deterministic keys already make a same-shape re-embed idempotent, but segment counts change between model versions — a 12-clip video re-embedded as 9 clips would otherwise leave 3 orphaned clip vectors that keep matching queries forever. Turn off only when appending vectors from a second source to the same asset on purpose. |
| `timeOffsetSeconds` | Time Offset (seconds) | `text` | config |  |  | Seconds added to every clip vector's start and end before it is keyed and stored — places vectors a model timed against a staged clip (one window of a live stream) on the asset's own timeline. A number, or a {{nodes.<id>.output...}} reference to one. Empty = 0. |
| `sliceStartSeconds` | Slice Start (seconds) | `text` | config |  |  | With 'sliceEndSeconds', makes this a SLICE write: clip vectors (after the offset) are clipped to [start, end) on the asset timeline, vectors with no time range or none of it inside are dropped, and keys are built from the clipped range — so windows of one asset never collide and a re-run of a window overwrites its own vectors. The asset's other vectors are kept: 'replaceAssetVectors' does not apply to a slice. A number or a {{nodes...}} reference. |
| `sliceEndSeconds` | Slice End (seconds) | `text` | config |  |  | End of the slice (exclusive) on the asset timeline; see 'sliceStartSeconds'. |
| `metadata` | Extra Filterable Metadata | `keyvalue` | config | `{}` |  | Additional metadata merged onto every vector, filterable at query time. Values may reference upstream data with {{...}}. Keep it small: on S3 Vectors all filterable metadata for one vector must fit in 2 KB, and descriptive text spent here is budget taken from the keys queries actually filter on. |
| `modelId` | Model ID (label) | `text` | config | `` |  | Informational model label stored as filterable metadata on every vector. Recording it is what makes a staged model migration possible without a full re-index: queries can exclude vectors from the old model instead of requiring that all vectors be replaced first. Defaults to the provider model id reported by the embedding step. |
| `modelVersion` | Model Version (label) | `text` | config | `` |  | Informational model version stored as filterable metadata alongside 'Model ID'. |
| `failOnEmpty` | Fail On No Vectors | `boolean` | config | `true` |  | When on (default), an input carrying no vectors fails the node — silently storing nothing is the failure mode that looks like working semantic search until someone searches. When off, the node reports status 'skipped', for a branch where an upstream skip is expected. |
| `routes` | Routing Table | `json` | config | `[]` |  | Which vector index each embedding family goes to. One rule per family: {"representation": "visual", "granularity": "segment", "routeAlias": "video-visual-segment"}. Marengo returns visual, audio and transcription sharing the same time ranges, and each belongs in its own index — this table is what makes that split readable here rather than implied by resolution. Keys are CANONICAL representations, not the provider's option names: visual stays visual, audio stays audio, transcription is stored as 'text', and a fused vector as 'multimodal'. Matched on BOTH keys because a per-clip and a whole-asset vector of the same family are different corpora. Leave EMPTY to resolve the route automatically from the vector's own family — the zero-config path for a single-family pipeline. |
| `onUnmapped` | Unmapped Family | `select` | config | `fail` |  | What to do when a vector arrives for a family the routing table does not list. 'Fail the run' is the default because an unmapped family is data being silently dropped — the write reports success and those vectors are simply not there. Choose 'Skip' for the deliberate case: request the model's default three families and store only two. |
| `timeOffsetMs` | Time Offset (ms) | `text` | config | `` |  | Milliseconds added to every vector's start and end before it is keyed and stored, for vectors made from a CLIP of the asset rather than the asset itself: the model reports times from the clip's start, and the index must hold them in asset time so a hit seeks to the right moment. Usually {{nodes.<trigger>.output.params.item.start_ms}} from a Streaming Transcode clip. Leave blank for vectors made from the whole asset. A whole-asset (scope 'asset') vector cannot carry an offset and fails the node. |
| `segmentationMethod` | Segmentation Method Override | `text` | config | `` |  | Recorded on every stored vector as the segmentation that produced it. Leave BLANK to take it from the upstream Generate Embeddings node, which reports what it actually requested — that is the accurate source, and the reason this field is an override rather than a setting. |
| `carryProducerMetadata` | Carry producer metadata | `boolean` | config | `false` |  | Carry the producer's own per-vector metadata onto the indexed document. OFF by default: the OpenSearch vector mapping is dynamic:strict, so an undeclared field rejects the whole batch rather than riding along, and provider-shaped metadata (shot-detect's shotIndex/shotType) is not curated against it. Set it only for a first-party producer whose fields are declared on the route being written — voice-index-write's speaker_id is the case it exists for, since that is what the voiceprint index is queried on. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes embedding vectors to the tenant's vector indexes through the vector |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
