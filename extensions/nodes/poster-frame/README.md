# Poster Frame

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

## Versions

- **1.0.1**: registers the poster by storage root and key (`managed:derived`), the only
  Location shape the asset service accepts. Otherwise 1.0.0.
- **1.0.0**: first version.
