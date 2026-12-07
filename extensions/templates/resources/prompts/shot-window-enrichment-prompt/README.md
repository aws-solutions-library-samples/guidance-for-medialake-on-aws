# Shot Window Enrichment

Reads a **window** of consecutive shots as labelled frames and reports one document per
shot: whether it opens a new scene, plus the description and closed-vocabulary
attributes a scene assembler aggregates.

## Shape

84 segments and 5 slots, within the platform's limits of 100 segments and 50 slots.

The body is 40 repeated **label + image_ref pairs**, each reading
`{{labels.fN}}` and `{{frames.fN}}`, followed by the instruction block. That fixed
count is what caps a window at 40 frames: the segment pairs are compiled, so N cannot
be dynamic. Unused pairs are skipped — a `conditional` segment whose slot key is absent
renders nothing, which is how one prompt serves a 6-frame window and a 40-frame one.

The frames arrive in two **object** slots keyed `f0 … fN`, not arrays. The template
compiler's `_navigate` walks dicts only, so `{{frames.0}}` against a list renders an
empty string: the image is dropped, the call still succeeds, and the model answers from
the label text alone. Verified empirically in both directions.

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

Not assumed: driven through a real `DraftContentRequest` → `PromptContent` → `render()`
and the resulting IR inspected. A 23-image window produced 2 IR messages and 49 user
parts (23 images, 26 texts) with 34 segments correctly skipped, and label/image
alternation confirmed.

## Measured behaviour

On a 97-shot, 11.9-minute lane the first window (23 image blocks, 17452 input / 1759
output tokens) opened a new scene at the black frame, continued through a seven-shot
montage, cut at a location change, and correctly kept a shot/reverse-shot dialogue run
as a single scene. The following window resolved its first shot as
`continues_previous` via the carried context shot.
