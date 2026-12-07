# Contact Sheet

`contact-sheet` · latest **1.0.0** · runs as `lambda`

> Compose a list of frames into one or more JPEG proof sheets (a configurable grid, one tile per frame, an optional label per tile). Saves the sheets and returns their URIs.

Composes a list of frames into one or more JPEG proof sheets — a configurable grid (default 4×4,
320×180 tiles), one tile per frame, with an optional label burned into each tile. Frames beyond
`rows × cols` spill onto further sheets. The sheets are saved as node artifacts and their `s3://`
URIs returned (`sheet_uris`), ready to presign for a vision prompt, a review UI or a QC step.

Frames are `[{uri, caption?, timestampSeconds?}]`, supplied directly (`frames`) or read from the
upstream payload (`framesPath`, default `frames`). Caption precedence per tile: explicit
`caption`; else `"<n>: m:ss"` from `timestampSeconds`; else the tile number. `label: false` burns
nothing. Read-only on the asset; map-compatible (one sheet set per item).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Any upstream output; 'framesPath' selects the frame list from it, or its 'frames_prefix' (Extract Frames) is listed. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `sheets` |  | sheets [{uri, index}], sheet_uris [s3://...], sheet_count, frames_used, grid. |
| `failure` |  | Emitted when there are no usable frames. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `frames` | Frames | `json` | config |  |  | Frames to lay out: [{uri, caption?, timestampSeconds?}]. Omit to read them from the upstream payload via 'framesPath'. |
| `framesPath` | Frames Path | `text` | config | `frames` |  | Dotted path into the upstream payload to the frame list when 'frames' is not set. |
| `framesPrefix` | Frames prefix | `text` | config | `` |  | An s3:// prefix holding frame_0001.jpg and up, as Extract Frames writes. Used when no frame list is found; when blank, the upstream 'frames_prefix' is used, so Extract Frames can connect straight in. |
| `maxFrames` | Max frames | `number` | config | `0` |  | When frames come from a prefix, sample this many evenly across the whole run. 0 (default) means rows x cols, one sheet. |
| `rows` | Rows | `number` | config | `4` |  | Tiles per column. 4x4 = 16 frames per sheet. |
| `cols` | Columns | `number` | config | `4` |  | Tiles per row. |
| `tileWidth` | Tile Width | `number` | config | `320` |  | Tile width in pixels; frames are thumbnailed to fit. |
| `tileHeight` | Tile Height | `number` | config | `180` |  | Tile height in pixels. |
| `label` | Label Tiles | `boolean` | config | `true` |  | Burn a caption into each tile (explicit caption, else 'n: m:ss', else the tile number). |
| `quality` | JPEG Quality | `number` | config | `88` |  | JPEG quality 1-95. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Compose a list of frames into one or more JPEG proof sheets (a configurable |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
