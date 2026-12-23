# Generate Audio

`generate-audio` · latest **1.0.0** · runs as `lambda`

Makes audio from a prompt with a Models Service model, under a per-run cap.

> Generate speech or sound from a prompt through the Models Service. Counted against the run's generation cap; checks the cap first and has a dry run.

Makes speech or sound from a prompt with an audio model from the Models Service (an alias or
an onboarded provider model). The node calls `POST /models/generate/audio` as the
`pipeline-node` service identity. The Models Service holds the provider keys and applies
tenant policy and cost tracking. Each file is saved as an artifact of the step.

### Spend and the run cap

Every generation is billed. The tenant setting `pipelines.maxGenerationsPerRun` (default 5,
1 to 50) caps the audio and video generations of one run, counted together.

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
  (`generations`, `audio_seconds`). It submits nothing. Read a price with
  `POST /models/estimate` before a real run.

### Inline or asynchronous

- **Inline** (default): the step submits all `count` jobs, then waits for them together, up to
  about 3.5 minutes, and saves each file.
- **Asynchronous**: the step submits one job (`count` 1) and emits **Job Handle**. Wire it into
  **Wait for Async Job**, then place Generate Audio again after the wait to save the file:

  ```
  Generate Audio (Asynchronous on) → Wait for Async Job → Generate Audio → …
  ```

### Settings

| Setting | Meaning |
|---|---|
| `prompt` | The text to speak or the sound to make. `{{path}}` variables are filled from upstream data |
| `model` | An audio model or alias |
| `duration_seconds` | Length of each file, 1 to 60. Empty: 10 |
| `voice_id` | Voice for a text-to-speech model |
| `count` | Generations in this step, 1 to 50, at most the tenant cap |
| `async` | Submit one job and emit Job Handle |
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
| `audio` |  | The saved audio files (inline mode, or the collect step after Wait for Async Job), or the estimate on a dry run. |
| `job_handle` |  | Asynchronous mode only: wire into Wait for Async Job, then place Generate Audio again after the wait to collect the file. |
| `failure` |  | Emitted on a setup error, count over the cap, the run's cap reached mid-step (names the jobs already submitted), or a failed job. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `prompt` | Prompt | `textarea` | config | `` |  | The text to speak or the sound to make. {{path}} variables are filled from upstream data. |
| `model` | Model | `model_reference` | config |  |  | Model to use. Pick an alias or an onboarded provider model with audio generation; the Models Service resolves it and applies policy and cost tracking. |
| `duration_seconds` | Length (Seconds) | `number (integer)` | config |  | Shorter costs less. Empty: 10 seconds. | Length of each file, 1 to 60. Empty is 10. |
| `voice_id` | Voice | `text` | config | `` |  | Voice id for a text-to-speech model. Empty uses the model's default voice. |
| `count` | Count | `number (integer)` | config | `1` | Each one is billed. The run's cap counts every step. | Generations in this step, 1 to 50. Over the tenant's pipelines.maxGenerationsPerRun fails before any call. |
| `async` | Asynchronous | `boolean` | config | `false` | Takes count 1. Use for models slower than the step's wait. | Queue one job and emit Job Handle instead of waiting. Wire it into Wait for Async Job, then place this node again after the wait. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Submits nothing and spends nothing. | Check the settings and the cap and report the estimate. Submits nothing. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Makes speech or sound from a prompt with a Models Service audio model, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
