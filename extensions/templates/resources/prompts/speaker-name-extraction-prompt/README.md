# Speaker Name Extraction

Extracts speaker names from a diarized transcript — the name, the pattern that evidences it, and the verbatim utterance that says so — for voice identity binding. Deliberately conservative: it emits nothing for a speaker it cannot name from the transcript itself, and never guesses from topic, role or job title.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 0 media part(s), 1 cache boundary; ~1405 estimated tokens with placeholder values; inline output schema.
- message 1 `system`: 1 text part(s), 5516 chars
- message 2 `user`: 2 text part(s), 103 chars; 1 cache boundary
<!-- ir-shape:end -->
