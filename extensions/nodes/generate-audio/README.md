# Generate Audio

Makes speech or sound from a prompt with an audio model from the Models Service (an alias or
an onboarded provider model). The node calls `POST /models/generate/audio` as the
`pipeline-node` service identity. The Models Service holds the provider keys and applies
tenant policy and cost tracking. Each file is saved as an artifact of the step.

## Spend and the run cap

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

## Inline or asynchronous

- **Inline** (default): the step submits all `count` jobs, then waits for them together, up to
  about 3.5 minutes, and saves each file.
- **Asynchronous**: the step submits one job (`count` 1) and emits **Job Handle**. Wire it into
  **Wait for Async Job**, then place Generate Audio again after the wait to save the file:

  ```
  Generate Audio (Asynchronous on) → Wait for Async Job → Generate Audio → …
  ```

## Settings

| Setting | Meaning |
|---|---|
| `prompt` | The text to speak or the sound to make. `{{path}}` variables are filled from upstream data |
| `model` | An audio model or alias |
| `duration_seconds` | Length of each file, 1 to 60. Empty: 10 |
| `voice_id` | Voice for a text-to-speech model |
| `count` | Generations in this step, 1 to 50, at most the tenant cap |
| `async` | Submit one job and emit Job Handle |
| `dry_run` | Report the estimate; submit nothing |

## Output

`files` lists each saved file (`artifact_uri`, `job_id`, `content_type`, `duration_seconds`,
`provider`, `model`). `artifact_uri` and `job_id` repeat the first file. `estimate` says what
the step asked for.
