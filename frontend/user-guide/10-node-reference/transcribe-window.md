# Transcribe Windows

`transcribe-window` · latest **1.0.0** · runs as `lambda`

> Transcribes a long asset window by window — one async Models job per window, all submitted before any is awaited, so they decode concurrently and the pipeline pays the SLOWEST window rather than the…

Transcribes a long asset window by window — one async Models job per window, all submitted before any is awaited, so they decode concurrently and the pipeline pays the SLOWEST window rather than the sum. Use it in place of Submit Speech Transcription -> Wait For Async Job -> Collect Speech Transcription when an asset is too long for a single pass: one Models job is one model invocation on a Lambda pinned at 900 s, and at this deployment's measured real-time factor of ~1.121 that decodes about 800 s of speech, so an asset of 13 minutes or more cannot be transcribed in one pass at all. Reads its windows from Plan Time Windows' 'items' — which is also the key inside a Map Items chunk, so it serves a direct edge and a Map processor slot unchanged. The ASR crops per region and returns cues in ASSET time, so windows merge by concatenation with no offset arithmetic; there is no per-window offset to get wrong.

### Inputs

- `windows` — any. Plan Time Windows' output, whose 'items' are the windows to decode. The audio is NOT read from here — a window carries a timeline, not a file — so audioS3Uri must be configured.

### Outputs

- `transcript` — any. segments (all windows' cues concatenated, in asset time), segment_count, window_count, per-window job ids and wait times, waited_seconds (the slowest window, not the sum), plus the detected language and the LOWEST language confidence across the windows.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `windows` |  | Plan Time Windows' output, whose 'items' are the windows to decode. The audio is NOT read from here — a window carries a timeline, not a file — so audioS3Uri must be configured. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | segments (all windows' cues concatenated, in asset time), segment_count, window_count, per-window job ids and wait times, waited_seconds (the slowest window, not the sum), plus the detected language and the LOWEST language confidence across the windows. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioS3Uri` | Audio (s3:// URI) | `text` | config |  |  | The 16 kHz mono ASR derivative. Required rather than inferred: a Map iteration's input is its chunk of windows and carries no audio, so there is nothing to fall back to, and falling back to a stale key would decode the wrong asset and report success. Every window decodes this SAME unchanged file — that is what keeps the returned cues in asset time. |
| `model` | Model | `text` | config |  |  | Models Service alias or provider model id. Defaults to the same alias the whole-asset path uses, so the two cannot drift onto different models. |
| `maxContentSeconds` | Max speech per window (seconds) | `number` | config |  |  | A window carrying more speech than this is REFUSED, with the number, instead of attempted. Leave empty to derive it from the beam width, which is what you want: beam search runs a decoder pass per beam per token, so the budget is 700 s at width 1 (700 * 1.121 = 785 s of a 900 s Lambda) and halves to 350 s at m2cv6's width of 2. Setting a fixed value here overrides that derivation, so an operator who has measured their own model is not second-guessed — but a value too high for the width buys back the timeout this refusal exists to replace. |
| `modelMaxInputSeconds` | Model input ceiling (seconds) | `number` | config |  |  | The model's own AUDIO_MAX_INPUT_SECONDS, if you want this node to enforce it too. This is a SECOND and different ceiling from the one above: that one bounds wall clock (how much speech a 900 s Lambda can decode), this one bounds input length, and for whisper-large-v3-turbo-onnx it is 300 s — lower than the 350 s the beam-2 derivation yields. Leave empty and the ASR image enforces it itself and refuses with its own number, which is safe; set it and the refusal happens here instead, before a job is spent, with both ceilings named. Deliberately not defaulted: CDK owns the per-model value, so a constant here would drift from the model registry. |
| `maxWaitSeconds` | Max wait for the job (seconds) | `number` | config | `780` |  | How long to poll this window's job before giving up. Kept under the node's own 870 s timeout with room for the middleware's timeout guard (which fires 30 s early), so an overrun surfaces as this node's message naming the window rather than as a SIGALRM. |
| `pollIntervalSeconds` | Poll interval (seconds) | `number` | config | `10` |  | Seconds between job-status polls. 10 s bounds the overshoot past completion to 10 s and costs ~78 requests on the worst-case wait. |
| `language` | Language | `text` | config |  |  | ISO 639-1 code (e.g. 'en'). REQUIRED with the internal Whisper runner, which cannot auto-detect: an empty value is refused rather than returning an empty transcript. Every window reports the language it decoded; the output publishes the set found and the LOWEST confidence, so a disagreement between windows is visible instead of averaged away. |
| `translate` | Translate to English | `boolean` | config | `false` |  | Ask the model for an English translation rather than a transcription in the source language. |
| `beamSize` | Beam size | `number` | config |  |  | 1..5; empty uses the model's own default of 1 (greedy). m2cv6 runs 2, and with the per-window fan-out that is now affordable — the capacity objection to it was the whole-asset 900 s wall, which no longer applies. Note that a wider beam SHRINKS the content ceiling proportionally, so widening the beam without narrowing plan-time-windows' windowSeconds trades one refusal for another. |
| `initialPrompt` | Initial prompt | `textarea` | config |  |  | Domain vocabulary handed to the decoder as prior text so it does not consistently mis-spell it. Not transcribed and absent from the output. |
| `mergeGapSeconds` | Merge gap (seconds) | `number` | config | `2.0` |  | Regions inside this window closer than this are decoded as one contiguous span. Identical to the whole-asset path's default and pinned against it by a test — a decoder wants context more than tight boundaries. |
| `minWindowSeconds` | Minimum decode span (seconds) | `number` | config | `5.0` |  | A decode span shorter than this is padded up to it. Whisper does not return nothing on a fragment, it repeats — one short region measured ninety-odd repetitions of a single word. |
| `padSeconds` | Pad (seconds) | `number` | config | `0.5` |  | Lead-in and tail added to every decode span. Load-bearing and measured; do not change it without deploying and measuring repeats, because the decoder is not deterministic. |
| `transientRetries` | Retries on an infrastructure failure | `number` | config | `1` |  | How many times a window whose job failed for an INFRASTRUCTURE reason — a signature skew, a throttle, a connection reset — is resubmitted. Failures about the work itself (out of memory, a timeout, a bad request) are never retried, because re-running them turns one clear error into several. The resubmission happens inside the same invocation, which is what gives it a new idempotency key and therefore a new job; a Step Functions retry of the iteration would present the same key and be handed the same failed job back. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Transcribes a long asset window by window — one async Models job per window, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
