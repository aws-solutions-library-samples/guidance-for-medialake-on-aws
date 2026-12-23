# Guard Partition Output

`guard-partition-output` · latest **1.0.0** · runs as `lambda`

> Checks a model's transcript partition, retries a placeholder, failed or stuck job, and fails when retries run out, keeping a real low-coverage answer as the last resort.

Checks a transcript partition a model returned, re-runs the model call when the answer is
a placeholder, and fails the step when retries run out. Place it between the step that
reads the partition (the `analyze-text` collect step after `wait-for-async-job`) and
`normalize-partition`.

Built for the live-hour interview pipeline. One live hour's partition came back as a
single segment with `"x"` in every field: the prompt's output contract allowed it,
`normalize-partition` snapped the unparseable bounds to the hour's edges, and the run
succeeded with no interviews. A replay of the same event wrote 8.

- **Degenerate.** The answer is not a JSON object; `segments` is missing, not a list or
  empty; a `start_time` or `end_time` does not parse (`hh:mm:ss(.sss)` or seconds, the
  rule `normalize-partition` snaps with); an end is not after its start; or the segments
  cover less than `minCoverageFraction` (default 0.5) of the span from the first cue's
  start to the last cue's end (`cues`).
- **Retry.** With `retryOnDegenerate` (default on), the node submits the same request
  again as a queued Models Service job and polls it inside the step, up to `maxRetries`
  times (0–3, default 2). Configure `prompt`, `model`, `slots`, `maxTokens` and
  `reasoningEffort` exactly as on the partition step so a retry sends the same request.
  The node's own instance id keys the Models Service's idempotency header, so a retry is
  a fresh sampling rather than the partition step's cached job. All retries share a
  780 s budget inside the 900 s step.
- **Retry effort (1.1.0).** `retryReasoningEffort` sets the reasoning effort of the
  retries only. A placeholder is the model choosing not to plan at effort `low`, and an
  identical retry has the same odds, so `high` on the retries makes the model plan while
  the first, cheap attempt stays at `reasoningEffort`. `same` (the default) repeats
  `reasoningEffort`, which is 1.0.0's request.
- **Fail.** Still degenerate after the last retry, retry off, or a retried job that fails
  or does not finish in the budget: the step fails with the reasons and the attempt
  count, and nothing downstream runs.

Why a step and not a pipeline setting: pipelines have no loop construct, a Step Functions
retry re-runs a step with the same input (so it would re-read the same finished job), and
a Map wraps one node, not the submit, wait and collect chain.

Output: the accepted answer in `analyze-text`'s shape (`analysis`, `provider`, `usage`,
`prompt_id`, `prompt_diagnostics`, `async`, `job_id`), plus `attempts`, `retried` and
`degenerate_reasons` (one `{attempt, reasons}` per rejected answer) and, from 1.1.0,
`attempt_efforts` (the effort of each attempt).

### 1.2.0 — raced retry efforts (feature)

`retryReasoningEffort` may name several efforts, comma-separated (`medium,high`, the
option "Medium And High, Raced"). A retry round then submits one job per effort at once
and keeps the first answer that is not degenerate; a degenerate or failed job is dropped
while the others finish. The round counts as one degenerate attempt only when every job
is unusable. On a test deployment a live hour's high-effort retry took up to 70 s after a long open
interview tail, on the window run's critical path; racing medium beside it bounds a round
by the high retry and usually ends it sooner. A single effort behaves exactly as 1.1.0.

### 1.3.0 — reads the partition job itself (feature)

The step may take the partition step's async job handle (`analyze-text` with
`async: true`) directly, with no Wait For Async Job or collect step between them. It polls
the job every second (`FIRST_POLL_SECONDS`, inside a 300 s budget; the job and the retries together stay inside 840 s), reads the finished
job's answer and records that call as its model invocation, as the collect step did. A
job that **failed** counts as a degenerate answer (`job_failed`) and is retried like a
placeholder. Behind a Wait For Async Job a failed job failed the run before the guard ran:
on a test deployment two live window runs failed on `INTERNAL_ERROR` when the model's answer was
stopped by its content filter, with no retry. An answer in `analyze-text`'s shape is
checked exactly as in 1.2.0.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `analysis` *(required)* |  | The partition step's output: its answer in analyze-text's shape (analysis, provider, usage, prompt_id, prompt_diagnostics, async, job_id), or (1.3.0) its async job handle, which this step polls and reads itself, retrying a job that failed like a placeholder answer. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | The accepted partition in analyze-text's output shape, so normalize-partition reads it unchanged, plus how many attempts it took. |
| `failure` |  | Emitted when the partition is still degenerate (or its job failed) after the last retry, when retry is off, when a job does not finish in time, or on a configuration error. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `retryOnDegenerate` | Retry A Placeholder Answer | `boolean` | config | `true` |  | Re-run the partition request when the answer is degenerate. Off: a degenerate answer fails the step at once. |
| `maxRetries` | Maximum Retries | `number (integer)` | config | `2` |  | How many times the request is re-run before the step fails. Each retry is a new queued model job, polled inside this step. |
| `minCoverageFraction` | Minimum Coverage | `number` | config | `0.5` |  | The share of the transcript's cue time (the union of the cues' intervals, so a stretch with no cue does not count; 1.3.1) the segments must cover. 0 turns the coverage check off. |
| `acceptLowCoverageLastResort` | Keep A Low-Coverage Answer As A Last Resort | `boolean` | config | `true` |  | When every attempt is a well-formed partition whose only fault is low coverage (an ad break the model leaves unsegmented), keep the best-covering one instead of failing the step. normalize-partition fills the holes. Off: the step fails as before. |
| `cues` | Cue List | `text` | config | `` |  | The transcript's cue list the coverage is measured against, normally {{nodes.load_output.output.transcript}}. Accepts a JSON string. |
| `model` | Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | The model a retry calls. Set it to the partition step's model so a retry sends the same request. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "range": "^1"}` |  | The prompt a retry compiles. Set it to the partition step's prompt and binding. |
| `variables` | Prompt Variables | `prompt_slots` | config | `{}` |  | The partition step's variable values, as {{nodes.<alias>.output.<field>}} references. Sent as resolved; a reference relative to this step's input is not supported. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `4096` |  | As on analyze-text: passed as input.maxTokens. Default 4096; 0 lets the provider decide. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `none` |  | As on analyze-text: Low, Medium or High is sent as input.reasoning.effort; None sends no reasoning setting. |
| `retryReasoningEffort` | Retry Reasoning Effort | `select` | config | `same` |  | The reasoning effort a retry is sent with. Same repeats Reasoning Effort (1.0.0's request); High makes the model plan instead of writing a placeholder again, and costs only when the first answer was rejected. 1.2.0: Medium And High, Raced sends both at once and keeps the first usable answer, so a retry waits no longer than the high one alone and usually less. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Checks a model's transcript partition, retries a placeholder, failed or |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
