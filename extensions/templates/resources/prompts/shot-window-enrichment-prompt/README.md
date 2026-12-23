# Shot Window Enrichment

Reads a **window** of consecutive shots as labelled frames and reports one document per
shot: whether it opens a new scene, plus the description and closed-vocabulary
attributes a scene assembler aggregates.

## Shape

One body. The window arrives as a `shots` list whose items carry `shotId`,
`context` and `frames` (an `image` variable, purpose `context`, 1–40 per shot); the body
loops `{{#each shots}} … {{#each this.frames}}{{media this}}{{/each}}{{/each}}`, so each
frame is one image part introduced by its shot label, and a window of 6 frames and one
of 40 render from the same body with no fixed slot count. The fixed instructions come
first and are cacheable, so the cache boundary falls after the instruction block and the
per-window shots follow it.

## Two deliberate choices

**It never names a person.** Identity is resolved downstream from face recognition and
joined to the scene by time overlap against the `appearances.people` lane. Asking the
model for names and matching those strings would mint a duplicate entity for every
spelling and casing variant.

**It tells the model *not* to be consistent with neighbouring windows.** Each window is
judged on its own evidence. Requesting cross-call consistency invites invented
continuity the model cannot actually see. The cost is attribute drift — the same room
came back as `police_office` and `detective_office` in adjacent windows of a real run —
and that is corrected by majority vote in the assembler, in code, deterministically.

## Validated against the real renderer

Not assumed: the "Rendered shape" block below is produced by driving the body through
`domain.renderer.render` (`tools/gen_shipped_prompt_ir.py --check` keeps it current). Two
placeholder shots of two frames each give 4 image parts in the user message, alternating
with their labels, after the cached instruction block.

## Measured behaviour

On a 97-shot, 11.9-minute lane the first window (23 image blocks, 17452 input / 1759
output tokens) opened a new scene at the black frame, continued through a seven-shot
montage, cut at a location change, and correctly kept a shot/reverse-shot dialogue run
as a single scene. The following window resolved its first shot as
`continues_previous` via the carried context shot.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 5 text part(s), 4 media part(s), 1 cache boundary; ~5183 estimated tokens with placeholder values; inline output schema. Media placed by the body: ['shots.frames']; attached by purpose: none.
- message 1 `system`: 1 text part(s), 20510 chars
- message 2 `user`: 4 text part(s), 211 chars; 4 media part(s) (image:shots.frames/context, image:shots.frames/context, image:shots.frames/context, image:shots.frames/context); 1 cache boundary
<!-- ir-shape:end -->
