# Finalize Embedding Set

`finalize-embedding-set` · latest **1.0.0** · runs as `lambda`

> Writes an EmbeddingSet's single readiness transition (Playback spec section 7.1) after a Map/Reduce embedding run.

Writes an EmbeddingSet's single readiness transition (Playback spec section 7.1) after a Map/Reduce embedding run. Reads the map-items finalize output (outcome, chunk accounting), decides ready vs failed honestly (ready requires a complete map with every expected chunk accounted for), and reports the vector count. A redriven finalize that finds readiness already written treats it as the idempotent case, not a failure.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The map-items finalize output (outcome, chunk_count, failed_chunk_count, ...) |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | The written readiness (embedding_set_id, status, vector_count, already_finalized) |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `asset_id` | Asset id | `text` | wired |  |  | The source asset — usually {{nodes.<prepare alias>.output.asset_id}} |
| `embedding_set_id` | Embedding set id | `text` | wired |  |  | The set to finalize — usually {{nodes.<prepare alias>.output.embedding_set_id}} |
| `vector_count_path` | Vector count path | `text` | wired | `vector_count` |  | Dot path to the upserted vector count in the input payload (0 when absent) |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes an EmbeddingSet's single readiness transition (Playback spec section |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
