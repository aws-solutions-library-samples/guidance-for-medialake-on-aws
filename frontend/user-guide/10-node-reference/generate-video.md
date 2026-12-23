# Generate Video

`generate-video` · latest **1.0.0** · runs as `lambda`

Makes video from a prompt with a Models Service model, under a per-run cap.

> Generate a video from a prompt or a first frame through the Models Service. Counted against the run's generation cap; checks the cap first and has a dry run.

Makes a video from a prompt, a first frame, or both, with a video model from the Models
Service (an alias or an onboarded provider model). The node calls
`POST /models/generate/video` as the `pipeline-node` service identity. The Models Service
holds the provider keys and applies tenant policy and cost tracking. Each file is saved as an
artifact of the step.

**It needs an active video model.** Set `model` to a provider model that is active in your
account and Region, or to the `default-video` alias once that alias points at one. A model
that is not ready fails the step before anything is submitted. Bedrock in us-east-1 lists no
video generation model today, so the node runs nowhere until one is onboarded.

### Spend and the run cap

Video is the costliest generation. The tenant setting `pipelines.maxGenerationsPerRun`
(default 5, 1 to 50) caps the audio and video generations of one run, counted together.

- Before any call the node reads the setting. A `count` over it fails the step with
  `GENERATION_COUNT_OVER_CAP` and nothing is submitted.
- The Models Service counts every job of the run, across all steps. When the run is at its
  cap it answers 429 and the step fails with `RUN_GENERATION_LIMIT`. The message names the
  jobs this step already submitted; they keep running.
- A retried step replays its jobs by key and is not counted again.
- The run is the root run. A child run started by another run (`invoke-pipeline`,
  `requeue-self`) counts against the run at the top of the chain, so a fan-out shares one budget.
- The Models Service reads the setting with a 60 second cache per tenant. A lowered limit
  takes up to 60 seconds to apply.
- **Preview Only** (`dry_run`) checks the settings and the cap and returns the estimate
  (`generations`, `video_seconds`). It submits nothing. Read a price with
  `POST /models/estimate` before a real run.

### Source

Give a `prompt`, a first frame, or both. The first frame is `source_asset_id` (an image asset
the Models Service resolves) or `image_url` (an `https://` or `data:` URI), never both.

### Asynchronous or inline

- **Asynchronous** (default): most video models take minutes. The step submits one job
  (`count` 1) and emits **Job Handle**. Wire it into **Wait for Async Job**, then place
  Generate Video again after the wait to save the file:

  ```
  Generate Video (Asynchronous on) → Wait for Async Job → Generate Video → …
  ```

- **Inline**: the step submits all `count` jobs, then waits for them together, up to 13
  minutes, and saves each file.

### Settings

| Setting | Meaning |
|---|---|
| `prompt` | What the video shows. `{{path}}` variables are filled from upstream data |
| `model` | An active video model, or an alias that points at one (such as `default-video`) |
| `duration_seconds` | Length of each file, 1 to 60. Empty: the model's default |
| `source_asset_id` | An image asset to animate |
| `image_url` | An `https://` or `data:` first frame |
| `count` | Generations in this step, 1 to 50, at most the tenant cap |
| `async` | Submit one job and emit Job Handle (default on) |
| `dry_run` | Report the estimate; submit nothing |

### Output

`files` lists each saved file (`artifact_uri`, `job_id`, `content_type`, `duration_seconds`,
`provider`, `model`). `artifact_uri` and `job_id` repeat the first file. `estimate` says what
the step asked for.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Upstream data for prompt variables, or, in asynchronous mode, the completion payload from Wait for Async Job, which makes this instance read the finished job instead of submitting a new one. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `video` |  | The saved video files (inline mode, or the collect step after Wait for Async Job), or the estimate on a dry run. |
| `job_handle` |  | Asynchronous mode only: wire into Wait for Async Job, then place Generate Video again after the wait to collect the file. |
| `failure` |  | Emitted on a setup error, count over the cap, the run's cap reached mid-step (names the jobs already submitted), or a failed job. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `prompt` | Prompt | `textarea` | config | `` |  | What the video shows. Optional with a source image. {{path}} variables are filled from upstream data. |
| `model` | Model | `model_reference` | config |  |  | Model to use. Pick an alias or an onboarded provider model with video generation; the Models Service resolves it and applies policy and cost tracking. |
| `duration_seconds` | Length (Seconds) | `number (integer)` | config |  | Shorter costs less. Empty: the model's default. | Length of each file, 1 to 60. Empty uses the model's default. |
| `source_asset_id` | Source image asset | `text` | config | `` |  | Optional. An image asset to animate (image-to-video). Supports {{nodes.*}} expressions. Not with Image URL. |
| `image_url` | Image URL | `text` | config | `` |  | Optional. An https or data: URI of a first frame. Not with Source image asset. |
| `count` | Count | `number (integer)` | config | `1` | Each one is billed. The run's cap counts every step. | Generations in this step, 1 to 50. Over the tenant's pipelines.maxGenerationsPerRun fails before any call. |
| `async` | Asynchronous | `boolean` | config | `true` | Takes count 1. Use for models slower than the step's wait. | Queue one job and emit Job Handle instead of waiting. Wire it into Wait for Async Job, then place this node again after the wait. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Submits nothing and spends nothing. | Check the settings and the cap and report the estimate. Submits nothing. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Makes a video from a prompt, a source image asset or an image URL with a |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
