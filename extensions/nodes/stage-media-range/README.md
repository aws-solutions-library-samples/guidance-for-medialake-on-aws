# Stage Media Range

Stages one range of an asset's media for the nodes after it, whatever the asset is. A live source's range (the asset, or the source a derived asset was cut from, has a `source` location) is read through the owning connector's generic read route (`POST /connectors/{id}/sources/{ref}/read`) and remuxed with ffmpeg's concat demuxer, every stored segment placed at its own position on the source's timeline; a file's range is cut from the resolved file. Either way the output is an audio stem (`audio.m4a`, mono 16 kHz AAC) and/or an MP4 clip (`clip.mp4`), **placed**: `origin`, `slice` and each file's `offset_seconds` let `update-asset-metadata` and `store-embeddings` slice writes move range-relative results onto the asset's timeline, so nothing in the pipeline does arithmetic. It knows no store.

Follows a `service-event-trigger` on the assets service's `MediaWindowReady` (the range comes from the trigger's `event_params`), or takes `rangeSeconds` for a pipeline staging a range of its own choosing (a Map over Plan Time Windows).

## Inputs

- `trigger` — any. A MediaWindowReady trigger whose event_params declare `asset_id`, `source_asset_id`, `range {start, end}` (nanoseconds) and `window_id`; or any input when `rangeSeconds` is configured.

## Outputs

- `staged` — audio, video, data. `asset_id`, `source_asset_id`, `window_id`, `media` (`source` | `file`), `range {start, end, duration_seconds}`, `origin`, `slice {start_seconds, end_seconds}`, `audio {uri, offset_seconds, …}`, `video {uri, offset_seconds, has_audio, …}`, `holes`, `tracks`.

## Parameters

- `stage` — `both` (default), `audio` or `video`: what to build. A split source's unneeded track is not downloaded.
- `audioFormat` — 2.1.0: `m4a` (default, mono 16 kHz AAC in `audio.m4a`) or `wav` (the same stem as 16-bit PCM in `audio.wav`, which the speaker voiceprint model reads).
- `alignAudioToRange` — 2.1.0: cut the audio stem to exactly the range, so its time 0 is the range's start (a leading hole is silence).
- `rangeSeconds` — `{start, end}` in seconds on the asset's timeline, when no trigger carries a range. With neither, a derived asset stages its whole derivation range.
- `registerAs` — 1.0.x only: also publish the staged clip (or stem) into the managed bucket and register it as a representation of the asset. **Removed in 2.0.0** (see below).

Runs as `lambda` (HEAVY, 8 GiB of memory, 10 GiB of ephemeral storage, which is Lambda's maximum, a 900 s timeout and the `ffmpeg-python` layer). A range may download at most 4.5 GiB of media, about an hour and a half of 1080p; longer ranges need a container runtime. Memory is sized for the page cache of writing several GB to /tmp: at 3 GB an hour ran out of memory.

## 2.0.0: no registration

2.0.0 removes `registerAs` and the `registered` output: a staged range is never registered as
a representation of the asset. The live-source materialize pipeline that used it is removed,
because a derived asset plays its origin over its range, or its own store Source when its
TAMS connector writes one. A configuration that set `registerAs` simply drops it; every other
parameter and output is unchanged.

## 2.1.0: a WAV stem

2.1.0 adds `audioFormat`. `wav` stages the audio stem as 16 kHz mono 16-bit PCM
(`audio.wav`), the only input `voice-embed-submit`'s model reads. The live-hour pipeline
stages each new stretch of an hour this way before voiceprinting it: the file stays in the
step's artifact folder and expires with the execution, where `audio-normalize` would
publish a WAV per stretch into the hour asset's managed media. With `alignAudioToRange` the stem's time 0 is the range's start, so utterances timed
against the range address it directly. `m4a` stays the default and
everything else is 2.0.0's.
