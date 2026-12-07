# Transcribe Submit

`transcribe-submit` · latest **1.0.0** · runs as `lambda`

> Starts an asynchronous speech-to-text job and hands back a job handle, without waiting for it.

Starts an asynchronous speech-to-text job and hands back a job handle, without waiting for it. Pair it with a Wait For Async Job node downstream, then a Transcribe (Collect) node to read the finished transcript: the provider's own completion event resumes the paused execution, so nothing polls and nothing bills for idle time. This is the same shape the MediaConvert path uses. Use this instead of the inline Transcribe Audio node whenever the provider is a batch one — batch transcription takes tens of seconds on a short clip and minutes on real material, which a single Lambda cannot honestly hold open. Reads the audio as an s3:// URI because batch transcription fetches the object from S3 itself; pair it with a Presign URL node upstream and its 'uri' output is picked up with no configuration. Name the spoken language rather than relying on auto-detect: with automatic identification Amazon Transcribe emits a different completion event than the one the platform listens for, so the transcript would succeed while the pipeline sat waiting. This node writes nothing and holds no provider credential — the Models Service owns those.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | Output of the upstream node, normally a Presign URL node. Supplies the audio S3 URI when 'audioS3Uri' is not configured (inputs.data.uri, then inputs.data.s3_uri), and the asset id when 'assetId' is not configured (inputs.data.asset_id, then inputs.data.detail.asset_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Carries event_source ('aws.transcribe'), job_id (the provider's job name), and metadata — the asset id, resolved model id, language, translate flag and source URI. Wire this into a Wait For Async Job node. The metadata block is the only part that survives the pause: the completion router persists it with the task token and hands it back on resume, so a downstream node reads the asset id from there rather than from the trigger payload, which is out of scope by then. |
| `failure` |  | Emitted when no S3 URI can be resolved, the URI is a presigned https URL rather than s3://, the model cannot be resolved or lacks the transcribe capability, the provider rejects the media format, or translation is requested of a provider that cannot translate. A provider failure AFTER submission is not reported here — it arrives as a completion event and fails the Wait For Async Job node instead. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Model | `select` | config | `aws-transcribe/batch` |  | Which asynchronous speech-to-text model transcribes the audio. Resolved through the Models Service, so no provider credential lives in the pipeline. Amazon Transcribe authenticates with the platform's own IAM identity — it needs no API key — and returns real per-cue timings, which is what a timeline write requires. Any model listed here must be present in the synced catalog with the transcribe capability and support batch inference. |
| `modelOverride` | Model (override) | `text` | config | `` |  | Use a model that is not in the list above: either a model alias id, or a direct 'providerId/providerModelId' reference. Takes precedence over 'Model' when set. Prefer an alias so the concrete model can be re-pointed centrally without editing every pipeline. The model must be an asynchronous provider — a synchronous one is rejected with a message naming the route to use instead. |
| `audioS3Uri` | Audio S3 URI | `text` | config | `` |  | s3://bucket/key of the audio, or of a video whose container carries the audio track. Leave blank to take the upstream node's 'uri' output, which is what a Presign URL node emits alongside its presigned URL. It must be an s3:// URI: batch transcription reads the object directly, so a presigned https URL is useless to it and is rejected rather than attempted. |
| `assetId` | Asset ID | `text` | config | `` |  | The asset the audio belongs to. Carried on the job handle's metadata so the node that reads the finished transcript can target the asset — it cannot be re-derived after the pause, because the trigger payload is no longer in scope. Falls back to inputs.data.asset_id then inputs.data.detail.asset_id. |
| `language` | Spoken Language | `select` | config | `en-US` |  | Tell the provider which language is being spoken. Unlike the synchronous node, this defaults to a concrete language rather than auto-detect, and that is load-bearing: with automatic identification Amazon Transcribe emits a 'Language Identification State Change' event instead of the 'Transcribe Job State Change' the platform's completion rule matches, so the transcript would succeed and the pipeline would sit paused until its timeout. Only pick a language you are confident about. |
| `translate` | Translate To English | `boolean` | config | `false` |  | Ask for English text instead of a verbatim transcript. Amazon Transcribe cannot translate, so turning this on with that provider fails the step with a named reason rather than quietly returning verbatim cues while reporting success. Left here so the request is rejected explicitly, and so a provider that can translate remains configurable. |
| `diarize` | Label Speakers (Diarization) | `boolean` | config | `false` |  | Label WHO is speaking: every cue gets the provider's speaker tag (Amazon Transcribe: spk_0, spk_1, ...). A transcript-based analysis needs it to tell speaker turns apart. Read the reader's `diarized` output to confirm it happened. |
| `maxSpeakers` | Expected Speakers (hint) | `text` | config | `` |  | Upper bound on distinct speakers (1-32; Amazon Transcribe accepts 2-30 and clamps). Ignored unless 'Label Speakers' is on; a value outside 1-32 is dropped rather than failing the job. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Starts an asynchronous speech-to-text job and hands back a job handle, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
