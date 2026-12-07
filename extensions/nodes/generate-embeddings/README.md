# Generate Embeddings

Generates vector embeddings for an asset through the Models Service, so the vectors can be stored in a per-modality vector index and served by semantic search. It is a pure producer: it writes nothing to any index, so pair it with Store Embeddings. The provider is never touched here: the Models Service owns credentials, per-tenant policy, cost attribution and the provider request shape, so swapping the embedding model is a configuration change and no API key is ever in reach of this node.

## What it reads

- **Modality** decides what is sent. Text sends the **Text** field, which may reference upstream output with `{{...}}`, for example a transcript summary. Video, image and audio send an `s3://` reference to the asset's media; the provider reads the object itself, so a multi-gigabyte video can be embedded and a presigned HTTPS URL is refused rather than downloaded.
- **Representation** picks which representation of the asset to embed, resolved through the Asset Service. The viewing proxy is almost always right: it is far smaller than the original, already normalized, and semantically identical for retrieval. **Media S3 URI (override)** bypasses that lookup for bytes an upstream step has just produced and not yet registered.
- **Asset ID** names the asset. Left blank, the node reads the asset the trigger or the upstream step names.
- The **Vectors** options apply to video and audio only, and each one is limited to what the chosen model offers: the embedding families (visual, audio, transcription), the scopes (a vector per clip, one for the whole asset, or both), the segmentation (dynamic cuts at shot boundaries, fixed cuts at a constant length) and whether to add a fused cross-modal vector per clip. Left empty, each uses the model's own default. **Dimension** must match the target vector index; Store Embeddings refuses a mismatched batch rather than writing vectors that can never be searched.

## Which output it emits

Nobody chooses the execution mode; it follows from the configuration, and the panel shows it under Modality:

- **Text on a pinned provider model** is embedded inline. The node emits **Embeddings**: the vectors, each with its key, its time range and its family, plus the asset, the model and the usage. Wire it into Store Embeddings.
- **Everything else** runs as a separate job: video and audio, which no model answers inline; image, which the design keeps a job; and any modality on a model alias or a reference string, because an alias can be re-pointed after the pipeline is saved. The node emits **Async job**. Wire it into Wait for Async Job, and the wait's completion into Store Embeddings.

Video and audio return clip-scoped vectors, one per segment with its own time range, which is what makes a semantic hit land on a timecode rather than on the whole asset.

## Before you run it

- The model must have the `embed` capability, and its dimension must match the vector index the vectors go to.
- For Text, the Text field must resolve to something. An expression that resolves to nothing stops the step with a message naming the field.
- With **Fail on missing media** on (the default), a representation that cannot be found fails the step. Turned off, the step reports `skipped` with the reason and emits Embeddings with no vectors, so an optional enrichment branch does not break the run.
- If the Models Service answers in the other mode from the one the pipeline was saved for (the model behind an alias changed), the step fails and asks you to re-save the pipeline, which derives the mode again.
