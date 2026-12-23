# News Segment Metadata

Time-coded news metadata from video with TwelveLabs Pegasus: one segment per story, each with its headline, summary, keywords, people, locations, story type, sentiment and confidence, bounded by start and end times in seconds.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

No IR messages: a video-model segmentation prompt has no body. The Models service sends the compiled `SegmentationBlock` instead — time source `video_model`, 1 definition(s) (news_story) with 0 field(s) in all; schema derived from the definitions.
<!-- ir-shape:end -->
