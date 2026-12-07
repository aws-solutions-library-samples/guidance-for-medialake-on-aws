# Stage Media Range

`stage-media-range` · latest **1.0.0** · runs as `lambda`

> Stages one range of an asset's media as an audio stem (AAC or 16 kHz WAV) and/or MP4 clip placed on its timeline: a live source's range through its connector's read route, a file's cut from the file.

Stages one range of an asset's media for the nodes after it, whatever the asset is. A live source's range (the asset, or the source a derived asset was cut from, has a `source` location) is read through the owning connector's generic read route (`POST /connectors/{id}/sources/{ref}/read`) and remuxed with ffmpeg's concat demuxer, every stored segment placed at its own position on the source's timeline; a file's range is cut from the resolved file. Either way the output is an audio stem (`audio.m4a`, mono 16 kHz AAC) and/or an MP4 clip (`clip.mp4`), **placed**: `origin`, `slice` and each file's `offset_seconds` let `update-asset-metadata` and `store-embeddings` slice writes move range-relative results onto the asset's timeline, so nothing in the pipeline does arithmetic. It knows no store.

Follows a `service-event-trigger` on the assets service's `MediaWindowReady` (the range comes from the trigger's `event_params`), or takes `rangeSeconds` for a pipeline staging a range of its own choosing (a Map over Plan Time Windows).

### Inputs

- `trigger` — any. A MediaWindowReady trigger whose event_params declare `asset_id`, `source_asset_id`, `range {start, end}` (nanoseconds) and `window_id`; or any input when `rangeSeconds` is configured.

### Outputs

- `staged` — audio, video, data. `asset_id`, `source_asset_id`, `window_id`, `media` (`source` | `file`), `range {start, end, duration_seconds}`, `origin`, `slice {start_seconds, end_seconds}`, `audio {uri, offset_seconds, …}`, `video {uri, offset_seconds, has_audio, …}`, `holes`, `tracks`.

### Parameters

- `stage` — `both` (default), `audio` or `video`: what to build. A split source's unneeded track is not downloaded.
- `audioFormat` — 2.1.0: `m4a` (default, mono 16 kHz AAC in `audio.m4a`) or `wav` (the same stem as 16-bit PCM in `audio.wav`, which the speaker voiceprint model reads).
- `alignAudioToRange` — 2.1.0: cut the audio stem to exactly the range, so its time 0 is the range's start (a leading hole is silence).
- `rangeSeconds` — `{start, end}` in seconds on the asset's timeline, when no trigger carries a range. With neither, a derived asset stages its whole derivation range.
- `registerAs` — 1.0.x only: also publish the staged clip (or stem) into the managed bucket and register it as a representation of the asset. **Removed in 2.0.0** (see below).

Runs as `lambda` (HEAVY, 8 GiB of memory, 10 GiB of ephemeral storage, which is Lambda's maximum, a 900 s timeout and the `ffmpeg-python` layer). A range may download at most 4.5 GiB of media, about an hour and a half of 1080p; longer ranges need a container runtime. Memory is sized for the page cache of writing several GB to /tmp: at 3 GB an hour ran out of memory.

### 2.0.0: no registration

2.0.0 removes `registerAs` and the `registered` output: a staged range is never registered as
a representation of the asset. The live-source materialize pipeline that used it is removed,
because a derived asset plays its origin over its range, or its own store Source when its
TAMS connector writes one. A configuration that set `registerAs` simply drops it; every other
parameter and output is unchanged.

### 2.1.0: a WAV stem

2.1.0 adds `audioFormat`. `wav` stages the audio stem as 16 kHz mono 16-bit PCM
(`audio.wav`), the only input `voice-embed-submit`'s model reads. The live-hour pipeline
stages each new stretch of an hour this way before voiceprinting it: the file stays in the
step's artifact folder and expires with the execution, where `audio-normalize` would
publish a WAV per stretch into the hour asset's managed media. With `alignAudioToRange` the stem's time 0 is the range's start, so utterances timed
against the range address it directly. `m4a` stays the default and
everything else is 2.0.0's.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` *(required)* |  | A MediaWindowReady service-event trigger whose event_params declare asset_id, source_asset_id, connector_id, source_ref, range {start, end} (nanoseconds on the source's timeline), window_id, timeline_start, live and derived — with those the node reads nothing from the asset; or any input when rangeSeconds is configured. The run's subject is the asset the range belongs to. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `staged` |  | Where the range's media now is and where it sits on the asset's timeline. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `stage` | Stage | `select` | config | `both` |  | What to build from the range: the audio stem (audio.m4a, for speech recognition), the clip (clip.mp4, picture with sound, for frames and video models) or both. A pipeline that reads one stages only that one: a split source's video track is not even downloaded for the audio stem. The output for what was not staged is null. |
| `audioFormat` | Audio Format | `select` | config | `m4a` |  | The audio stem's encoding. m4a (default): mono 16 kHz AAC in audio.m4a, what speech recognition reads. wav: the same stem as 16-bit PCM in audio.wav, what the speaker voiceprint model (voice-embed-submit) reads; it stays in the step's artifact folder rather than the asset's managed media. |
| `alignAudioToRange` | Cut Audio To The Range | `boolean` | config | `false` |  | Cut the audio stem to exactly the range, so its time 0 is the range's start and offset_seconds is the range's: the part of the first stored segment before the range is cut, a hole at the start is silence, and the end is padded or cut to the range's length. Off (default), the stem covers the stored segments the range touches, as in 2.0.0. A file's stem is already cut to the range. |
| `rangeSeconds` | Range (seconds, when not triggered by a window) | `json` | config |  |  | {start, end} in seconds on the asset's timeline, for a pipeline that stages a range of its own choosing (a Map over Plan Time Windows). Ignored when the trigger's event_params carry a range. With neither, a derived asset stages its whole derivation range. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Stages one range of an asset's media as an audio stem (AAC or 16 kHz WAV) |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
