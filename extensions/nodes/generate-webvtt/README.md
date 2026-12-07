# Generate WebVTT

Generates a WebVTT track from pipeline artifacts. It implements track_kind=thumbnails: given an interval-spaced frame image sequence (e.g. from mediaconvert-submit frame capture), it writes a thumbnail track next to the frames for progress-bar scrub previews. The track_kind field is the extension point for future kinds (e.g. chapters, metadata cues).

The asset poster (`output.poster`) is the frame `poster_frame_seconds` into the media (default 3) rather than the first frame, chosen with the same arithmetic as the scrub cues; a shorter media uses its last frame and `0` restores the first-frame poster. The output carries `poster.frame_index` and `poster.seconds`.
