# Update Asset Metadata

`update-asset-metadata` · latest **1.0.0** · runs as `lambda`

> Writes governed metadata at one of three grains, chosen with the 'grain' selector.

Writes governed metadata at one of three grains, chosen with the 'grain' selector. 'asset' performs the versioned, gated scope-owner write (immutable MetaVersion + production/candidate alias) into an asset-whole namespace. 'segments' writes a whole timeline lane from EITHER an inline list (itemsSourcePath) OR a run artifact manifest reference (itemsSourceUri) — exactly one of the two: a list of {timeRange, payload} items becomes a new VERSION of a segment-grain namespace, validated strictly against the namespace's bound schema (any invalid segment rejects that batch with every failure named) and made visible by a single atomic alias flip — a single segment is simply a batch of one. An artifact holding more than the route's 1,000-item / 5 MB per-call cap is written as a bounded assembly: the first chunk allocates the version, later chunks echo it, and one commit publishes the lot, so a mid-stream failure leaves the previous lane version live and publishes nothing. 'representation' updates a representation's technical metadata (targeting by literal representationId or by resolving a purpose), optionally also persisting it as an embedded standards block (with `embedStandard`: the Schema blocks whose fields name a raw tag of that standard, such as `mediainfo` or `exif`, have their named fields filled from it on the same row, and the source file's values show as the asset's global metadata). Namespaces are picked from the Schema Service's live namespace registry, filtered to the chosen grain. Every write carries createdByRunId = node_run_id (verified server-side; test/draft runs are forced candidate) and the step output surfaces {version, alias, gateReason} so operators see which writes were held from production and why. This node is one of exactly two nodes permitted to write scope-owner metadata (with update-entity-metadata) — enforced by the packaging lint.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry asset_id, metadata fields reachable via sourcePath, the items list reachable via itemsSourcePath, or (for a bulk producer) the {artifact: {uri, total_items, parts, sha256}} reference wired into itemsSourceUri. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `metadata_updated` |  | Write result for the chosen grain. asset_updated surfaces {namespace, meta_version, alias, held_candidate, gate_reason, compliance_status, validation_errors}; segments_written surfaces {namespace, version, alias, segment_count, segment_ids, chunk_count, assembled, committed, gate_reason, held_candidate, validation_errors} — 'assembled' is true when the item set needed more than one call and 'chunk_count' says how many; representation_updated surfaces {representation_id, technical_changed}. All three keys are always present, null when that grain was not chosen — an absent key would be substituted into a downstream template as literal '{{...}}' text. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | The asset to update. Supports {{assets.*}} pre-flight expressions. If absent, falls back to inputs.data.detail.asset_id then inputs.data.asset_id. |
| `grain` | Grain | `select` | config | `asset` |  | What this step writes. 'Asset' targets an asset-whole namespace; 'Segments' publishes a new version of a timeline lane (one segment is a batch of one); 'Representation' updates technical metadata on one representation. |
| `namespace` | Namespace | `select` | config |  |  | The asset-whole namespace to write, from the Schema Service registry. Its bound schema governs validation; its write mode decides whether the write lands at production or is held candidate. |
| `segmentsNamespace` | Timeline Namespace | `select` | config |  |  | The segment-grain namespace (the timeline lane, e.g. audio.transcript, structure.shots or appearances.people) this step publishes a new version of. Picked from the Schema Service registry filtered to grain=segment; the bound schema validates every item, including the platform-injected OTIO timerange. |
| `itemsSourcePath` | Items Source Path (inline list) | `text` | config |  |  | Dot-path into inputs.data resolving to the LIST of segments to write — each item {timeRange: {start_time, duration}, payload: {...}, id?}. Use this when the producer's output is small enough to travel in the Step Functions payload (a transcript's cues). Provide this OR 'itemsSourceUri', never both. The list is the whole new version of the lane (lane-grained authorship): any invalid item rejects the entire batch with every failure named, and nothing is written. |
| `itemsSourceUri` | Items Source Artifact (bulk) | `text` | config |  |  | Run artifact manifest reference for a bulk producer — wire {{nodes.<producer>.output.artifact.uri}} (or the whole artifact block, which additionally checksum-verifies the manifest). Use this when the item set cannot cross a Step Functions payload: 7,327 face detections exceed the 256 KB limit outright. The node streams the artifact's parts, verifies every checksum, and writes the lane as a bounded assembly under the route's 1,000-item / 5 MB per-call cap — one commit publishes it, so a corrupt or truncated artifact fails the step with the previous lane version still live. Provide this OR 'itemsSourcePath', never both. |
| `commit` | Commit (publish this call) | `boolean` | config | `true` |  | When true (default), the version is published by one atomic alias flip — as far as the namespace's write mode allows (a gated/review namespace lands at candidate). For a multi-chunk artifact assembly this is the single commit after the last chunk stages. When false, rows are staged as an open assembly for a later commit. |
| `publishMode` | Publish Mode | `select` | config | `publish` |  | Segments grain: 'publish' (default) lets the lane's write mode decide; 'propose' holds the version for review beside every other producer's proposal, so several pipelines can write one lane and be compared and promoted (A/B). |
| `producerLabel` | Producer Label | `text` | config |  |  | How a person reads the METHOD that wrote this lane version ("Pegasus persona", "Transcript + Claude"). Presentation only: the version's provenance stamp (verified writer run, generation contributions) is what tells producers apart, and nothing groups, promotes or authorizes by this label. |
| `skipIfEmpty` | Skip When No Segments | `boolean` | config | `false` |  | When the items source resolves to an empty set, record a no-op (segments_written.gate_reason = 'skipped_empty_items') instead of failing the step. Turn on when the upstream producer legitimately emits zero items — e.g. a transcribe step on a music bed finds no speech and skips, or a face pass over a landscape shot writes a zero-item artifact. Off by default because a version is a complete lane: publishing nothing would be a delete, and an unexpectedly empty source usually means a broken wire that should be seen. |
| `passThroughInput` | Pass The Input On | `boolean` | config | `false` |  | Also output the data this step received, with the write result laid over it. Turn on when steps after this one need the data of the step before it, for example several lanes written after a routing step. Off by default: the output is the write result only. |
| `timeOffsetSeconds` | Time Offset (seconds) | `text` | config |  |  | Seconds added to every item's start before it is written — places items a producer timed against a clip (a transcript of one window of a live stream) on the asset's own timeline. A number, or a {{nodes.<id>.output...}} reference to one. Empty = 0. |
| `sliceStartSeconds` | Slice Start (seconds) | `text` | config |  |  | With 'sliceEndSeconds', makes this a SLICE write: items (after the offset) are clipped to [start, end) on the asset timeline, and the lane keeps every published item that starts outside the slice — so a live producer publishes one window at a time without replacing the windows before it. A re-run replaces only its own slice; an empty slice still clears it. One committed call of at most 1000 items; the lane's write mode must publish. A number or a {{nodes...}} reference. |
| `sliceEndSeconds` | Slice End (seconds) | `text` | config |  |  | End of the slice (exclusive) on the asset timeline; see 'sliceStartSeconds'. |
| `metadata` | Static Metadata | `json` | config |  |  | Static metadata fields for the namespace. Merged under sourcePath values (sourcePath wins on collision). |
| `sourcePath` | Source Path | `text` | config |  |  | Dot-path into inputs.data whose dict value is merged over the static metadata — how an upstream step's output becomes this namespace's value. A path resolving to something other than a dict is a named error, never a silent empty write. |
| `confidence` | Confidence | `number` | config |  |  | Producer-declared confidence signal (0-1) consumed by the 'gated' write mode's threshold. |
| `writeModeOverride` | Write Mode Override | `select` | config |  |  | Per-node write-mode override (precedence: namespace default <- this override). Test/draft runs are forced candidate server-side regardless. |
| `representationId` | Representation ID | `text` | config |  |  | Literal representation id to update. Provide this OR 'purpose'. |
| `purpose` | Purpose | `text` | config |  |  | Purpose string resolved to a representation via find_representation (e.g. viewing_proxy, thumbnail, audio_stem). Provide this OR 'representationId'. |
| `technical` | Static Technical Metadata | `json` | config |  |  | Static technical metadata fields. Merged under technicalSourcePath values. |
| `technicalSourcePath` | Technical Source Path | `text` | config |  |  | Dot-path into inputs.data whose dict value is merged over the static technical metadata. |
| `embedStandard` | Embed As Standard | `text` | config |  |  | When set (e.g. 'mediainfo', 'technical', 'exif'), the merged technical payload is ALSO persisted as an embedded standards block for the representation at its current version (Embedded tab). |
| `embedOnly` | Embed Only | `boolean` | config | `false` |  | When true, the payload is stored only as the embedded standards block named by 'Embed As Standard' and the representation's own technical metadata is left as it is. Use it for raw tags such as EXIF. |
| `fail_on_invalid` | Fail on Invalid | `boolean` | config | `true` |  | When true (default), a metadata schema validation rejection raises and fails the step. When false, the rejection (with every failure named) is recorded in the step output and the run continues. |
| `complianceStatus` | Compliance Status | `select` | wired |  |  | Producer-declared compliance signal (grain=asset); can only make the write stricter, never launder it. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes governed metadata at one of three grains, chosen with the 'grain' |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
