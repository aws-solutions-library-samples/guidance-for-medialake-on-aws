# Screenplay Scene Segments

Scene boundaries from the picture with TwelveLabs Pegasus: one segment per scene, each with its setting (`place`), interior or exterior (`intExt`), light (`timeOfDay`), a summary and a confidence, bounded by start and end times in seconds.

`script-alignment-vision-pipeline` runs it and hands the segments to `script-align`, which places the screenplay scenes that have no dialogue to match — inside the gaps the dialogue-placed scenes leave, in script order, preferring agreement on interior/exterior, time of day and setting. The pipeline runs Pegasus 1.5 on Amazon Bedrock by default (no API key) or, through its `pegasus_model` variable, on the TwelveLabs platform, which needs TwelveLabs set up as a model provider; the prompt is the same either way. Each run is one billed pass over the cut.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

No IR messages: a video-model segmentation prompt has no body. The Models service sends the compiled `SegmentationBlock` instead — time source `video_model`, 1 definition(s) (film_scene) with 5 field(s) in all; schema derived from the definitions.
<!-- ir-shape:end -->
