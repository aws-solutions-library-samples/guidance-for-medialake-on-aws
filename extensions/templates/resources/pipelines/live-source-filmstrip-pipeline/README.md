# Live Source Filmstrip

Captures frames for every video window of a live hour (a derived asset), as the assets service announces each window (`MediaWindowReady` with `media_type` video and `derived` true), and keeps them as the hour's one `still/filmstrip` representation, the shape the default video pipeline gives a file: frames plus a WebVTT index. The hour's player uses the index as its hover-scrub track, and the hour's lower-third step (`news-interview-lower-third-live-pipeline`) reads name cards from the frames instead of decoding the hour again.

Two steps. `fetch` (Stage Media Range, clip only) stages the window's picture through the owning connector's read route. `filmstrip` (Append Window Filmstrip) grabs one frame every `filmstrip_interval_seconds` on a grid aligned to the hour's time 0, at each size of `filmstrip_frame_sizes`, writes them under the hour's representation prefix in Media Lake's managed (Derived) S3 bucket, rebuilds the index from what is stored and registers a new version of the filmstrip when it holds more frames than before. A re-announced window finds its frames already stored and adds nothing; a window that staged no picture ends `skipped: no_video`.

Frames are stored in Media Lake's managed S3 only. Nothing is written to the TAMS store: no image Flow, storage allocation or media object.

Import variables:

- `filmstrip_interval_seconds` (default 2, 1 to 10) and `filmstrip_frame_sizes` (default a 320-px scrub frame and a 960-px crop of the bottom third). Both are fixed for an hour's life: a window whose values differ from the ones the hour's filmstrip started with is refused.
- `filmstrip_ephemeral_frame_sizes` (1.1.0; default one full-frame 1280-px `faces` size). Captured on the same grid for the live hour pipeline's face detection only: never in the scrub index or a registered component, tagged `medialake:retention=ephemeral` and deleted 7 days after capture by the Derived bucket's `ExpireEphemeralFrames` rule. About 1,800 frames, 150–250 MB per source-hour, gone after 7 days. A new variable rather than a new `filmstrip_frame_sizes` default, because an upgrade keeps the installation's recorded variables and only fills in variables new to the version, so the default reaches every installation. An hour opened before the upgrade keeps its stored sizes and gets no `faces` frames (the hour pipeline's faces branch skips it).
- `filmstrip_ocr_crop_fraction` (1.2.0; default 0.33, 0.05 to 1) and `filmstrip_ocr_crop_by_source` (1.2.0; default `{}`, a map of live source asset id to fraction). The bottom part of the frame the `ocr` size keeps, the frames name cards are read from; 1 keeps the full frame. They replace the crop of the `ocr` entry of `filmstrip_frame_sizes`, and a source listed in the map uses its own value. Set it for a layout whose name card sits higher than the bottom third, such as a squeeze-back news layout (0.66). A change applies from the next hour: an open hour keeps the crop it was opened with.
- `filmstrip_max_concurrent_executions` (default 10, 1 to 50). Each video source produces about one window a minute, so the pipeline supports about `maxConcurrentExecutions × 60 / seconds per window run` video sources (about 12 at 10 slots and 50 s per run).

Only derived hours are captured: a live source asset's sliding-hour player and sources cut into no hours are out of scope. Installs alone, or as part of the `live-source-interviews` package.

## Versions

- **1.2.0**: `append-window-filmstrip` 1.1.1 with `ocrCropFraction:
  ${filmstrip_ocr_crop_fraction}`, `ocrCropFractionBySource: ${filmstrip_ocr_crop_by_source}`
  and the window's `sourceAssetId`; the 1.1.0 body otherwise.
- **1.1.0**: `append-window-filmstrip` 1.1.0 with `ephemeralFrameSizes:
  ${filmstrip_ephemeral_frame_sizes}` (person-faces); the 1.0.1 body otherwise.
- **1.0.1**: records the `stage-media-range` 2.0.0 pin; the 1.0.0 body.
- **1.0.0**: first version.
