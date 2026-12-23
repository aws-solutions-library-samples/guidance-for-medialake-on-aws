# Analyze Video

`analyze-video` · latest **1.0.0** · runs as `lambda`

> Analyzes an asset video with TwelveLabs Pegasus 1.5 (on Amazon Bedrock or TwelveLabs) via the Models Service and a Prompt Service prompt, returning time-coded segments.

Analyzes an asset's video with TwelveLabs Pegasus 1.5 through the Models Service, using a Prompt Service prompt. Pegasus runs either on Amazon Bedrock (`bedrock` / `twelvelabs.pegasus-1-5-v1:0`, the default: IAM-authenticated, no API key) or on the TwelveLabs platform (`twelvelabs` / `pegasus1.5`, which needs the TwelveLabs provider onboarded with its key). A prompt whose output contract is `segment_definition_array` returns time-coded segments — each a span on the asset's timeline carrying the fields the prompt declared — and the node also emits them as `{timeRange, payload}` rows ready for Update Asset Metadata (grain: segments). Asynchronous by default: segmentation runs for minutes on either destination, so wire Job Handle into Wait For Async Job and place this node again after the wait to read the result.

The video reaches the model as the representation's `s3://` object (the viewing proxy by default). On Amazon Bedrock it must be in the deployment's Region and under 2 GiB, and one request covers at most two hours (set the analysis window for a longer video). The node also sends the asset's duration, because Pegasus bills per second of input video and neither destination reports the seconds it processed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream result carrying the asset id (trigger or previous node) — or, in asynchronous mode, the completion payload from wait-for-async-job, which makes this instance read the finished job instead of submitting a new one. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | Collect/inline result: asset_id, text, segments[] (definition, startSeconds, endSeconds, start_ms, end_ms, fields), segment_items[] ({timeRange, payload} rows ready for Update Asset Metadata at grain=segments), segment_items_by_definition ({definitionName: rows} - one lane per definition; every configured definition is present, empty when it returned nothing), segment_count, provider, usage, prompt_id, prompt_diagnostics, job_id, async, skipped_reason. |
| `job_handle` |  | Asynchronous mode only: the {event_source, job_id, metadata} handle wait-for-async-job consumes to park the execution until the TwelveLabs task finishes. |
| `failure` |  | Emitted when the video cannot be resolved, the prompt or model is misconfigured, or the analysis fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Video Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | Video-understanding model: TwelveLabs Pegasus 1.5 on Amazon Bedrock (bedrock / twelvelabs.pegasus-1-5-v1:0, no API key) or on TwelveLabs (twelvelabs / pegasus1.5, onboard the TwelveLabs provider first), or an alias routing to either. The Models Service resolves the reference and applies policy and cost tracking. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "news-segment-metadata", "range": "^1"}` |  | The prompt the model runs, from the Prompt Service, bound to a major range (default ^1: every compatible version), a label such as production, or an exact version. An inline prompt is content this node carries (standard type only; not allowed in shipped pipeline templates). Variables the node supplies itself are listed in the node's supplied variables; the rest are mapped in Variables. |
| `variables` | Prompt Variables | `prompt_slots` | config | `{}` |  | Values for the variables the selected prompt declares, by name. Each value may reference upstream data with {{path.to.value}}; a media variable takes an asset reference. Rows come from the prompt; a variable the prompt does not declare, or a required one left unmapped, is refused when the pipeline is saved. Variables the node supplies itself need no row. |
| `assetId` | Asset ID | `text` | config | `` |  | The asset whose video is analyzed. Supports {{nodes.*}} expressions. If blank, falls back to inputs.data.detail.asset_id then inputs.data.asset_id. |
| `purpose` | Representation | `select` | config | `proxy/viewing` |  | Which representation of the asset to analyze, resolved through the Asset Service. The viewing proxy is almost always right: it is small and in a codec Pegasus accepts, and Amazon Bedrock reads only videos under 2 GiB. Ignored when mediaUri is set. |
| `mediaUri` | Video S3 URI (override) | `text` | config | `` |  | Explicit s3:// URI to analyze, bypassing representation resolution. Pass the object, not a presigned URL: Amazon Bedrock reads it from S3 in its own Region, and for TwelveLabs the Models Service presigns it with a TTL that survives the provider task queue. Ignored when parts is set. |
| `timeSource` | Time Source | `select` | config | `video_model` |  | How segments get their times. video_model (default): Pegasus watches the video and measures them. transcript_cues: the configured TEXT model reads the transcript cues the prompt's instructions body receives as variables (map them under Prompt Variables, e.g. transcript: {{nodes.load_transcript.output.transcript}}) and answers with cue timecodes; no video is sent. The same definitions run under either, and the output shape is identical. |
| `async` | Asynchronous | `boolean` | config | `true` |  | Submit as a queued job (default). Required for segmentation, which runs for minutes on both TwelveLabs and Amazon Bedrock. Wire Job Handle into wait-for-async-job, then place this node again after it to read the result. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `0` |  | Maximum response length. Leave 0 to use the provider default for the mode (98,304 for segmentation, 4,096 for general analysis). A segmentation task that runs out of tokens fails with no partial output. Amazon Bedrock raises values under 512 to 512. |
| `temperature` | Temperature | `number` | config |  |  | Sampling temperature from 0 to 1. Use 0 for repeatable analysis and segmentation; leave empty for the provider default (0.2). |
| `analysisStartSec` | Window Start (s) | `number` | config |  |  | Analyze only from this point, in seconds of the video timeline. Leave blank for the start. |
| `analysisEndSec` | Window End (s) | `number` | config |  |  | Analyze only up to this point, in seconds. Leave blank for the end. The window must be at most two hours. |
| `parts` | Parts | `text` | config | `` |  | Split Video's output.parts, as {{nodes.<split>.output.parts}}: analyse each part as its own file and merge the segments onto the source timeline (each kept once, by the part whose kept span holds its start). Needed for a video over two hours, which Amazon Bedrock refuses as one file. Blank: one file, as before. |
| `windowSeconds` | Window (seconds) | `number` | config |  |  | Analyse in windows of at most this many seconds (Pegasus start and end times on the same file), each submitted at once and merged. For a long, dense video Bedrock cannot process in one pass. At least 600. Blank: one pass per file. |
| `windowOverlapSeconds` | Window Overlap (seconds) | `number` | config | `30` |  | How much earlier than its kept span each window after the first starts, so a segment across a boundary is seen whole. Also used when a pass Bedrock could not process is re-run as two halves. |
| `collectPollSeconds` | Collect Poll (seconds) | `number` | config | `420` |  | With several passes, how long one collect run waits for passes still running before handing back to Step Functions, which calls it again after a backoff. |
| `payloadMapping` | Lane Payload Mapping | `json` | config | `{}` |  | How each segment becomes a lane row for Update Asset Metadata. Keys are the lane schema field names; a value naming a segment field copies it raw (arrays and numbers keep their type), a value containing {field} placeholders (single braces) is a text template over the segment fields. Empty copies every field verbatim. |
| `payloadMappingByDefinition` | Payload Mapping per Definition | `json` | config | `{}` |  | Segmentation with several definitions: {definitionName: payloadMapping}. Emits segment_items_by_definition.<definitionName> so each definition can be written to its own lane. A definition without an entry uses payloadMapping. |
| `labelFieldByDefinition` | Label Field per Definition | `json` | config |  |  | {definitionName: fieldName} for the row label of each definition (defaults to labelField). |
| `labelField` | Label Field | `text` | config | `headline` |  | Segment field used as the marker label when the mapping does not set one. |
| `failOnMissing` | Fail On Missing Video | `boolean` | config | `true` |  | When on (default), an unresolvable video fails the node. When off, the node reports status skipped with a reason and emits no segments. |
| `safetyChecker` | Safety Checker | `boolean` | config | `true` |  | Keep the provider's content safety checks on (default). Turning them off needs the models:disable_safety permission and is recorded on the invocation. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Analyzes an asset video with TwelveLabs Pegasus 1.5 (on Amazon Bedrock or |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
