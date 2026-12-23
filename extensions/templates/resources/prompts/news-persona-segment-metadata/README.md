# News Persona Segment Metadata

Time-coded news metadata from video with TwelveLabs Pegasus 1.5 on three timelines: stories, the interviews inside them, and each named speaker's turns - with people, roles, titles, locations reported from vs mentioned, organizations, topic, sentiment, quotes and on-screen text.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

No IR messages: a video-model segmentation prompt has no body. The Models service sends the compiled `SegmentationBlock` instead — time source `video_model`, 3 definition(s) (news_story, interview, speaker_turn) with 0 field(s) in all; schema derived from the definitions.
<!-- ir-shape:end -->
