# Content Routing — First Pass

Labels a video for routing (content type, programme form, production stage, each with a confidence) from up to 16 frames sampled across the whole asset plus technical facts.

Used by `content-routing-classify` in `content-routing-pipeline`. Variables are filled by the node; the answer is the output contract (three labels with a confidence each).

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 5 text part(s), 4 media part(s), 1 cache boundary; ~1259 estimated tokens with placeholder values; inline output schema. Media placed by the body: ['frames.image']; attached by purpose: none.
- message 1 `system`: 1 text part(s), 4871 chars
- message 2 `user`: 4 text part(s), 158 chars; 4 media part(s) (image:frames.image/context, image:frames.image/context, image:frames.image/context, image:frames.image/context); 1 cache boundary
<!-- ir-shape:end -->
