# Generate Video

Makes a video from a prompt, a first frame, or both, with a video model from the Models
Service (an alias or an onboarded provider model). The node calls
`POST /models/generate/video` as the `pipeline-node` service identity. The Models Service
holds the provider keys and applies tenant policy and cost tracking. Each file is saved as an
artifact of the step.

**It needs an active video model.** Set `model` to a provider model that is active in your
account and Region, or to the `default-video` alias once that alias points at one. A model
that is not ready fails the step before anything is submitted. Bedrock in us-east-1 lists no
video generation model today, so the node runs nowhere until one is onboarded.

## Spend and the run cap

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

## Source

Give a `prompt`, a first frame, or both. The first frame is `source_asset_id` (an image asset
the Models Service resolves) or `image_url` (an `https://` or `data:` URI), never both.

## Asynchronous or inline

- **Asynchronous** (default): most video models take minutes. The step submits one job
  (`count` 1) and emits **Job Handle**. Wire it into **Wait for Async Job**, then place
  Generate Video again after the wait to save the file:

  ```
  Generate Video (Asynchronous on) → Wait for Async Job → Generate Video → …
  ```

- **Inline**: the step submits all `count` jobs, then waits for them together, up to 13
  minutes, and saves each file.

## Settings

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

## Output

`files` lists each saved file (`artifact_uri`, `job_id`, `content_type`, `duration_seconds`,
`provider`, `model`). `artifact_uri` and `job_id` repeat the first file. `estimate` says what
the step asked for.
