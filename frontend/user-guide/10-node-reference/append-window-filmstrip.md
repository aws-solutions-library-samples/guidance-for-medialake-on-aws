# Append Window Filmstrip

`append-window-filmstrip` · latest **1.0.0** · runs as `lambda`

> Captures a live window's frames at each configured size into the hour's managed still/filmstrip with a WebVTT scrub index, plus 7-day faces frames; the ocr crop is a setting. Seal re-registers.

Captures frames for one media window of a live hour and keeps the hour's single
`still/filmstrip` representation current: a hover-scrub track for the player and
name-card crops for the hour's lower-third read, without decoding the hour again when it
closes. Runs in a container with the static ffmpeg from `imageio-ffmpeg`.

Frames go only to Media Lake's managed Derived bucket, for every hour. The node opens no
TAMS integration and makes no store call.

```
tenant/{tenant}/assets/{asset}/representations/rep-filmstrip-{hash}/
    thumbnails-{sha256(vtt)[:16]}.vtt    index (one per version)
    scrub/{t_ms:08d}.jpg                 320 px, full frame (default)
    ocr/{t_ms:08d}.jpg                   bottom 0.33 of the picture, 960 px (default)
    faces/{t_ms:08d}.jpg                 1.1.0: full frame, 1280 px, ephemeral (7 days)
```

`t_ms` is the frame's time on the hour's timeline. Frame keys are time-addressed and
never rewritten; the index is content-addressed, so every version keeps its own.

### Modes

- **`window`** (default). Wire it after `stage-media-range` 2.0.0 (`stage: video`):
  `clipUri: {{nodes.fetch.output.video.uri ?? null}}`, `clipOffsetSeconds` and
  `clipDurationSeconds` from `video.offset_seconds` / `video.duration_seconds` (also
  `?? null`), `sliceStartSeconds` / `sliceEndSeconds` from `slice.start_seconds` /
  `slice.end_seconds`. The node grabs one frame at every multiple of `intervalSeconds`
  inside the slice (aligned to the hour's time 0) at every size in `frameSizes`, skips
  times already stored at every size, publishes the rest, rebuilds the index from a
  listing of the scrub size, and registers a new version only when the index has more
  frames than the stored one.
- **`seal`**. Run once per hour after the hour closes. Captures nothing, rebuilds the
  index from storage with the stored interval and sizes, and registers unconditionally
  (equal hashes are reaffirmed, which re-upserts every component and location).

### Representation

`purposes: [still/filmstrip]`, `structure: frame_sequence`, components `index` (WebVTT,
cue payloads relative to the VTT: `scrub/00012000.jpg`), `frames` (the scrub size's
prefix) and `frames.{name}` for every other size (`frames.ocr` by default). Every
location is `origin: managed`, so the resolver serves the VTT and its frames through
CloudFront `/media/thumb`. `technical`: `media_type`, `format`, `interval_seconds`,
`frame_count`, `frame_sizes`, `covered_until_seconds`.

### Configuration

- `intervalSeconds`: 1–10, default 2. `frameSizes`: 1–4 `{name, width, crop,
  crop_fraction?}`, exactly one with `role: scrub`. A window whose interval or sizes
  differ from the hour's stored filmstrip is refused: its frames would not line up.
- `maxFramesPerWindow`: 1–600, default 300; a slice that needs more is refused before
  decoding.
- `ocrCropFraction` and `ocrCropFractionBySource` (1.1.1, window mode): the `ocr` size's
  crop, in (0, 1] (1 = the full frame), for the pipeline and per live source asset id
  (read against `sourceAssetId`, which falls back to the input's `source_asset_id`); the
  per-source value wins. Empty keeps the `ocr` entry of `frameSizes`. When the hour's stored
  sizes differ from the configured ones only in crop, the window captures the stored sizes
  and reports `frame_sizes_kept: true`: an open hour keeps the crop it was opened with, and
  a new crop applies from the next hour. Output `ocr_crop_fraction` is the crop captured.
- `ephemeralFrameSizes` (1.1.0, window mode): 0–2 sizes with the `frameSizes` rules but
  no `role`, names unique across both lists (else `FILMSTRIP_SIZES_INVALID`). The live
  filmstrip pipeline 1.1.0 sets `[{name: faces, width: 1280, crop: full}]` for the hour
  pipeline's face detection.

### Ephemeral sizes (1.1.0)

Each stored size carries `retention: permanent | ephemeral` in `technical.frame_sizes`.
Ephemeral sizes are captured on the same grid, in the same ffmpeg decode, but they are
never in the VTT index and never a registered component, in window **and** seal mode, so
`frames.faces` is never registered. They are published with the tags
`medialake:pending=true` and `medialake:retention=ephemeral`; clearing the pending tag
after the window's registration keeps the retention tag, so the Derived bucket's
`ExpireEphemeralFrames` rule deletes them 7 days after they were written. About 1,800
frames, 150–250 MB per source-hour.

**Hours opened before the upgrade.** When the hour's stored sizes equal the configured
`frameSizes` and it stored no ephemeral size, the window captures the stored sizes only
and reports `faces_size: absent` with `ephemeral_sizes_skipped: ["faces"]`. The hour keeps
its `scrub` and `ocr` frames (and its name-card reads), and the hour pipeline's faces
branch skips it (`no_faces_frames`). Only a real conflict is refused: a stored size missing
from the configuration, a size with the same name and a different width or crop, or a
different interval.

Output fields (1.1.0): `faces_size` (`present`, `absent` or `none`) and
`ephemeral_sizes_skipped`.

### Outcomes

`skipped` with `reason`:

| Reason | When |
|---|---|
| `no_video` | `clipUri` is null or empty (the window staged no picture); no HTTP, S3 or ffmpeg call is made |
| `no_frames` | no frame decoded and none was stored for the window |
| `not_larger` | the rebuilt index is not larger than the stored one |
| `no_filmstrip` | seal: no frames stored for the hour |
| `asset_not_active` | the hour is trashed, archived, purging or gone (lifecycle check, or a 409 confirmed by a re-check) |
| `conflict` | window: three lost version races; the next window or the seal registers |
| `seal_failed` | seal: S3 errors, 5xx answers or races on three attempts; the hour keeps its last version |

A lost race is a 400 whose text contains "changed concurrently" (the register route does
not map the repository's `WriteConflict` to 409), or a 409 on an asset that is still
active. Other 4xx are permanent; 5xx is transient in window mode.

Published copies carry the Derived bucket's `medialake:pending` tag until registered.
The frames components are prefixes, which the registration cannot clear, so the node
clears the tag on its window's frames once they belong to an active hour's filmstrip.

### Versions

- **1.1.1**: the `ocr` crop is a setting (`ocrCropFraction`, `ocrCropFractionBySource`),
  and a crop change keeps an open hour's stored crop instead of refusing its windows. Found
  on a test deployment, where a squeeze-back news layout puts the name card at 37–47 % of the frame
  height, outside the bottom third. Otherwise 1.1.0.
- **1.1.0**: `ephemeralFrameSizes` (person-faces): ephemeral sizes captured beside
  the permanent ones, tagged for the 7-day `ExpireEphemeralFrames` rule, excluded from the
  index and the components in window and seal mode; `technical.frame_sizes` records each
  size's `retention`; an hour opened without them continues with its stored sizes
  (`faces_size: absent`). Otherwise 1.0.1.
- **1.0.1**: registers the index and frame prefixes by storage root and key
  (`managed:derived`), the only Location shape the asset service accepts. Otherwise 1.0.0.
- **1.0.0**: first version.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `window` |  | Usually stage-media-range's staged window (window mode) or the hour pipeline's readiness step (seal mode). Supplies asset_id when 'assetId' is not configured. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `filmstrip` |  | What the run did to the hour's filmstrip. Status is 'skipped' with a reason when nothing was registered. |
| `failure` |  | Emitted on a configuration error, a register contract error, or a transient failure that outlasts the retries. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mode` | Mode | `select` | config | `window` |  | 'Window' captures one window's frames and registers when the index grew. 'Seal' captures nothing and re-registers the hour's complete set, once, after the hour closes. |
| `assetId` | Asset ID | `text` | config | `` |  | The hour asset. If blank, falls back to the upstream output's asset_id, then params.asset_id. |
| `clipUri` | Clip URI | `text` | config | `` |  | Window mode: s3:// URI of the staged clip, normally {{nodes.fetch.output.video.uri ?? null}}. Empty or null means the window staged no picture; the run ends skipped (no_video). |
| `clipOffsetSeconds` | Clip Offset (seconds) | `number` | config |  |  | Window mode: where the clip starts on the hour's timeline. |
| `clipDurationSeconds` | Clip Duration (seconds) | `number` | config |  |  | Window mode: the clip's length. |
| `sliceStartSeconds` | Slice Start (seconds) | `number` | config |  |  | Window mode: start of the window's slice on the hour's timeline. |
| `sliceEndSeconds` | Slice End (seconds) | `number` | config |  |  | Window mode: end of the window's slice on the hour's timeline (at most 600 s after its start). |
| `intervalSeconds` | Interval (seconds) | `number` | config | `2` |  | One frame every this many seconds, on a grid aligned to the hour's time 0. Must equal the value the hour's filmstrip was started with; seal mode uses the stored value. |
| `frameSizes` | Frame Sizes | `json` | config | `[{"name": "scrub", "role": "scrub", "width": 320, "crop": "f…` |  | 1 to 4 sizes captured at every frame time: {name, width (160-1920), crop ('full' or 'bottom'), crop_fraction (for 'bottom', in (0, 1])}. Names match ^[a-z][a-z0-9_]{0,15}$ and are unique; exactly one size has role 'scrub' (its frames are the scrub track). These are the permanent sizes (1.1.0 stores each with retention: permanent). Must equal the permanent sizes the hour's filmstrip was started with; seal mode uses the stored sizes and registers the permanent ones only. |
| `ephemeralFrameSizes` | Ephemeral Frame Sizes | `json` | config | `[]` |  | Window mode (1.1.0): 0 to 2 extra sizes captured at every frame time for the hour pipeline's face detection, with frameSizes' rules but no role; names are unique across both lists. Ephemeral frames are never in the scrub index or a registered component, carry the medialake:retention=ephemeral tag and are deleted by the Derived bucket after 7 days. An hour opened without them captures its stored sizes only and reports faces_size: absent. An invalid list fails with FILMSTRIP_SIZES_INVALID. |
| `ocrCropFraction` | Name Card Crop | `number` | config |  |  | Window mode (1.1.1): the bottom fraction of the frame the ocr size keeps, in (0, 1]; 1 captures the full frame. Overrides the ocr entry of frameSizes; empty keeps it. A new value applies from the next hour (an open hour keeps the crop it was opened with). |
| `ocrCropFractionBySource` | Name Card Crop Per Source | `json` | config | `{}` |  | Window mode (1.1.1): a map of live source asset id to its own ocr crop fraction, for a channel whose layout puts the name card elsewhere. Wins over ocrCropFraction for that source. |
| `sourceAssetId` | Source Asset ID | `text` | config | `` |  | Window mode (1.1.1): the live source the window is on, read against ocrCropFractionBySource. Falls back to the upstream output's source_asset_id. |
| `maxFramesPerWindow` | Max Frames Per Window | `number (integer)` | config | `300` |  | Window mode: a slice that needs more frame times than this is refused before decoding. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Captures a live window's frames at each configured size into the hour's |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
