# Generate WebVTT

`generate-webvtt` · latest **1.0.0** · runs as `lambda`

> Generates a WebVTT track from pipeline artifacts.

Generates a WebVTT track from pipeline artifacts. It implements track_kind=thumbnails: given an interval-spaced frame image sequence (e.g. from mediaconvert-submit frame capture), it writes a thumbnail track next to the frames for progress-bar scrub previews. The track_kind field is the extension point for future kinds (e.g. chapters, metadata cues).

The asset poster (`output.poster`) is the frame `poster_frame_seconds` into the media (default 3) rather than the first frame, chosen with the same arithmetic as the scrub cues; a shorter media uses its last frame and `0` restores the first-frame poster. The output carries `poster.frame_index` and `poster.seconds`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | Upstream payload carrying the frame set: a frame_manifest (mediaconvert-proxy-finalize output) or a frames prefix. Optional when frames_prefix is configured explicitly. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `vtt` |  | Location of the generated .vtt plus ready-to-register components for representation-register: output.component (the VTT alone) and output.components (the frame-sequence component + its WebVTT index, with output.technical and output.source_asset_id forwarded for a derive registration). |
| `poster` |  | The frame poster_frame_seconds into the media (default 3; the last frame for a shorter media) as a single-file image: output.poster.uri plus output.poster.components for a derive registration with purposes ["thumbnail"]. Gives a video asset the poster the grid and detail player use; the frame_sequence scrub track is a separate representation. |
| `failure` |  | Emitted when track generation fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `track_kind` | Track Kind | `select` | config | `thumbnails` |  | The kind of WebVTT track to generate. Only 'thumbnails' is implemented; new kinds are added as additive options. |
| `frames_prefix` | Frames Prefix | `text` | config | `` |  | s3://bucket/prefix/ of the frame image sequence. Leave blank to auto-resolve from the upstream payload (frame_manifest or frames_prefix/frame_prefix fields). |
| `interval_seconds` | Frame Interval (seconds) | `number` | config | `1` |  | Seconds between consecutive frames. Falls back to the upstream frame_manifest interval, then 1. |
| `poster_frame_seconds` | Poster Frame (seconds) | `number` | config | `3` |  | How many seconds into the media the poster frame is taken. The frame covering that second is copied out as the asset's poster (output.poster) — a few seconds in is usually more representative than a first frame, which is often a slate or a fade-in. A media shorter than this uses its last frame; 0 uses the first frame. Surfaces that look the frame up from the scrub track at display time follow the deployment's poster_frame_seconds setting instead. |
| `duration_seconds` | Media Duration (seconds) | `text` | config | `` |  | Total media duration used to clamp the final cue (e.g. {{nodes.proxy_finalize.output.technical.duration_seconds}}). Optional; when absent the last cue spans a full interval. |
| `url_style` | Cue URL Style | `select` | config | `relative` |  | How cue image URLs are written. 'relative' (paths resolved against the VTT location — browser-playable, survives prefix copies, needs no signing) or 'absolute' (full s3:// URIs for machine consumers; browsers cannot fetch s3:// URLs, so downstream must rewrite or sign them). |
| `vtt_filename` | VTT Filename | `text` | config | `thumbnails.vtt` |  | Filename of the generated track, written into the frames prefix. |
| `fail_on_empty` | Fail On Empty Frame Set | `boolean` | config | `true` |  | When true, an empty frame set fails the node; when false, the node reports status 'skipped' and produces no track. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Generates a WebVTT track from pipeline artifacts. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
