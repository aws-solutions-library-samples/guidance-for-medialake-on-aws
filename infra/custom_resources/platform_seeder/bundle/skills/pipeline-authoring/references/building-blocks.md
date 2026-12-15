# Building blocks that need care

Rules learned from pipelines that validated and deployed but failed when they ran.

## Models: use one this deployment has

A node's default model can come from a provider this deployment has not set up. Validation does not catch it; the run fails "Model reference ... not found". For every node with a model setting (analyze-image, analyze-video, analyze-text, generate-text, transcribe-audio, generate-embeddings, image-generation):

1. Call `medialake-api___list_selectable_models` with the capability the node's model field declares in `get_node_version` (its `capability`): `chat` for analyze-image, analyze-video, analyze-text and generate-text, `transcribe` for speech, `embed` for embeddings, `image` for image generation, `segment` for segment-image. Image and video understanding by a model such as Claude is `chat`. `vision` lists only label and bounding-box detection models, so an empty `vision` list does not mean no model can analyze images.
2. Keep the node's default only when it is in that list. Otherwise set the model to one from the list (Claude for chat when present).
3. A model setting is either an object, for example `{"kind": "providerModel", "providerId": "bedrock", "providerModelId": "anthropic.claude-sonnet-5-5"}` or `{"kind": "alias", "aliasId": "default-vision"}`, or on some nodes a string such as `aws-transcribe/batch`. Match the type `get_node_version` declares, and take the ids from the list.

## Start multi-step media chains from a template

Transcription, embeddings, shots, faces and frames need several nodes in a fixed order with specific ports. Do not invent the chain:

1. `medialake-api___search_pipeline_templates` with a few words (`transcribe`, `embeddings`, `contact sheet`), `kind=pipeline`.
2. `medialake-api___get_pipeline_template` with its `standaloneResourceId` and `latestReleaseVersion`.
3. Build the same nodes, settings and edges (source and target handles) on the canvas. Swap its trigger for the one the user asked for, and keep only the part the user needs.

Speech to text, for audio or video of any length (proven on this platform):

1. `presign-url`: purpose `proxy/audio`, fallbackPurposes `["proxy/viewing", "source/original"]`, requireMediaKind `audio_or_video`.
2. `transcribe-submit`: model `aws-transcribe/batch`, `audioS3Uri` `{{nodes.<presign alias>.output.uri}}`, language `en-US` (or the user's), assetId from the trigger. Port `presigned` to `source`.
3. `wait-for-async-job`: port `job_handle` to `job_handle`.
4. `transcribe-speech`: reads the finished job. Port `completion_result` to `completion_result`. Its output `text` is the transcript.

Then pass `{{nodes.<transcribe-speech alias>.output.text}}` to `analyze-text` or `generate-text` through a prompt slot. Do not use `transcribe-audio` for this: it calls the model inline, and the inline models here either take only WAV of at most 300 seconds (internal Whisper) or are not speech-to-text at all.

## Writing a text model's answer

`analyze-text` emits `analysis` as raw text and, from 1.3.0, `analysis_json` as the parsed object when the answer is JSON. To write fields the prompt answers (for example `description`) with `update-asset-metadata`, set `sourcePath` to `analysis_json`. `analyze-image` already emits `analysis` as an object, so its `sourcePath` is `analysis`.

## Representations

Analysis and embedding nodes read the viewing proxy (`proxy/viewing`) by default, and the platform's default pipelines make one for every new image, video and audio file. Keep the node defaults: do not set `purpose` (or a node's accepts) unless the user asks, and do not copy one from an existing pipeline. If a run fails "No representation satisfies the request", follow the pipeline-troubleshooting skill.

## Frames and contact sheets

`extract-frames` emits `frames_prefix`, not a list. Connect it to `contact-sheet` version 1.1.0 or later, which lists that prefix and samples one sheet. An older contact sheet needs a `frames` list.

## A person in the loop: human-review

1. Its `reviewType` is required: pick a `typeId` from `medialake-api___list_review_types` (for approving a description, `editorial` when present). Ask the user only when no type fits.
2. Connect its `approved` output to the step that should run after approval.
3. The review's output is the decision, not the draft. A step after it cannot use `sourcePath` to reach an earlier node's output. For `update-asset-metadata`, leave `sourcePath` unset and put the values in `metadata` with references, for example `{"description": "{{nodes.<analyze alias>.output.analysis.description}}"}`.
4. Do not run it to test: a run waits for a person.

## Triggers

A manual run from the Asset Bin needs `manual-trigger` with `accepts` set to the asset types. "Whenever an image is uploaded" is `connector-ingest-trigger` with `asset_types: ["image"]`; it runs on new assets only, so say that existing assets need the bin.
