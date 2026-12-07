# Analyze Shot Window

Reads one **window** of consecutive shots with a vision model and returns one document
per shot, including whether it opens a new scene.

## How this differs from Analyze Image

`analyze-image` sends a single image. This node sends the whole window: labelled frames
for every shot, plus the previous window's last shot as `CONTEXT`. A scene boundary is a
comparison against what preceded it, so one frame is not enough evidence to judge it.

## How the frames reach the model

Through the compiled prompt, and only through it. Three facts make this the only
workable route, each one a silent failure if ignored:

1. **`input.messages` is ignored when a prompt is compiled.** The Models Service drops
   it outright, so media passed there vanishes while the call still succeeds and still
   bills. This node never sends `messages`.
2. **The slots must be objects, not arrays.** The template compiler walks dicts only, so
   `{{frames.0}}` against a list renders an empty string — the image disappears and the
   model answers from the labels alone. Frames and labels are therefore objects keyed
   `f0 … fN`, which was verified empirically both ways.
3. **The prompt declares a fixed number of segment pairs.** `shot-window-enrichment-prompt`
   carries 40 label/image_ref pairs; unused pairs are skipped because their slots are
   absent. A window with more frames than that is **refused**, not truncated.

## What it reconciles

The model's answer is checked against what was asked, because both directions of
mismatch are otherwise invisible:

- a shot the model skipped is carried in `missing_shot_ids` as a coverage gap for the
  assembler to record — never fabricated,
- an id nobody asked about (including the context shot, which the prompt forbids
  reporting) lands in `unexpected_shot_ids` rather than being attributed to a shot,
- documents come back in the order the ids were asked, so the assembler can walk them
  without sorting,
- reporting *none* of the required shots fails the node.

## Attribute drift is expected, and fixed downstream

The prompt deliberately tells the model **not** to be consistent with neighbouring
windows. Asking for consistency across calls invites it to invent continuity it cannot
see. The cost is drift on the closed-vocabulary attributes — the same room came back as
`police_office` in one window and `detective_office` in another in a real run — and that
is resolved by majority vote in the scene assembler, in code, where it is deterministic.

## Identity is not this node's job

The prompt never names a person. Scene-to-person correlation happens downstream by time
overlap against the `appearances.people` lane, using the resolved `personId`. Matching
on name strings instead would create a duplicate entity for every spelling variant.

## Cost and timeouts

Measured at roughly 750 tokens per image: a 23-image window cost ~17.5k input / 1.8k
output tokens. `maxTokens` defaults to 8000 because one document per shot at 16 shots
measured ~1.7k output tokens and the provider's own default truncates that mid-object —
which arrives as an unparseable answer, not a short one. A 40-image window is slow
enough that the synchronous path can exhaust the timeout; set `async` to emit a job
handle for `wait-for-async-job` instead.
