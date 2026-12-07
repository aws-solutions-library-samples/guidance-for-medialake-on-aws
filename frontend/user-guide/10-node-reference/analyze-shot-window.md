# Analyze Shot Window

`analyze-shot-window` · latest **1.0.0** · runs as `lambda`

> Reads one window of consecutive shots with a vision model and returns one document per shot, including whether it opens a new scene. More frames than the prompt declares is refused, not truncated.

Reads one **window** of consecutive shots with a vision model and returns one document
per shot, including whether it opens a new scene.

### How this differs from Analyze Image

`analyze-image` sends a single image. This node sends the whole window: labelled frames
for every shot, plus the previous window's last shot as `CONTEXT`. A scene boundary is a
comparison against what preceded it, so one frame is not enough evidence to judge it.

### How the frames reach the model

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

### What it reconciles

The model's answer is checked against what was asked, because both directions of
mismatch are otherwise invisible:

- a shot the model skipped is carried in `missing_shot_ids` as a coverage gap for the
  assembler to record — never fabricated,
- an id nobody asked about (including the context shot, which the prompt forbids
  reporting) lands in `unexpected_shot_ids` rather than being attributed to a shot,
- documents come back in the order the ids were asked, so the assembler can walk them
  without sorting,
- reporting *none* of the required shots fails the node.

### Attribute drift is expected, and fixed downstream

The prompt deliberately tells the model **not** to be consistent with neighbouring
windows. Asking for consistency across calls invites it to invent continuity it cannot
see. The cost is drift on the closed-vocabulary attributes — the same room came back as
`police_office` in one window and `detective_office` in another in a real run — and that
is resolved by majority vote in the scene assembler, in code, where it is deterministic.

### Identity is not this node's job

The prompt never names a person. Scene-to-person correlation happens downstream by time
overlap against the `appearances.people` lane, using the resolved `personId`. Matching
on name strings instead would create a duplicate entity for every spelling variant.

### Cost and timeouts

Measured at roughly 750 tokens per image: a 23-image window cost ~17.5k input / 1.8k
output tokens. `maxTokens` defaults to 8000 because one document per shot at 16 shots
measured ~1.7k output tokens and the provider's own default truncates that mid-object —
which arrives as an unparseable answer, not a short one. A 40-image window is slow
enough that the synchronous path can exhaust the timeout; set `async` to emit a job
handle for `wait-for-async-job` instead.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `window` |  | One window from shot-window-plan, as a map-items chunk of size 1 (resolved via windowPath, default 'items.0'). Each frame already carries its f0..fN slot key, label and s3 uri, and the window carries the transcript heard over its span already rendered in the frame labels' time format. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `shot_documents` |  | shot_documents[] in the order the ids were asked, plus window_index, context_shot_id, required_shot_ids, missing_shot_ids, unexpected_shot_ids, frame_count, usage and prompt_id. missing_shot_ids is a coverage gap for the assembler to record — never fabricated; unexpected_shot_ids holds ids that were not asked about and cannot be placed. |
| `job_handle` |  | Emitted instead of the documents when `async` is set: wire it into a Wait For Async Job node, which resumes the execution on ModelJobCompleted rather than holding a Lambda open. A 40-image window is slow enough that the synchronous path can exhaust the timeout. |
| `failure` |  | Structured NodeError when the window is missing or frameless, carries more frames than the prompt declares, a frame uri is unfetchable, no prompt is configured, the answer is not parseable, or not one required shot was reported. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "shot-window-enrichment-prompt", "alias": "prod…` |  | Point it at shot-window-enrichment-prompt, whose 40 label/image_ref segment pairs are what carry the frames. Every message part comes from the compiled prompt — a prompt without those pairs sends text only, and the model answers from the labels alone. |
| `model` | Vision Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | Must accept IMAGE input: the Models Service checks the declared modalities before the call and refuses a text-only model by name. Cost is dominated by the images: measured at ~1780 input tokens per 1080p frame across two full runs, so a 22-image window is ~38k input tokens. Name the model as an OBJECT ({kind, providerId, providerModelId}) using the provider model id the Models Service catalog holds — a string is forwarded verbatim as a model NAME, and a cross-region inference prefix (us.) is not a catalog id. |
| `slots` | Prompt Slots | `prompt_slots` | config | `{"frames": "frames", "labels": "labels", "window_index": "wi…` |  | Maps each PROMPT slot name to the value this node puts there. The node computes all of them — frames, labels, window_index, required_shot_ids, context_shot_id, transcript — so an author never supplies values, only names. It is required anyway because create_pipeline validates that a node supplies every slot its prompt declares required-with-no-default, and it reads the KEYS of this map; a node that filled its slots silently is refused with PIPE_020 on each one. It also stops the prompt's slot names being hardcoded in the handler: a prompt variant calling the frame map 'images' is {"images": "frames"} here rather than a new node version. `transcript` is the one slot whose value may legitimately be empty — a silent span, or no transcript wired upstream — and the prompt's segment for it is conditional, so an empty value renders nothing. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `8000` |  | One document per shot at 16 shots measured ~1.7k output tokens; the provider's own default truncates that mid-object, which arrives as an unparseable answer rather than a short one. 0 lets the provider decide. |
| `windowPath` | Window Path | `text` | config | `items.0` |  | Dot-path to the window on the input. The default is the shape a map-items chunk of size 1 hands over. |
| `pollIntervalSeconds` | Poll Interval | `number` | config | `3` |  | Seconds between polls of the queued job. Each poll is a fast status read, so the cadence trades a little latency against call volume. |
| `maxWaitSeconds` | Max Wait | `number (integer)` | config | `240` |  | Wall-clock bound on waiting for the queued job, in seconds. Kept below BOTH the Lambda's 300s and the middleware's SIGALRM guard (~30s before it) so an overrun surfaces as this node's own retryable timeout rather than the generic guard error. The slowest window measured end to end was 60.4s. |
| `async` | Asynchronous | `boolean` | config | `false` |  | Hand the queued job to a downstream wait-for-async-job node instead of waiting here. Off by default and only usable OUTSIDE a Map: a Map chunk admits exactly one processor, so no wait node can follow this one inside a fan-out. The call itself is always queued either way — the Models Service's synchronous route sits behind API Gateway's hard 29s ceiling, which a multi-image window exceeds. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads one window of consecutive shots with a vision model and returns one |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
