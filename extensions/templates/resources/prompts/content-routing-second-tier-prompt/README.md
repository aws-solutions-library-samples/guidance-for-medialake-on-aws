# Content Routing — Second Tier

Re-labels a video the first pass was unsure about, from 32 frames on two contact sheets, technical facts and three audio-transcript excerpts.

Used by `content-routing-classify` in `content-routing-pipeline`. Variables are filled by the node; the answer is the output contract (three labels with a confidence each).

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 5 text part(s), 2 media part(s), 1 cache boundary; ~1349 estimated tokens with placeholder values; inline output schema. Media placed by the body: ['sheet_1', 'sheet_2']; attached by purpose: none.
- message 1 `system`: 1 text part(s), 4871 chars
- message 2 `user`: 4 text part(s), 517 chars; 2 media part(s) (image:sheet_1/context, image:sheet_2/context); 1 cache boundary
<!-- ir-shape:end -->
