# Lower Third Extraction

Reads a single video frame and reports only the text PRINTED on it, separating programme branding and headline banners from a person's name card (lower third). Never infers an unprinted name.

Rule 4 covers joint captions: a caption naming two or more people at once, such as an opening card listing both presenters, reports exactly one person in `name` (the first printed) and keeps the others in `verbatimText`. merge-onscreen-names splits a joint name independently of the model.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 1 media part(s), 1 cache boundary; ~1459 estimated tokens with placeholder values; inline output schema. Media placed by the body: ['image']; attached by purpose: none.
- message 1 `system`: 1 text part(s), 3056 chars
- message 2 `user`: 2 text part(s), 2776 chars; 1 media part(s) (image:image/source); 1 cache boundary
<!-- ir-shape:end -->
