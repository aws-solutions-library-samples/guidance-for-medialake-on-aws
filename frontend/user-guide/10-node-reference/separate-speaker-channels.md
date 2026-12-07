# Separate Speaker Channels

`separate-speaker-channels` · latest **1.0.0** · runs as `lambda`

> Writes one audio file per diarized speaker — the SAME DURATION as the source, carrying that speaker's audio where they speak and silence everywhere else — plus a speaker_manifest.json side-car.

Writes one audio file per diarized speaker — the SAME DURATION as the source, carrying that speaker's audio where they speak and silence everywhere else — plus a speaker_manifest.json side-car. This is m2cv6's 'Separate speaker channels' state. Aligned rather than concatenated on purpose: every output shares the source's clock, so the transcript, the WebVTT and the speakers side-car remain valid for it, where a concatenated channel would invalidate every timecode already published about the asset. Adjacent sentences from one speaker are merged across gaps up to mergeGapSeconds (m2cv6's 0.5) so a continuous utterance is not chopped into fragments by breaths, and each segment edge gets a short fade (m2cv6's 10 ms) because a hard cut from silence is audible as a click on every boundary. Reads labelled rows from Cluster Speakers — times and labels, no text — so it can run in parallel with transcript assembly. An unlabelled sentence appears in NO channel: its speaker is genuinely unknown, and attributing it would put one person's voice in another's file.

### Inputs

- `labels` (required) — any. Cluster Speakers' output: rows of {id, start, end, speaker_id}. Read for times and labels only.

### Outputs

- `channels` — audio. {channel_mode, num_speakers, output_bucket, speaker_manifest_key, speakers{speakerId: {wav_key, num_sentences, num_segments, total_speech_sec}}, source_audio_uri}. Total on both the success and the nothing-to-separate paths.
- `failure` — any. Failure.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `labels` |  | Cluster Speakers' output: rows of {id, start, end, speaker_id}. Read for times and labels only. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `channels` |  | {channel_mode, num_speakers, output_bucket, speaker_manifest_key, speakers{speakerId: {wav_key, num_sentences, num_segments, total_speech_sec}}, source_audio_uri}. Total on both the success and the nothing-to-separate paths. |
| `failure` |  | Failure |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioUri` | Audio Uri | `text` | wired |  |  | s3:// URI of the PCM WAV to separate. Normally {{nodes.<normalize>.output.normalized.uri}} — the full-quality derivative, because a speaker channel is for listening. The output preserves the source's sample rate, width and CHANNEL COUNT rather than normalising them; point this at a mono derivative if mono output is wanted. |
| `utterancesPath` | Utterances Path | `text` | wired | `utterances` |  | Dot path to Cluster Speakers' labelled rows in the primary input. |
| `utterancesArtifact` | Utterances Artifact | `json` | wired |  |  | The labelled rows as an artifact reference, preferred over the path when the producer writes them to S3. An unresolved reference is refused rather than falling back, which would report 'no labelled speakers' and blame the clustering step. |
| `utterancesRef` | Utterances Ref | `array` | wired |  |  | The labelled rows supplied directly as a whole-value reference. |
| `channelMode` | Channel Mode | `text` | wired | `aligned` |  | 'aligned' (m2cv6's default) keeps the asset's own clock: the speaker's audio sits where they spoke and everything else is silence, so the file lines up sample-for-sample with the source, the transcript and every other speaker's channel. 'compact' emits only the speaker's speech concatenated with compactGapSeconds of silence, so the file is as long as they actually spoke — it is therefore on its OWN timeline, and the manifest carries a per-speaker time_map (original_start/original_end/compact_start/compact_end) which is the only way back to asset time. Anything else is REFUSED rather than defaulted, because defaulting publishes the wrong timeline with no error. |
| `mergeGapSeconds` | Merge Gap Seconds | `number` | wired |  |  | Two segments of one speaker closer than this become one (m2cv6's merge_gap_sec, 0.5). Without it, breaths and short pauses inside a continuous utterance are silenced and the result sounds gated rather than isolated. The manifest records sentence and merged-segment counts separately so the collapse is visible. |
| `fadeMs` | Fade Ms | `number` | wired |  |  | Ramp length at each segment edge (m2cv6's fade_ms, 10.0). A hard cut from silence to full amplitude mid-waveform is a step discontinuity, audible as a click twice per segment. The ramp is applied INSIDE the segment, so it costs a few milliseconds of that speaker's own audio rather than leaking audio from the silence either side. |
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |
| `compactGapSeconds` | Compact Gap Seconds | `number` | wired |  |  | Silence inserted between two non-adjacent segments in compact mode (m2cv6's compact_gap_sec, 0.1), so concatenated speech does not run together into one breathless take. Ignored when channelMode is 'aligned'. Validated in both modes so a negative value is refused whichever mode runs. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes one audio file per diarized speaker — the SAME DURATION as the source, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
