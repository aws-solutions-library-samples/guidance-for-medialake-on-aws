# Shot Detect

`shot-detect` · latest **1.0.0** · runs as `lambda`

> Folds the embedding fan-out into the video.shots lane (PersonaIdentity).

Folds the embedding fan-out into the video.shots lane. Reads the map MANIFEST rather than the map's output, because map-items keeps per-chunk outputs out of its own output — the same route face-track uses for face-detect's windows. Reassembly is by global coarse index, never by arrival order: every distance is between CONSECUTIVE frames, so a single misordering does not error, it invents boundaries where the sequence jumped and misses the real ones. Then runs the full algorithm — peak absorption (one boundary per cut rather than a cluster of one-frame shots), fade and drift splits (a dissolve never crosses the frame-to-frame threshold at all), sync-pop and flash-frame healing, the short-shot merge with its runaway guard, centroids and recurrence grouping — and emits the lane rows plus a sibling centroid-embeddings artifact for store-embeddings. The 384-d centroid is deliberately NOT on the lane row: a segment row is not a vector store.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `embed_manifest` |  | The map-items manifest from the shot-embed fan-out, plus shot-plan's frame_stride and source_fps. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `shots` |  | shots is the {uri, total_items, sha256} reference to the video.shots lane rows for update-asset-metadata's itemsSourceUri. centroids is the sibling 384-d embeddings artifact for store-embeddings. shot_boundaries is the comma-separated source frame numbers face-plan's shotBoundaries field already accepts, so the face pipeline consumes this lane with no adapter node. |
| `centroids` |  | The per-shot 384-d centroid embeddings as a run-artifact reference, plus the asset id and modality, ready for 'Store Embeddings'. A separate handle from the lane because is explicit that a segment row is not a vector store. Rows are service-entry shaped and NOT pre-keyed, so store-embeddings builds the keys and all its input paths agree. Typed 'data' rather than a vector-specific type because store-embeddings' own embeddings input is 'data'. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mapManifestUri` | Map Manifest URI | `text` | config |  |  | The map-items manifest listing every shot-embed chunk artifact. A manifest with zero chunks is a wiring fault and fails: shot-plan never emits an empty plan, so publishing a single-shot lane for a two-hour programme would be worse than failing. |
| `frameStride` | Frame Stride | `number (integer)` | config |  |  | Coarse-grid stride from shot-plan, used to convert coarse indices back to source frame numbers. Carried through rather than re-derived from the rate — deriving it twice is where an off-by-one lives, and a one-frame shift on every boundary is invisible in review. |
| `sourceFps` | Source Frame Rate | `number` | config |  |  | Source frame rate from shot-plan. Required with frameStride: both are needed to place the lane on the asset's own timebase. |
| `assetId` | Asset ID | `text` | config | `` |  | The asset these shots belong to. Needed ONLY to store the centroids — it becomes the vector key's subject axis and the scope 'Store Embeddings' clears before writing. The lane write does not use it. Leave empty when the centroids are not being stored; store-embeddings refuses a payload with no asset id by name, so a missing value fails at the step that needs it rather than failing shot detection. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Folds the embedding fan-out into the video.shots lane. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
