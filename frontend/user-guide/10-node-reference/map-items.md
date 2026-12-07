# Map Items

`map-items` · latest **1.0.0** · runs as `lambda`

> Chunk-first Map/Reduce over a collection (Inline mode).

Chunk-first Map/Reduce over a collection (Inline mode). Prepare splits the resolved items into immutable S3 chunks and writes a map-run manifest; an Inline Map runs the referenced processor node once per chunk (bare chunk indexes in state, payloads in S3); finalize applies the failure policy and reduce strategy (manifest always; optional concat, merge, stats). Caps: 1,000 chunks by default, 5,000 absolute with a validated history budget; max_concurrency 1-40.

### Reading the results

With **Concatenate** each chunk's `results` list is joined in chunk order; with **Merge** each chunk's `results` object is merged (a later chunk wins a key). A combined result of at most 1,000 entries is also on the step output as `results`, so a following step reads it as `{{nodes.<alias>.output.results}}`. A larger result sets `results_inline: false`; read it from `reduce_uri`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream output holding the collection to map over (resolved via items_path) |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | The finalize phase's reduce output: outcome, item/chunk counts, manifest reference, failed-chunk refs on partial success and, for Concatenate or Merge with at most 1,000 entries, results. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items_path` | Items Path | `text` | config |  |  | Dot path into the upstream output resolving to the item array (e.g. 'items' or 'analysis.segments') |
| `processor` | Processor | `group` | config |  |  | The node run once per chunk. It must be Lambda-backed and declare a safe write scope; the deploy refuses anything else. |
| &nbsp;&nbsp;`node_instance_id` | Processor Node | `canvas_node_reference` | config |  |  | Pick the node on this canvas that processes each chunk. It stays unconnected on purpose — the Map feeds it one chunk per iteration. |
| `chunking` | Chunking | `group` | config |  |  | How the resolved items are split into chunks. |
| &nbsp;&nbsp;`strategy` | Strategy | `select` | config | `size` |  |  |
| &nbsp;&nbsp;`chunk_size` | Items Per Chunk | `number (integer)` | config |  |  | Used when the strategy is items-per-chunk. |
| &nbsp;&nbsp;`chunk_count` | Number Of Chunks | `number (integer)` | config |  |  | Used when the strategy is a fixed chunk count. |
| &nbsp;&nbsp;`chunk_key_path` | Chunk Key Path | `text` | config |  |  | Optional dot path providing a display key from business data. Display only — chunk index and chunk id remain the canonical identity. |
| `max_concurrency` | Max Concurrency | `slider (integer)` | config | `5` |  | How many chunks run in parallel. |
| `failure_policy` | Failure Policy | `group` | config |  |  | What happens when a chunk fails. |
| &nbsp;&nbsp;`mode` | Mode | `select` | config | `fail_fast` |  |  |
| &nbsp;&nbsp;`tolerate_percent` | Tolerated Failures (%) | `number (integer)` | config |  |  | Chunk-based: under the threshold the run succeeds as a partial success; over it, the run fails after the manifest is written. |
| `reduce` | Reduce | `group` | config |  |  | How chunk outputs are combined. A manifest is always produced. |
| &nbsp;&nbsp;`strategy` | Strategy | `select` | config | `manifest` |  |  |
| `max_iterations` | Max Chunks | `number (integer)` | config | `1000` |  | Chunk cap. Above 1,000 the compiler validates the Step Functions history budget (absolute ceiling 5,000). |
| `min_items` | Minimum Items | `number (integer)` | config |  |  | Optional backstop: fail when the resolved item count is below this. |
| `initial_jitter_ms` | Initial Jitter (ms) | `number (integer)` | config | `0` |  | Start decorrelation. Not a global rate limiter. |
| `execution_mode` | Execution Mode | `select` | config | `inline` |  | Phase 1 runs the Map inline inside this workflow. Distributed Map is a later phase and is rejected today. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Chunk-first Map/Reduce over a collection (Inline mode). |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
