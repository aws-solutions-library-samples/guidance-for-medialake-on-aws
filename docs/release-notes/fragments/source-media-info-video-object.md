- **nodes:** `source-media-info` 2.0.0 writes `video` as one object (the picture) instead of a
  list, and counts any further video streams in `general.video_track_count`. The assets service
  now refuses a `video` list, so 1.0.0 can no longer promote its results. The shipped pipelines
  that use it have new versions on 2.0.0 (default-video 2.0.9, default-audio 1.4.2,
  red-raw-video 2.1.7, social-reframe 1.2.1, social-reframe-collection 1.1.3): upgrade installed
  copies to them. In a custom pipeline, pin `source-media-info` 2.0.0 and change any reference
  such as `{{nodes.source_media_info.output.video.0.format}}` to
  `{{nodes.source_media_info.output.video.format}}`.
