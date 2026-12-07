# Contact Sheet

Composes a list of frames into one or more JPEG proof sheets — a configurable grid (default 4×4,
320×180 tiles), one tile per frame, with an optional label burned into each tile. Frames beyond
`rows × cols` spill onto further sheets. The sheets are saved as node artifacts and their `s3://`
URIs returned (`sheet_uris`), ready to presign for a vision prompt, a review UI or a QC step.

Frames are `[{uri, caption?, timestampSeconds?}]`, supplied directly (`frames`) or read from the
upstream payload (`framesPath`, default `frames`). Caption precedence per tile: explicit
`caption`; else `"<n>: m:ss"` from `timestampSeconds`; else the tile number. `label: false` burns
nothing. Read-only on the asset; map-compatible (one sheet set per item).
