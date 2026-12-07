# Image Generation

`image-generation` · latest **1.0.0** · runs as `lambda`

> Generate an image from a prompt through the Models Service, or edit a source image (image-to-image) on a model that takes one.

Generates one image from a text prompt with an image model from the Models Service (an
alias or an onboarded provider model). The Models Service holds the provider
credentials and applies tenant policy and cost tracking. The image is saved as an
artifact of the step.

### Inline or asynchronous

- **Inline** (default): the step waits for the image, up to about 80 seconds. Most
  image models finish well inside that, since the Models Service already waits up to
  a minute for the provider.
- **Asynchronous**: for models that can take longer, such as queued
  providers or high-reasoning image models. The step queues the job and emits
  **Job Handle**; wire it into **Wait for Async Job**, then place Image Generation
  again after the wait. The second instance reads the finished job and saves the
  image:

  ```
  Image Generation (Asynchronous on) → Wait for Async Job → Image Generation → …
  ```

  The pipeline waits for as long as the job runs, without the step timing out.

Prompt variables (`{{path.to.value}}`) are filled from the upstream data.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Upstream data for prompt variables, or, in asynchronous mode, the completion payload from Wait for Async Job, which makes this instance read the finished job instead of submitting a new one. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `image` |  | The generated image (inline mode, or the collect step after Wait for Async Job). |
| `job_handle` |  | Asynchronous mode only: wire into Wait for Async Job, then place Image Generation again after the wait to collect the image. |
| `failure` |  | Emitted when image generation fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `prompt` | Prompt | `textarea` | config | `` |  | Text prompt describing the image to generate |
| `model` | Model | `model_reference` | config |  |  | Model to use for generation. Pick an alias or an onboarded provider model; the Models Service resolves the reference and applies policy and cost tracking. No default: pick a text-to-image model your catalog lists. |
| `width` | Width | `slider (integer)` | config | `1024` |  | Image width in pixels |
| `height` | Height | `slider (integer)` | config | `1024` |  | Image height in pixels |
| `source_asset_id` | Source image asset | `text` | config | `` |  | Optional. An image asset to edit (image-to-image). Supports {{nodes.*}} expressions, for example the trigger's asset. Leave blank to generate from the prompt alone. The model must accept a source image; the Models Service refuses it otherwise. |
| `strength` | Edit strength | `slider` | config | `0.6` |  | How far the result may move from the source image (0.05 keeps it close, 1 ignores it). Used only with a source image. |
| `async` | Asynchronous | `boolean` | config | `false` |  | Queue the job and emit Job Handle instead of waiting in this step. Use for models that can take longer than about a minute; wire Job Handle into Wait for Async Job, then place this node again after the wait. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Generate an image from a prompt through the Models Service, or edit a source |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
