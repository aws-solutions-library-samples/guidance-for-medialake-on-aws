# Generate Embeddings

`generate-embeddings` · latest **1.0.0** · runs as `lambda`

Turns an asset into vectors for semantic search.

> Generates vector embeddings for an asset through the Models Service, so the vectors can be stored in a per-modality vector index and served by semantic search.

Generates vector embeddings for an asset through the Models Service, so the vectors can be stored in a per-modality vector index and served by semantic search. It is a pure producer: it writes nothing to any index, so pair it with Store Embeddings. The provider is never touched here: the Models Service owns credentials, per-tenant policy, cost attribution and the provider request shape, so swapping the embedding model is a configuration change and no API key is ever in reach of this node.

### What it reads

- **Modality** decides what is sent. Text sends the **Text** field, which may reference upstream output with `{{...}}`, for example a transcript summary. Video, image and audio send an `s3://` reference to the asset's media; the provider reads the object itself, so a multi-gigabyte video can be embedded and a presigned HTTPS URL is refused rather than downloaded.
- **Representation** picks which representation of the asset to embed, resolved through the Asset Service. The viewing proxy is almost always right: it is far smaller than the original, already normalized, and semantically identical for retrieval. **Media S3 URI (override)** bypasses that lookup for bytes an upstream step has just produced and not yet registered.
- **Asset ID** names the asset. Left blank, the node reads the asset the trigger or the upstream step names.
- The **Vectors** options apply to video and audio only, and each one is limited to what the chosen model offers: the embedding families (visual, audio, transcription), the scopes (a vector per clip, one for the whole asset, or both), the segmentation (dynamic cuts at shot boundaries, fixed cuts at a constant length) and whether to add a fused cross-modal vector per clip. Left empty, each uses the model's own default. **Dimension** must match the target vector index; Store Embeddings refuses a mismatched batch rather than writing vectors that can never be searched.

### Which output it emits

Nobody chooses the execution mode; it follows from the configuration, and the panel shows it under Modality:

- **Text on a pinned provider model** is embedded inline. The node emits **Embeddings**: the vectors, each with its key, its time range and its family, plus the asset, the model and the usage. Wire it into Store Embeddings.
- **Everything else** runs as a separate job: video and audio, which no model answers inline; image, which the design keeps a job; and any modality on a model alias or a reference string, because an alias can be re-pointed after the pipeline is saved. The node emits **Async job**. Wire it into Wait for Async Job, and the wait's completion into Store Embeddings.

Video and audio return clip-scoped vectors, one per segment with its own time range, which is what makes a semantic hit land on a timecode rather than on the whole asset.

### Before you run it

- The model must have the `embed` capability, and its dimension must match the vector index the vectors go to.
- For Text, the Text field must resolve to something. An expression that resolves to nothing stops the step with a message naming the field.
- With **Fail on missing media** on (the default), a representation that cannot be found fails the step. Turned off, the step reports `skipped` with the reason and emits Embeddings with no vectors, so an optional enrichment branch does not break the run.
- If the Models Service answers in the other mode from the one the pipeline was saved for (the model behind an alias changed), the step fails and asks you to re-save the pipeline, which derives the mode again.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | The upstream step or the trigger. It supplies the asset id when Asset ID is blank, and Text expressions resolve against it. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `embeddings` |  | The vectors, emitted when the node embeds inline (Text on a pinned model). Wire it into Store Embeddings. |
| `job_handle` |  | The embedding job, emitted when the node runs a separate job. Wire it into Wait for Async Job. |
| `failure` |  | Emitted when the asset or its media cannot be resolved, the model cannot embed the modality, or the Models Service refuses the request. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Embedding model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` | The model that makes the vectors. It must match your vector index. | An alias or an onboarded provider model with the embed capability. The Models Service resolves it and applies policy and cost tracking. Marengo Embed 3.0 covers video, audio, image and text. |
| `modality` | Modality | `select` | config | `image` | What the vectors represent. It picks the vector index the vectors go to. | What is embedded. It rides the output so Store Embeddings picks the vector index for that modality. |
| `execution` | Execution | `select` | config |  |  | Which output this node emits. Text on a pinned provider model is embedded inline and emits Embeddings; everything else runs as a separate job and emits Async job, wired into Wait for Async Job. |
| `assetId` | Asset ID | `text` | config | `` | The asset to embed. Blank: the asset the trigger or upstream step names. | The asset being embedded. Left blank, the node reads the asset id the trigger or the upstream step names. |
| `purpose` | Representation | `select` | config | `proxy/viewing` | Which representation of the asset to embed. The viewing proxy is almost always right. | Which representation to embed, resolved through the Asset Service. The viewing proxy is smaller than the original and embeds the same. |
| `mediaUri` | Media S3 URI (override) | `text` | config | `` | An `s3://` URI to embed instead of the asset's representation. | An s3:// URI to embed instead of resolving a representation, for media an upstream step has just produced. A presigned HTTPS URL is refused. |
| `text` | Text | `textarea` | config |  | The text to embed. Reference upstream output with `{{...}}`. | The text to embed when Modality is Text. Reference upstream data with {{...}}, for example a transcript summary or a composed metadata string. |
| `dimension` | Dimension | `number (integer)` | config | `512` | The vector length. It must match the dimension of the target vector index. | The output dimension, for models that expose it. Store Embeddings refuses vectors whose dimension does not match the index. |
| `failOnMissing` | Fail on missing media | `boolean` | config | `true` | Whether a representation that cannot be found fails the step or skips it. | On, a representation that cannot be found fails the step. Off, the step reports skipped with the reason and emits no vectors. |
| `embeddingOptions` | Embedding families | `multiselect` | config | `[]` | Which families to produce. Empty: the model's own default. | Which families the model produces: visual, audio, transcription. Each family goes to its own vector index. Empty uses the model's default. |
| `embeddingScopes` | Embedding scopes | `multiselect` | config | `[]` | A vector per clip, one for the whole asset, or both. Empty: per clip. | A vector per clip, one for the whole asset, or both. The scope is recorded on every vector. Empty uses the model's default, per clip. |
| `segmentationMethod` | Segmentation | `select` | config | `` | How the media is cut into clips. Empty: the model's default. | Dynamic cuts at shot boundaries; Fixed cuts at a constant length. Empty uses the model's default. |
| `segmentationDurationSec` | Clip duration (seconds) | `number (integer)` | config |  | Minimum clip length for Dynamic, exact length for Fixed. | Seconds. The minimum clip length for Dynamic (1 to 5) and the exact length for Fixed (1 to 10). |
| `fusedEmbedding` | Also produce fused vectors | `boolean` | config | `false` | Also return one cross-modal vector per clip. Needs at least two families. | One extra cross-modal vector per clip that combines the requested families, stored as the multimodal representation. The per-family vectors are still returned. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Generates vector embeddings for an asset through the Models Service, so the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
