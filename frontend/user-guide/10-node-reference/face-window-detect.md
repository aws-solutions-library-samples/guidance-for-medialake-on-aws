# Face Window Detect

`face-window-detect` · latest **1.0.0** · runs as `lambda`

> Detects, tracks and clusters a live hour's newly covered faces frames, window by window, into hour faces F{n} through the hour's registered transient collection; passes its input through.

The faces of a live hour, window by window. Runs once per
incremental run of `live-hour-interviews-incremental` 1.7.0, on `n_prepare —go→`, before
the speaker steps. It is not outcome-routed: one output, `output`, carries the prepare
step's data unchanged plus `faces_window`. Every skip is a `faces_window.status` value,
never a route, so a skipped run still passes through.

### What one run does

1. Reads the tenant's effective face mode (`GET /entities/settings/faces`). `off` →
   `skipped: faces_off`: the hour collection the document names is deleted and the
   `hour-faces` document is replaced by `{}`.
2. Creates the `hour-faces` pipeline document when absent, with a new `assignment_id`
   (`secrets.token_hex(8)`). When its step state shows the hour already had faces, the
   document was reset or expired: it sets `retire_pending` (the assign step retires the
   old assignment's registry share first) and restarts its step state.
3. Opens or touches the hour's transient collection:
   `POST /entities/faces/transient-collections {scope: hour, key: hourAssetId}`. The
   entities domain creates it and **registers it for teardown**
   (`{prefix}-{env}-ft-hour-{tenant_hash8}-{k}`); the sweeper reaps an hour row idle for
   6 h. The node never creates or deletes a collection; it calls `IndexFaces` and
   `SearchFaces` under the pipeline's tenant-scoped `ft-hour` statement.
4. **Coverage cursor** (`src/cursor.py`): lists the hour's `faces/` filmstrip frames
   (`live-source-filmstrip-pipeline` 1.1.0) from `covered_until_ms` towards `head_ms` and
   advances to the last contiguous frame. Frames and the hour run come from different
   pipelines, so a missing frame stops the advance and the next run picks it up; a frame
   missing for over 120 s behind the head is recorded in `summary.gaps` and passed. At
   most 300 frames per run.
5. `DetectFaces` on 30-frame grids with the truncation guard (`src/grid.py`, from
   `face-detect` 1.0.0); IoU ≥ 0.3 tracking continued from the step state's
   `open_tracks` (`src/tracks.py`).
6. Up to `cropsPerTrack` crops per track (1.0.2: default 2, 1–3) whose box is at least
   `minBoxHeightPx` tall (1.0.2: default 120, never below the registry's 80) with yaw within
   35°, tallest first, then sharpest, to
   `tenants/{t}/faces/live/{hour}/{trackId}/{t_ms}.jpg` in the Derived bucket, tagged
   `medialake:retention=ephemeral` (deleted after 7 days). The key is under `tenants/{t}/`
   because the registry accepts crops only there.
7. Each crop is indexed into the hour collection (`ExternalImageId = trackId`); a new
   track's crops are searched (threshold 75) and the track joins an hour face `F{n}` on a
   hit ≥ 90 or two agreeing hits ≥ 75, never a face seen in the same frame
   (`src/hour_cluster.py`); otherwise it starts a new hour face.
8. Writes the detector part of `hour-faces` (optimistic update) and its step state.

### State

| Where | Holds |
|---|---|
| pipeline slot `faces` → document `hour-faces` (sensitive, 7 days) | `assignment_id`, `retire_pending`, `collection_id`, `next`, `faces: {F: {tracks, frames (inclusive [first, last] ms intervals), best_crops, screen_ms, crop_rev}}`, `tracks: {T: F}`, `track_meta`, `frame_faces: {t_ms: {F: box area}}` (every sampled frame, with or without faces), `covered_until_ms`, `gaps` |
| step state `cursor` (sensitive, 2 days) | `covered_until_ms`, `open_tracks`, `next_track` |

### Failures

An entities 5xx, timeout or `TRANSIENT_COLLECTION_BUSY` on the transient `POST`, or a
Rekognition throttle after three SDK retries, ends `skipped: degraded` (WARNING) with the
document and the step state unchanged. A pipeline state failure raises, as every state
failure does. `faces_window.calls` and `duration_ms` report the cost of the run.

Under `off` the node deletes the hour's collection named in the document
(`DELETE /entities/faces/transient-collections/{id}` has no face-mode check) before emptying the
document; a failed delete is left to the sweeper's hour rule (6 h after its last use).

### Versions

- **1.0.4**: the same calls, made concurrently. Grids are detected two at a time, each frame
  that yields crops is decoded once and its crops are cut and published on a pool, and a run's
  searches are issued together before the serial join. `memory_mb` 3008 (from 1024) and the
  pyvips logger at WARNING. On a test deployment, 1.0.3 took 7.0 s p50 and 12.3 s p95 per window run.
- **1.0.3**: a shot cut ends a track. A detection continues a track only when the dhash of
  its box padded by one box size is within 22 bits of the track's last one. 1.0.2 tracked on
  IoU alone, so in a fixed news inset the guest after a cut joined the previous speaker's
  track; on a test deployment that paired a guest's name card with the previous speaker's face and
  enrolled the guest with that face.
- **1.0.2**: `minBoxHeightPx` (default 120, was a fixed 80) and `cropsPerTrack` (default 2,
  was a fixed 3) are settings, reported in `faces_window.crop_settings`. On a test deployment's
  multi-panel news layout 1.0.1 indexed and searched crops of 130–165 hour faces an hour,
  and the face steps cost $1.07–1.33 per source-hour against $0.80. Smaller faces are still
  tracked and shown, at no Rekognition cost.
- **1.0.1**: crops are cut on box height and yaw only, and a crop no longer carries a
  sharpness. 1.0.0 also required Rekognition sharpness ≥ 40, but on a 30-frame grid each
  frame is a 320×180 cell and the value measures that cell: real broadcast faces read about
  2 there (20–32 one frame at a time), so 1.0.0 cut no crop and clustered nothing.
- **1.0.0**: first version.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The prepare step's go output; passed through unchanged. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | The input data plus faces_window. One output, no routing key. |
| `failure` |  | A configuration error or a pipeline state failure. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `hourAssetId` | Hour Asset ID | `text` | config | `` |  | The derived hour asset (the run's state group). Falls back to the input's hour_asset_id. |
| `headMs` | Head (ms) | `number` | config |  |  | The transcript lane's contiguous head; the cursor never passes it. Falls back to the input's head_ms. |
| `intervalSeconds` | Frame Interval (seconds) | `number` | config | `2` |  | The filmstrip's grid (2 s); must equal the filmstrip pipeline's interval. |
| `minBoxHeightPx` | Minimum Face Height (px) | `number` | config | `120` |  | 1.0.2: a detection's box must be at least this tall in the 1920x1080 source frame before a crop is cut, indexed and searched. Smaller faces are still tracked but cost no Rekognition call. 80 (the face registry's floor) to 1080; default 120. |
| `cropsPerTrack` | Crops Per Track | `number (integer)` | config | `2` |  | 1.0.2: crops cut, indexed and searched per track, the tallest box first. 1 to 3; default 2. A face needs 3 usable crops (from 2 or more tracks at 2) before it is identified or resolved. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Detects, tracks and clusters a live hour's newly covered faces frames, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
