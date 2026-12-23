# Audio Normalize (canonical WAV, Fargate)

`audio-normalize-fargate` · latest **1.0.0** · runs as `ecs_fargate`

> Decodes the audio essence of any ffmpeg-decodable source (audio file, or the audio track of a video container) into a canonical PCM WAV analysis master — deterministic decode, explicit sample rate…

Decodes the audio essence of any ffmpeg-decodable source (audio file, or the audio track of a video container) into a canonical PCM WAV analysis master — deterministic decode, explicit sample rate and channel layout — for timing-sensitive audio intelligence (music detection, source separation, structure analysis). MP3 and other lossy decoders introduce 20-40 ms timing offsets that beat/downbeat tracking cannot tolerate; every audio-intelligence model reads this WAV, never the source container. Optionally also emits a 16 kHz mono derivative for speech/lyrics models. The source is read by streaming through a loopback range proxy (never staged on ephemeral disk); outputs are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register. Sources with no audio stream skip gracefully (proxy: null contract), so the node is safe in mixed audio+video pipelines.

### Runtime

Runs on ECS Fargate, so a whole original of any length can be decoded: the state's
`timeout_seconds` (default 4 hours) is the only wall clock, and `heartbeat_seconds` bounds a task
that never starts. The Analysis Audio Pipeline uses it. It runs the handler of
[Audio Normalize (canonical WAV)](../audio-normalize/README.md), the Lambda node, so both produce
the same analysis WAV; use that one for steps that usually reuse an existing WAV.

### Source

This node holds no handler of its own. Its image copies `audio-normalize/1.0.0/src/` (the handler
and its `requirements.txt`), so a fix to that handler ships in both nodes. The image build hashes
that folder too, so a change there rebuilds this image. Lint gate G28 refuses a second copy of the
handler in this folder.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source media to normalize — an audio file, or a video whose audio track is extracted. Resolved from the upstream ingest payload (detail.uri / location.uri / s3_uri / bucket+key) or an explicit Source URI. Read by streaming, so source size is not bounded by the function's ephemeral storage. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `normalized` |  | Canonical PCM WAV analysis master (managed origin) under output.normalized (null when emit_analysis_master is off), output.analysis_profile facts, an optional output.asr_derivative (16 kHz mono WAV, identity-addressed), and output.source_representation_id when the source was resolved through the Asset Service. output.reused is true when the ASR derivative was taken from the catalog instead of decoded. |
| `failure` |  | Emitted when audio decoding or normalization fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source media. Leave blank to auto-resolve from the upstream payload (detail.uri / location.uri / s3_uri / bucket+key, or the canonical asset path). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the normalized audio belongs to (used for the Derived key + downstream registration). Defaults to the ingest asset id resolved from the upstream payload. With no explicit source_uri and no upstream location, this is the asset whose source/original is resolved and streamed. |
| `source_representation_id` | Source representation id | `text` | config | `` |  | The representation 'source_uri' points at — normally {{nodes.<presign>.output.representation_id}}. Emitted as output.source_representation_id for exact lineage, and used by the reuse check so a derivative made from an older source version is not reused. When empty and the source is resolved through the Asset Service, the resolver's id is used. |
| `sample_rate` | Sample Rate | `select` | config | `44100` |  | Analysis-master sample rate in Hz. 44.1 kHz preserves full musical bandwidth and is what structure/beat models expect. |
| `channels` | Channels | `select` | config | `2` |  | Analysis-master channel count (multichannel sources are downmixed). |
| `emit_asr_derivative` | Emit 16 kHz Mono Derivative | `boolean` | config | `false` |  | Also produce a 16 kHz mono PCM WAV derivative (the input profile speech/lyrics models expect). Derived from the analysis master, not the source, so both share one decode. |
| `emit_analysis_master` | Publish analysis master | `boolean` | config | `true` |  | Publish the full-rate PCM analysis master (output.normalized). Default on. Turn OFF for a speech-only pipeline: the master is still decoded as the intermediate the ASR derivative is made from, but is not written to Derived and output.normalized is null (downstream registration skips). Requires 'emit_asr_derivative' when off. |
| `reuse_existing_asr` | Reuse existing ASR derivative | `boolean` | config | `true` |  | When emit_analysis_master is off: if this asset already has the identity-addressed ASR derivative (purpose analysis/speech, profile wav-16000-1ch, and the same source lineage when source_representation_id is set), return it as output.asr_derivative without decoding the master. output.reused reports the outcome. Turn off to force a fresh decode. |
| `usePartial` | Process a partial clip | `boolean` | config | `false` |  | Process only the region named by markInOut (m2cv6's input_config.use_partial). The clip's timeline becomes the pipeline's — every downstream cue, word and speaker time is relative to markInOut[0], exactly as in m2cv6 — and the offset is published as output.partial.offset_seconds, which is the only way back to asset time. Silently disabled for a source of 10 s or less: there is not enough audio to diarize a clip of. |
| `markInOut` | Mark in / out (seconds) | `text` | config |  |  | [in, out] in seconds, used only when usePartial is on (m2cv6's input_config.mark_in_out). The out point is CLAMPED to the source duration; the in point is not — one past the end is refused, because clamping it would silently process a different region than was asked for. The resulting clip must be at least 10 s. |
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `14400` |  | Wall-clock budget for the whole decode — the Step Functions state timeout. The Fargate task is stopped and the node fails with States.Timeout when exceeded. A streamed decode runs at a few seconds per GiB of source; the default covers multi-hour originals with margin. |
| `heartbeat_seconds` | Heartbeat Window (seconds) | `number (integer)` | config | `600` |  | How long the state waits between container heartbeats before failing with States.HeartbeatTimeout. The container heartbeats every 60s for its whole life, so this window only fires when the task never started (image pull failure, capacity) or died without reporting. Raise it only if task cold starts in your environment exceed the default. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Decodes the audio essence of any ffmpeg-decodable source (audio file, or the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
