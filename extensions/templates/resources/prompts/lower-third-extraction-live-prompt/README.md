# Lower Third Extraction (Live)

Reads a single video frame of a live hour and reports only the text PRINTED on it, separating programme branding and headline banners from a person's name card (lower third). Never infers an unprinted name.

The text is [`lower-third-extraction-prompt`](../lower-third-extraction-prompt/README.md) 1.0.0's, with prompt caching turned off on every segment (`cacheable: false`). The live hour pipeline reads each frame with one call, and nothing reads a cached prefix back, so with caching on every frame read paid a cache write of about 2,930 tokens (about $0.48 per live hour measured on a test deployment). It is a separate prompt, not a new version of the shared one, because a tenant keeps one copy of each shared resource: a new shared version would change the VoD pipelines' frame reads too.

Keep the two prompts' text in step. A change to the reading rules goes into both until the VoD pipelines settle the shared prompt's caching.

## 1.1.0: schedule and listing panels are not name cards

1.1.0 adds a fourth kind of graphic, **LISTING**: a "TV Schedule", "Later Today", "Coming Up" or other line-up of people or programmes printed beside times. A name in a listing is never a name card, and a frame whose only names are in a listing answers `nameCard: false`. On a test deployment a weekend layout carried a TV Schedule column ("9:20 Kim Ghattas · Columbia University · Distinguished Fellow…") and a Later Today panel beside the picture for most of every hour; 1.0.0 read them as name cards, so the live hour named the presenter and an interviewee after the scheduled guest. The node guards added for that case (`merge-onscreen-names` 1.3.0 `maxCardSpeakers`, `reconcile-live-partition` 1.3.0's one-to-one card rule) still apply; 1.1.0 removes the false reading at its source.

From 1.1.0 the live prompt's rules differ from the shared VoD prompt's on purpose: the VoD prompt keeps 1.0.0's three kinds until its pipelines adopt the listing rule. Every other rule, the output schema and the no-caching setting are unchanged.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 1 media part(s), 0 cache boundaries; ~1683 estimated tokens with placeholder values; inline output schema. Media placed by the body: ['image']; attached by purpose: none.
- message 1 `system`: 1 text part(s), 3850 chars
- message 2 `user`: 2 text part(s), 2874 chars; 1 media part(s) (image:image/source)
<!-- ir-shape:end -->
