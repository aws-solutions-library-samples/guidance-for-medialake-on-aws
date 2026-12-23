# Common run failures

Read the step's `error` document first; these are the messages seen most often, what they mean, and the fix. When a message is not here, the error document, the node's parameters and the step's logs together usually name the cause.

## Settings

- "`<field>` config field is required", or validation `PIPE_035`: the setting was empty when the node ran. Check `config` from `get_step_documents`. Set it on the canvas; when the user has not said otherwise, use the default from `get_node_version`.
- "not one of the allowed values", "out of range": the setting has a value the node refuses. Use one of the node's allowed values.
- A `{{nodes.<alias>.output.<field>}}` reference left unresolved, or a node reading the wrong field: compare the reference with the upstream step's `output` document. The field must exist there.

## Paths into an upstream output

- update-asset-metadata "sourcePath '<path>' does not resolve" or "resolved to <type>, expected an object": `sourcePath` must be a dot path to an object in the upstream output. Read the upstream step's `output` and use the field that holds the object (for analyze-image, `analysis`).
- update-asset-metadata "'dict' object has no attribute 'split'": `sourcePath` holds a double-brace reference instead of a dot path. Set it to the dot path, for example `analysis`.
- update-asset-metadata "Metadata failed in-process schema validation", or "'<key>' is not a descriptive.base field": only `description` and `tags` can be written to `descriptive.base`, and the object at `sourcePath` held another key. Read the analyze step's `output` to see which key; models add one (`note`, `caveat`) when the image does not fit the prompt. Change the prompt to say "answer only a JSON object with exactly one key, description, and no other keys, even when the image does not match the request", publish a new version, and run again. A node bound to a major range (`^1`) needs no redeploy for a patch or minor.

## Prompts

- The prompt is not found, has no published version, or its variables do not match: check it with `get_prompt` and `validate_prompt_binding`. Publish it, pick another, or fix the variable mapping.
- The model's answer is not the JSON the next step expects: read the analyze step's `output`. Tighten the prompt (say "answer only a JSON object with one key, description") and publish a new version.

## Models, representations and chains

- "Model reference '<provider>/<model>' not found": the node's model is from a provider this deployment does not have. Pick one from `list_selectable_models` with the node's capability and set it.
- "No representation satisfies the request", "SubjectUnresolvedError": the asset has no viewing proxy yet. Check its representations with `get_asset`. A proxy is made when the asset is ingested, so a missing one means that ingest pipeline failed for this asset: say so, and offer to run it again on the asset (for an image, Default-Image-Pipeline). Do not change the node to read the original file instead.
- contact-sheet "no frames" after `extract-frames`: use contact-sheet 1.1.0 or later, which reads `frames_prefix`.
- A step after a human review fails to find its input: the review passes on its decision, not the draft. Use `metadata` with a reference to the earlier node instead of `sourcePath`.

- "sourcePath 'analysis' resolved to str" after `analyze-text`: its `analysis` is text. Set `sourcePath` to `analysis_json`.
- "file does not start with RIFF id", "exceeds this model's 300s ceiling", or "Provider ... does not support audio transcription" from `transcribe-audio`: that inline model cannot transcribe this file. Rebuild the step as presign-url, transcribe-submit (`aws-transcribe/batch`), wait-for-async-job, transcribe-speech (see the pipeline-authoring building blocks).
- "Model invocation failed" with no detail: read the step's logs with `get_step_logs`; the model's own message is usually there.

## Input

- The asset is the wrong type for the pipeline (a video in an image pipeline), or the trigger's `accepts` does not include it: run it on assets of the right type, or change `accepts` and the nodes to handle the type.
- "no representation", "could not be loaded" for an asset: the asset is missing the file the node needs. Check it with `get_asset`.

## Outside the pipeline (report, do not edit)

- "Could not download the media part", "answered 403", "AccessDenied" on storage: the platform could not read the file. A Media Lake administrator has to fix access.
- A model error such as "AccessDeniedException", "model not enabled", or "is not supported": the model cannot be used in this account. Tell the user; offer to switch the node to another model only if they ask and name one.
- "ThrottlingException", "TooManyRequests", a timeout, or "ServiceUnavailable": usually temporary. Offer to run it again.
