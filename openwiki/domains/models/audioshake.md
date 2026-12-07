---
type: Domain Topic
title: Models AudioShake provider
description: How the Models service calls AudioShake for stem separation, diarization, music
  detection and identification, and lyric transcription and alignment, and how the audio analysis
  pipeline nodes use it.
status: draft
owners:
- media-platform
sources:
- id: audioshake-client
  title: backend/src/models/infra/audioshake-client.ts
  resource: ../../../backend/src/models/infra/audioshake-client.ts
- id: audioshake-targets
  title: backend/src/models/application/audioshake-targets.ts
  resource: ../../../backend/src/models/application/audioshake-targets.ts
- id: audioshake-task
  title: backend/src/models/workers/async-job-worker/audioshake-task.ts
  resource: ../../../backend/src/models/workers/async-job-worker/audioshake-task.ts
- id: audioshake-results
  title: backend/src/models/workers/async-job-worker/audioshake-results.ts
  resource: ../../../backend/src/models/workers/async-job-worker/audioshake-results.ts
- id: sync-audioshake
  title: backend/src/models/workers/catalog-sync/sync-audioshake.ts
  resource: ../../../backend/src/models/workers/catalog-sync/sync-audioshake.ts
- id: webhook-callbacks
  title: backend/src/models/infra/webhook-callbacks.ts
  resource: ../../../backend/src/models/infra/webhook-callbacks.ts
- id: wav-pcm
  title: backend/src/models/infra/wav-pcm.ts
  resource: ../../../backend/src/models/infra/wav-pcm.ts
- id: s3-stream-copy
  title: backend/src/models/infra/s3-stream-copy.ts
  resource: ../../../backend/src/models/infra/s3-stream-copy.ts
- id: models-service-construct
  title: infra/constructs/domain/models_service.py
  resource: ../../../infra/constructs/domain/models_service.py
- id: audio-analysis-submit
  title: extensions/nodes/audio-analysis-submit
  resource: ../../../extensions/nodes/audio-analysis-submit
- id: audio-analysis-collect
  title: extensions/nodes/audio-analysis-collect
  resource: ../../../extensions/nodes/audio-analysis-collect
- id: separate-stems-submit
  title: extensions/nodes/separate-stems-submit
  resource: ../../../extensions/nodes/separate-stems-submit
- id: stem-register
  title: extensions/nodes/stem-register
  resource: ../../../extensions/nodes/stem-register
---

# Models AudioShake provider

## Overview

AudioShake is an inference provider of type `audioshake`. It separates stems, analyses speech and
music, and transcribes and aligns lyrics. It bills in credits. Every AudioShake invocation is an
asynchronous job: the service submits a task, polls it, copies the outputs into S3 and writes a
result document.

## Rules and behaviour

### Provider and transport

- The provider id is fixed to `audioshake`. The synced rows, the worker's credential lookup, job
  routing, stem resolution and the shipped template defaults all address it by that id.
- Requests go to `https://api.audioshake.ai` with the tenant key in the `x-api-key` header, and
  nowhere else. An endpoint override must be `https://` and is refused with
  `AUDIOSHAKE_ENDPOINT_INSECURE` before a request is built. Each call times out after 20 seconds.
- The destination profile claims no roles, tools, structured output, segmentation, entity anchors
  or prompt caching, supports no enforcement mode, and requires credentials.
- Media reaches AudioShake by URL. An `https://` URL passes through. An `s3://` URI is presigned
  for 6 hours. Any other scheme, plain `http://` included, is refused and not echoed.
- A chat, embedding or image invocation of an AudioShake model is refused with the non-retryable
  422 `AUDIOSHAKE_SURFACE_UNSUPPORTED`.
- Stored provider text has the key cut out and URLs redacted, and is capped at 500 characters. A
  transport error reports only the name of the error.

| Provider response | Code | Status | Retry |
|---|---|---|---|
| 401, 403 | `AUDIOSHAKE_UNAUTHORIZED` | 422 | No |
| Other 4xx | `AUDIOSHAKE_REQUEST_REJECTED` | 422 | No |
| 429 | `AUDIOSHAKE_THROTTLED` | 503 | Yes, with `Retry-After` |
| 5xx | `AUDIOSHAKE_UNAVAILABLE` | 503 | Yes, with `Retry-After` |
| Timeout | `AUDIOSHAKE_TIMEOUT` | | Yes |
| Dropped connection | `AUDIOSHAKE_UNREACHABLE` | | Yes |
| 2xx with a body that is not JSON | `AUDIOSHAKE_RESPONSE_UNREADABLE` | | No, because repeating an accepted submission would bill it twice |

### Catalog

The sync first makes one authenticated read of the task list (operation "AudioShake credential
check"). The `/models` listing is public and answers an invalid key with HTTP 200 and the default
catalog, so a revoked key would otherwise sync with public defaults. A bad key gets 401 from the
task list, and the client maps it to `AUDIOSHAKE_UNAUTHORIZED` before any row is written. The sync
then registers every model in the listing, gated models included. A rejected key, an unreadable
body or a body with no usable entry throws instead of returning an empty list, so a failed sync
never marks the AudioShake rows `removed`.

A row has an empty Region, `inferenceTypesSupported: ['ASYNC']`, and the optional fields `access`,
`category`, `description` and `creditsPerMinute`. `creditsPerMinute` is set only when AudioShake
states a finite, non-negative number. Every row declares `audioAnalysis` with `modelVersion:
'unversioned'`, `outputFormats`, `supportedLanguages`, `mode` and an optional `maxDurationSeconds`.
The output modality is audio when any output format is audio, text for `txt` or `srt`, and
`metadata` otherwise.

The mode of a row is the Media Lake invocation mode that reaches it:

| Mode | Models |
|---|---|
| `audio-separate` | Stem, speech and post-production models such as `vocals`, `instrumental`, `multi_voice`, `dialogue` and `music_fx`. An unlisted model that returns audio is treated as a separation. |
| `audio-transcribe`, `audio-align`, `audio-diarize`, `audio-detect-music`, `audio-identify-music` | The matching transcription, alignment, diarization and music models. |
| none | `smart_mute` has no documented request contract and is left unmapped. An unlisted text or JSON model gets no mode. |

`AUDIOSHAKE_WIRED_MODES` lists the modes that have an invocation path: all six above. A row whose
mode is not in the set carries `unsupportedReason` and is refused with `MODEL_NOT_INVOCABLE`. A
mode that ships later clears the gate on the next sync, with no catalog migration. The three
states that stop a row from being called are described on [Catalog](catalog.md).

### Pricing in credits

The usage unit `credits` is priced by the USD rate `RateCard.perCredit`. AudioShake has no rate API
and nothing is seeded, so `perCredit` comes only from an operator price override. The row's
`creditsPerMinute` is for display. A separation is priced with `credits` as its expected unit, so
it reports `PRICING_UNAVAILABLE` until an override exists and never reports a cost of 0. Its
measured `audioSeconds` are recorded as an unrated unit. Credits are their own rate group,
`model_credits`, which `GET` `/models/pricing/rates` does not serve, because a credit is one
provider's currency and leaves this domain only as USD.

### Separation

**Request.** `audio-separate` takes `input.stems`, 1 to 20 targets unique by id. A target is an id
of 1 to 64 letters, digits, underscores or hyphens that starts with a letter or digit, or a strict
object `{id, residual?, numSpeakers?}` with `numSpeakers` from 1 to 32. `input.outputFormat` is
`wav`. An inline `audio-separate` is refused for every provider, and it runs only as a job.

**Enqueue.** After the referenced model passes the removed, not-invocable, access and policy
checks, the request mode must equal the row's `audioAnalysis.mode`. The targets must meet
AudioShake's rules: `numSpeakers` only on `multi_voice`, and `residual` needs another stem and
cannot be combined with a target's `residual: true`. Each stem is resolved as its own row
`audioshake/{id}` and refused before any job exists when it is missing, removed, not invocable,
gated, not an `audio-separate` row, or refused by the tenant policy. The checked list replaces the
stored `input.stems`, so the worker submits exactly what was checked.

**Worker.** `audio-processor.ts` hands an `audioshake` job to `processAudioShakeSeparation` and
refuses another mode with `AUDIOSHAKE_MODE_UNSUPPORTED`. There is one AudioShake task per requested
music region (`input.regions`, at most 200), or one for the whole file. A region is cut from the PCM
WAV by byte arithmetic, a ranged read behind a new 44-byte header with no decoding, because
AudioShake has no time-range parameter and bills every minute it is sent. Before the first
submission, the input or each cut must be at most 2,000,000,000 bytes and not longer than the
strictest `maxDurationSeconds` among the targets' rows. A whole file that is not PCM WAV is sent
as it is with only the size checked, and regions over such a file fail. Every target asks for `wav`.
A pickup keeps 60 seconds for its own writes, submits a further region only with 45 seconds to spare
and starts a copy only with 30 seconds to spare.

**No double billing.** AudioShake has no idempotency key. Before each submission the worker stores a
marker handle with an empty task id, and a failed write stops the submission. The task `metadata` is
`{jobId}:r{index}` and nothing else. A pickup that finds a marker reads one page of 100 tasks and
adopts the task whose metadata matches before it submits again.

**Poll and wake.** Each pickup reads every unfinished task, which also returns fresh output links.
A task is terminal when every target has completed or failed. Polls are 20 seconds apart and a job
gets at most 400 pickups, about 2 hours 13 minutes. Polls, throttled parks and interrupted copies
all count. The job then fails with `AUDIOSHAKE_TASK_TIMEOUT`, and because AudioShake has no cancel,
a running task may still finish and bill. A throttled call parks for its `Retry-After` value, or 30
seconds when none is given. Other retryable AudioShake failures park for their `Retry-After` or one
poll interval, and transient AWS faults park for one poll interval.

**Copy.** For a terminal task, every completed target's audio outputs and the JSON results of
`multi_voice` stream into S3. Only `https:` URLs on a host in `AUDIOSHAKE_ARTIFACT_HOSTS` (default
`.audioshake.ai`, matched on whole labels) are fetched. Redirects are followed by hand, at most
three, with each target re-checked. The cap is 6 GiB, checked against `Content-Length` and against
the bytes received, and a multipart upload computes the SHA-256 and the size as the bytes pass. An
expired link (403) gets one re-read of the task for fresh links. A retryable failure or a spent
budget parks with no delay, and the region copies again from its first output, because copies
overwrite their keys and the job record keeps no per-output progress. A completed target with no
audio output fails the job with `AUDIOSHAKE_OUTPUT_MISSING`.

**Results.** Region cuts go to `async-input/{tenantId}/{jobId}/r{n}.wav` and outputs to
`async-output/results/{tenantId}/{jobId}/` under `AUDIOSHAKE_IO_PREFIX`: each region's stems and its
`region.json` fragment under `r{n}/`, then `manifest.json`. The manifest carries `producer:
audioshake`, each region's stems (URI, size, SHA-256, format, target, speaker), the `multi_voice`
diarization block, each target's status with the credits and duration that AudioShake reported or
its error code, and provenance. The job succeeds when at least one target completed anywhere. When
every target failed it fails with `AUDIOSHAKE_TASK_FAILED`. Usage sums a unit over the completed
targets only when every one of them reported it.

### Analysis

`audio-diarize`, `audio-detect-music` and `audio-identify-music` take `input.audioUri` (an `s3://`
URI, presigned at submission) and nothing else. They are async-only, with job types
`audio_diarization`, `music_detection` and `music_identification`. At enqueue the mode must equal
the row's mode and `input.stems` must be absent or empty. The worker also refuses `input.regions`
(`AUDIOSHAKE_REGIONS_UNSUPPORTED`) and `input.stems` (`AUDIOSHAKE_STEMS_UNSUPPORTED`). A job whose
provider is not `audioshake` is refused as not invocable.

The worker runs one task over the whole file with one target, using the same marker, adoption,
polling, wake and deadline machinery. The target's JSON output streams to
`async-output/results/{tenantId}/{jobId}/r0/{model}.json` with a 64 MiB cap. A failed target fails
the job with `AUDIOSHAKE_TASK_FAILED`, and a completed target with no JSON output fails it with
`AUDIOSHAKE_OUTPUT_MISSING`.

`audioshake-results.ts` normalizes the document into one block per mode. A document in no
documented shape is refused with `AUDIOSHAKE_RESULT_UNREADABLE`, naming its top-level type or keys
and never a value. An entry whose times are not finite, or that ends where it starts, is dropped
and counted, and a negative start is clamped to 0. A list in which every entry is unreadable is
refused too, while an empty list is a real answer.

| Block | Shape |
|---|---|
| `diarization` | `{segments: [{speaker, start, end}], numSpeakers, confidence: {assignment}}`. Speakers are normalized to `SPEAKER_NN`. |
| `musicDetection` | `{intervalSeconds: 10, segments: [{start, end, confidence}], hasMusic, regions}`. `regions` merges touching ranges into milliseconds and caps them at 200 by closing the smallest gaps first. |
| `musicIdentification` | `{events: [{start, end, musicDetected, musicIdentified, detectionConfidence, ...}]}`. Track fields are kept only on an identified event. Text is capped at 512 characters and artists at 32. |
| `transcription` | `{text, language}`. Text is capped at 1,000,000 characters and carries no timing. Empty text is a real answer. |
| `alignment` | `{text, language, lines: [{start, end, text, words: [{start, end, text}]}]}` in time order. Line and word text is capped at 2,000 characters. |

The result document `result.json` is `{schemaVersion: 1, producer: "audioshake", model, mode,
taskId, rawUri, durationSeconds, <block>, provenance}`, and the job's `result` is `{resultUri,
summary, provider: {name, taskIds}}`. A queued transcription's result also carries `output: {text,
language, segments: []}`, so a consumer reads the same keys whichever provider ran it.

### Lyrics

`audio-transcribe` and `audio-align` on an `audioshake` model are async-only, with job types
`audio_transcription` and `audio_alignment`. The audio is `input.audioUri`, or for a transcription
`input.audioS3Uri`. `input.language` is optional ISO 639-1 with a region tag cut to its language;
blank or `auto` sends none, and anything else is refused with `AUDIOSHAKE_LANGUAGE_INVALID`. An
alignment takes an optional `input.transcript`, written to
`{prefix}async-input/{tenantId}/{jobId}/transcript.txt` and sent as a presigned `transcriptUrl`.
Without a transcript, AudioShake transcribes before it aligns. `input.transcriptSpans` is refused
with `AUDIOSHAKE_SPANS_UNSUPPORTED`.

### Callbacks

`mintJobCallback` has a kind `audioshake`, which is URL-only because AudioShake's webhooks are
unsigned. The webhooks service accepts the sender `audioshake` and reads only the top-level `id` of
the delivered task, as `request_id`, because the targets carry presigned links that must not ride
the event. The worker mints one callback URL per job, valid for 6 hours, and sends it as the
`webhookUrl` of every task. The wake worker re-queues the job unless the delivered id names a task
other than that of the lowest-index region still running. The URL accepts one delivery, so the
20-second poll carries every later target. When minting is off or fails, the task is submitted
without a URL, the worker logs `AUDIOSHAKE_CALLBACK_UNAVAILABLE`, and the job finishes by polling.

### Security

Links are credentials. The presigned input URL, every output link and the callback URL never appear
in a log line, a stored error, the task `metadata`, the manifest or its provenance. Logs carry task
ids, host names and counts. The key travels only in `x-api-key` over HTTPS.

Only the async job worker receives `AUDIOSHAKE_IO_PREFIX`, set to
`s3://{pipeline-data bucket}/audio-models/audioshake/`. It holds `s3:PutObject`, `s3:GetObject` and
`s3:AbortMultipartUpload` on that prefix, without `s3:ListBucket`, and KMS grants on the
pipeline-data key through S3 only. The grants exist in every deployment because AudioShake is
onboarded at runtime. A worker without the prefix refuses the job with
`AUDIOSHAKE_IO_PREFIX_MISSING`. The prefix is under `audio-models/`, which the per-pipeline node
roles can already read.

### Pipeline nodes

| Node | Behaviour |
|---|---|
| `separate-stems-submit` | Sends the stem list (a preset `two`, `four` (default), `six` or `dme`, or a comma-separated list, validated before submission) and a speaker count as the `numSpeakers` of `multi_voice`. |
| `separation-collect` | Carries the manifest's producer, the job id and a run-scoped flag for speaker tracks onto every stem item, lists failed targets as missing stems and emits the first region's diarization block. |
| `stem-register` | Registers stems under the role `stem:{producer}.{stem}:r{n}` and speaker tracks under `stem:{producer}.{stem}.{jobId}:r{n}`, so AudioShake stems sit beside Demucs stems of the same name. An item without a producer keeps `stem:{stem}:r{n}`. |
| `audio-analysis-submit` | Picks the mode from its `analysis` setting (`diarize`, `detect-music`, `identify-music`, `transcribe-lyrics`, `align-lyrics`), defaults the model to the matching `audioshake/...` row and sends the `uri` of a presigned URL step. `language` and `transcript` settings apply only to the lyric analyses and fail the step on others. |
| `audio-analysis-collect` | Reads the result document, refuses a version or mode it does not know, and writes speaker turns, music windows or events, or aligned lyric lines to a `segments` artifact. On diarization only, adjacent segments with the same non-empty speaker merge into one turn when the gap is at most one second. |

`audio-analysis-collect` writes the artifact even when it is empty, so a metadata update that skips
empty results records "nothing found". Rows are clamped to the analysed duration. The step emits
`has_music` and `music_segments`, which a separation step reads as region hints. Identification
keeps every match by default. The setting `minIdentificationConfidence` (0 to 1, default 0) turns a
match scored below it into an `Unidentified music` event that keeps `detectionConfidence` and
`identificationConfidence` and gains `matchDropped: true` and `identificationThreshold`.

The shipped pipeline templates that use these nodes or produce the analysis WAV (`analysis-audio-pipeline`,
`music-compliance-pipeline`, `speaker-turns-pipeline`, `lyrics-alignment-pipeline`,
`audio-intelligence-pipeline` and `dialogue-music-effects-pipeline`) are described with the
[Pipelines](../pipelines/overview.md) domain. The AudioShake analysis templates send the analysis
WAV, a 48 kHz 16-bit stereo PCM file registered as `analysis/audio` by `analysis-audio-pipeline`.
They resolve it with no fallback. AudioShake limits input to 2,000,000,000 bytes, and the size
check refuses a larger file before submission.

## Interfaces

AudioShake is reached through `POST` `/models/invoke` with an `audio-*` mode and `async: true`, and
through the pipeline nodes above. See [Invocation](invocation.md).

## Errors

| Code | Meaning |
|---|---|
| `AUDIOSHAKE_MODE_UNSUPPORTED` | The worker has no path for the job's mode. |
| `AUDIOSHAKE_IO_PREFIX_MISSING` | The worker has no `AUDIOSHAKE_IO_PREFIX`. |
| `AUDIOSHAKE_TASK_FAILED` | Every target failed. The message names each target's code. |
| `AUDIOSHAKE_TASK_TIMEOUT` | The job used all 400 pickups. |
| `AUDIOSHAKE_OUTPUT_MISSING` | A completed target returned no output. |
| `AUDIOSHAKE_RESULT_UNREADABLE` | The result document has no documented shape. |
| `AUDIOSHAKE_REGIONS_UNSUPPORTED`, `AUDIOSHAKE_STEMS_UNSUPPORTED`, `AUDIOSHAKE_SPANS_UNSUPPORTED` | The input field is not accepted for the mode. |
| `AUDIOSHAKE_LANGUAGE_INVALID` | The language is not an ISO 639-1 code. |
| `AUDIOSHAKE_CALLBACK_UNAVAILABLE` | A callback URL could not be minted. The job polls. |

## Limits

| Limit | Value |
|---|---|
| Input size | 2,000,000,000 bytes |
| Output artifact | 6 GiB |
| Result document | 64 MiB |
| Stem targets | 1 to 20 |
| Music regions | at most 200 |
| Pickups | 400 at 20 seconds |
| Presigned media URL | 6 hours |
| API request timeout | 20 seconds |

## Related

- [Async jobs](async-jobs.md)
- [Catalog](catalog.md)
- [Pricing and cost](pricing-and-cost.md)
- [Providers](providers.md)
