# Detect Objects

`detect-objects` · latest **1.0.0** · runs as `lambda`

Finds objects or labels in asset images with a platform vision model.

> Sends picked image representations to a platform vision model, 8 per call, and returns labels and boxes per image. Limited by a tenant cap, with a dry run.

Finds objects or labels in asset images with a vision model the platform runs itself.
Each call is billed, so the guards come before the features.

### The model

Pick a model with the `vision` capability served over `internal-lambda`: one imported
on the ONNX vision profile. Hosted models cannot serve the vision route. A model of any
other kind gets the route's refusal (`TRANSPORT_NOT_SUPPORTED`, `CAPABILITY_NOT_DECLARED`),
and the step fails with that message.

The model decides the answer. An object detector gives labels with a score and a box in
image pixels. A classifier gives the top labels with a score and no box. `top_k` (1 to 20)
sets labels per image for a classifier; `threshold` (0 to 1) drops low scores.

### Which images

The node uses the shared target settings: `items`, `scope`, `purposes` and
`representation_ids`. It looks at picked representations only, so `scope` is
`representations`; `asset` is a setup error. With nothing picked in the settings or on the
item, it takes each asset's `proxy/viewing` representation.

The image sent is the first `s3://` location of the picked representation. It must sit in
the tenant's Derived bucket under `tenant/{tenant}/assets/`, or in the pipeline bucket
under `executions/{tenant}/`, the only places the vision function reads. Anything else is
refused for that image and not sent:

| Code | Why |
|---|---|
| `NO_S3_LOCATION` | The representation has no `s3://` location. |
| `IMAGE_OUTSIDE_ALLOWED_PREFIX` | The location is outside the two places above. |
| `REPRESENTATION_NOT_FOUND` | The item names a representation the asset does not have. |
| `NO_RESULT` | The model answered without this image. |
| `NOT_SENT_ROUTE_ERROR` | The route answered 429 or 5xx after an earlier batch was sent. The rest of the images are listed with the route's code and not retried, so one step never pays twice. When the first call fails, the step raises and the runtime retries it. |

### Guards

- **Cap.** The step reads the tenant's `maxVisionItemsPerStep` (1 to 1000, default 100).
  `max_images` can only lower it. Over the cap the step fails before any model call.
- **Batches.** Images go 8 per call, the route's limit. 9 images make two calls.
- **Empty pick.** Nothing picked fails the step unless `fail_when_empty` is off. It is
  never read as "all".
- **`dry_run`** picks and checks the images, reports them with empty labels, and calls no
  model.
- A refused image does not fail the step unless `fail_on_refused` is on; then the step
  fails after every image was tried and the `failure` port fires.
- Throttling and server errors from the Models Service are retried by the runtime. A
  retry calls the model again and is billed again.

### Result

The `detections` output holds `detections` (per image: `asset_id`, `representation_id`,
`image`, `width`, `height`, `labels`), `refused` (with `code` and `reason`), the two counts,
`calls`, the model's `task` and `model_id`, `dry_run`, and `items` (the images with
results, ready for the next step).

The node writes nothing to the asset. Store the labels with a later step if you need them.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | Assets or representations to look at, from an upstream list or the run's own asset. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `detections` |  | Labels and boxes per image, and the images that could not be sent. |
| `failure` |  | Emitted on a setup error, a limit breach, a refusal from the vision route, or a refused image when fail_on_refused is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `scope` | Act On | `select` | config | `representations` | Act on whole assets or on picked representations. | Act on whole assets or on picked representations. |
| `purposes` | Purposes | `representation_type` | config |  | Keep representations with one of these purposes. | Keep representations with one of these purposes. |
| `representation_ids` | Representation IDs | `array` | either |  | Exact representation ids. Wins over purposes. | Exact representation ids. Wins over purposes. |
| `model` | Model | `model_reference` | config |  |  | A vision model served by the platform's own image model function (internal-lambda). Hosted models cannot serve this route. No default: pick a vision model your catalog lists. |
| `top_k` | Top Labels | `number (integer)` | config |  | Labels per image for a classifier, 1 to 20. | Labels per image for a classifier model, 1 to 20. Empty uses the model's default. |
| `threshold` | Minimum Score | `number` | config |  | Drop results scored below this, 0 to 1. | Drop labels and boxes scored below this, 0 to 1. Empty uses the model's default. |
| `max_images` | Max Images | `number (integer)` | config |  | Fail when more images arrive. Can only go below the tenant limit. | Lowers the tenant limit on images per step. It cannot raise it. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Report which images would be sent and call nothing. | Pick the images and check them, but call no model. |
| `fail_on_refused` | Fail When Any Image Is Refused | `boolean` | config | `false` | Fail the step after all images were tried if any was refused. | Fail the step after every image was tried if any was refused. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty detections list and nothing is sent. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Finds objects or labels in picked asset images with a platform vision |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
