# Transcribe Window (Submit & Wait)

`transcribe-window-submit` · latest **1.0.0** · runs as `task_token`

> Submits ONE planned window's transcription as an async Models job and parks the Map iteration on a Step Functions task token until the job's completion event resumes it.

Submits ONE planned window's transcription as an async Models job and parks the Map iteration on a Step Functions task token until the job's completion event resumes it. No Lambda runs while the job queues, so a backlog of any depth costs wall time rather than a timeout. Pair with transcribe-window-collect after the Map.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `windows` |  | A map-items chunk of exactly ONE planned window (chunk_size 1). One iteration holds one task token, so it can wait on exactly one job. The audio is NOT read from here — configure audioS3Uri. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | event_source + job_id of the queued job, plus the window's index/start/end/content_seconds/region_count. After the wait resumes, map-items folds the completion callback onto this document; transcribe-window-collect reads job_id off it and fetches the result. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioS3Uri` | Audio (s3:// URI) | `text` | config |  |  | The 16 kHz mono ASR derivative. Required rather than inferred: a Map iteration's input is its chunk of windows and carries no audio, so there is nothing to fall back to, and falling back to a stale key would decode the wrong asset and report success. Every window decodes this SAME unchanged file — that is what keeps the returned cues in asset time. |
| `model` | Model | `text` | config |  |  | Models Service alias or provider model id. Defaults to the same alias the whole-asset path uses, so the two cannot drift onto different models. |
| `maxContentSeconds` | Max speech per window (seconds) | `number` | config |  |  | A window carrying more speech than this is REFUSED, with the number, instead of attempted. Leave empty to derive it from the beam width, which is what you want: beam search runs a decoder pass per beam per token, so the budget is 700 s at width 1 (700 * 1.121 = 785 s of a 900 s Lambda) and halves to 350 s at m2cv6's width of 2. Setting a fixed value here overrides that derivation, so an operator who has measured their own model is not second-guessed — but a value too high for the width buys back the timeout this refusal exists to replace. |
| `modelMaxInputSeconds` | Model input ceiling (seconds) | `number` | config |  |  | The model's own AUDIO_MAX_INPUT_SECONDS, if you want this node to enforce it too. This is a SECOND and different ceiling from the one above: that one bounds wall clock (how much speech a 900 s Lambda can decode), this one bounds input length, and for whisper-large-v3-turbo-onnx it is 300 s — lower than the 350 s the beam-2 derivation yields. Leave empty and the ASR image enforces it itself and refuses with its own number, which is safe; set it and the refusal happens here instead, before a job is spent, with both ceilings named. Deliberately not defaulted: CDK owns the per-model value, so a constant here would drift from the model registry. |
| `language` | Language | `text` | config |  |  | ISO 639-1 code (e.g. 'en'). REQUIRED with the internal Whisper runner, which cannot auto-detect: an empty value is refused rather than returning an empty transcript. Every window reports the language it decoded; the output publishes the set found and the LOWEST confidence, so a disagreement between windows is visible instead of averaged away. |
| `translate` | Translate to English | `boolean` | config | `false` |  | Ask the model for an English translation rather than a transcription in the source language. |
| `beamSize` | Beam size | `number` | config |  |  | 1..5; empty uses the model's own default of 1 (greedy). m2cv6 runs 2, and with the per-window fan-out that is now affordable — the capacity objection to it was the whole-asset 900 s wall, which no longer applies. Note that a wider beam SHRINKS the content ceiling proportionally, so widening the beam without narrowing plan-time-windows' windowSeconds trades one refusal for another. |
| `initialPrompt` | Initial prompt | `textarea` | config |  |  | Domain vocabulary handed to the decoder as prior text so it does not consistently mis-spell it. Not transcribed and absent from the output. |
| `mergeGapSeconds` | Merge gap (seconds) | `number` | config | `2.0` |  | Regions inside this window closer than this are decoded as one contiguous span. Identical to the whole-asset path's default and pinned against it by a test — a decoder wants context more than tight boundaries. |
| `minWindowSeconds` | Minimum decode span (seconds) | `number` | config | `5.0` |  | A decode span shorter than this is padded up to it. Whisper does not return nothing on a fragment, it repeats — one short region measured ninety-odd repetitions of a single word. |
| `padSeconds` | Pad (seconds) | `number` | config | `0.5` |  | Lead-in and tail added to every decode span. Load-bearing and measured; do not change it without deploying and measuring repeats, because the decoder is not deterministic. |
| `timeout_seconds` | Wait budget (seconds) | `number` | config | `10800` |  | How long this window's iteration may stay parked on its job before Step Functions fails it. This is the ONLY clock on the wait: no Lambda is running while the job sits in the Models Service queue, so a large backlog costs wall time, not a timeout. Sized for the backlog, not the decode — one window decodes in minutes, but 38 assets' windows submitted at once queue for far longer. |
| `transientRetries` | Resubmits on an infrastructure failure | `number` | config | `1` |  | When Step Functions retries this iteration after its job failed, the Models Service's idempotency key hands back the SAME failed job. If that job failed for an INFRASTRUCTURE reason (a signature skew, a throttle, a connection reset) it is resubmitted under a fresh key, up to this many times. Failures about the work itself (out of memory, a timeout, a bad request) are never resubmitted. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits ONE planned window's transcription as an async Models job and parks |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
