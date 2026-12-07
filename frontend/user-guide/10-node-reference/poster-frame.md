# Poster Frame

`poster-frame` · latest **1.0.0** · runs as `lambda`

> Takes one frame from a video with ffmpeg and makes it an asset's poster (still/thumbnail), once per asset by default, under a stable representation id that new frames supersede.

Takes one frame from a video with ffmpeg and makes it an asset's poster: a `still/thumbnail`
representation, which is what an asset card shows.

The video is the `sourceUri` you give it (an `s3://` URI, usually a reference such as
`{{nodes.fetch.output.video.uri}}`), or, when that is empty, the run's subject: its viewing
proxy, else its original. The frame is taken `offsetSeconds` into the video (2 by default),
clamped into the clip: past the end it is the last frame that decodes, and failing that the
first. A video with no picture (an audio-only file, or an upstream that staged no video) is a
clean `skipped` run with reason `no_video`, not a failure.

The JPEG is written to the managed Derived bucket under a content-addressed key,
`tenant/{tenant}/assets/{asset}/representations/{representation}/sha256-{hash}/poster.jpg`,
because `/media/thumb/*` is cached at the edge for a year with no query string in the cache
key: a new frame gets a new URL. It is registered under a representation id derived from the
tenant and the asset, so an asset has exactly one poster representation for its whole life.
Re-registering the same bytes is a no-op (`reaffirmed`), and a different frame is a new
version of the same representation (`superseded`), never a second poster beside the first.

With `onlyIfAbsent` on (the default) the node skips, with reason `present`, when the asset
already has any `still/thumbnail`, so a pipeline that runs once per window registers once per
asset. With it off, every run refreshes this node's own poster. Either way a poster that
another producer registered is never duplicated, because the card shows the first poster
row and a second one would never be seen.

`alsoAssetId` names a second asset that receives the same frame whenever `assetId` received
a new one in the run, even if it already has a poster from this node. A live source asset
uses this so its poster follows its newest derived asset. It is ignored when it is empty,
unresolved or equal to `assetId`.

### Versions

- **1.0.1**: registers the poster by storage root and key (`managed:derived`), the only
  Location shape the asset service accepts. Otherwise 1.0.0.
- **1.0.0**: first version.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | Usually the node that staged the video (stage-media-range's staged range). The video itself is named by sourceUri, or is the run's subject when sourceUri is empty. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `poster` |  | What the run did: the asset, registered or skipped (and why), the poster it registered, and the second asset's result when alsoAssetId is set. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `sourceUri` | Source Video URI | `text` | config | `` |  | s3:// URI of the video to take the frame from, normally a reference to the node that staged it. Leave empty to use the run's subject (its viewing proxy, else its original). A reference that resolves to nothing (an upstream that staged no video) skips the run with reason no_video. |
| `assetId` | Asset ID | `text` | config | `` |  | The asset that gets the poster. Leave empty for the run's subject asset, or the upstream output's asset_id when the run has none. |
| `offsetSeconds` | Offset (seconds) | `number` | config | `2` |  | Where in the video to take the frame. Clamped into the clip: past the end the last frame that decodes is used, and failing that the first. |
| `onlyIfAbsent` | Only If Absent | `boolean` | config | `true` |  | Skip when the asset already has a poster (still/thumbnail), so a pipeline that runs once per window registers once per asset. Off, every run refreshes this node's own poster as a new version. A poster another producer registered is never duplicated either way. |
| `alsoAssetId` | Also Give To | `text` | config | `` |  | A second asset that receives the same frame whenever assetId received a new one in this run, even if it already has a poster from this node (e.g. a live source asset, so its poster follows its newest derived asset). Ignored when empty, unresolved or equal to assetId. |
| `jpegQuality` | JPEG Quality | `number (integer)` | config | `3` |  | ffmpeg mjpeg quality, 2 (best) to 31 (worst). Defaults to 3, as Extract Frames does. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Takes one frame from a video with ffmpeg and makes it an asset's poster |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
