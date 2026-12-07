# Guard Partition Output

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

## 1.2.0 — raced retry efforts (feature)

`retryReasoningEffort` may name several efforts, comma-separated (`medium,high`, the
option "Medium And High, Raced"). A retry round then submits one job per effort at once
and keeps the first answer that is not degenerate; a degenerate or failed job is dropped
while the others finish. The round counts as one degenerate attempt only when every job
is unusable. On a test deployment a live hour's high-effort retry took up to 70 s after a long open
interview tail, on the window run's critical path; racing medium beside it bounds a round
by the high retry and usually ends it sooner. A single effort behaves exactly as 1.1.0.

## 1.3.0 — reads the partition job itself (feature)

The step may take the partition step's async job handle (`analyze-text` with
`async: true`) directly, with no Wait For Async Job or collect step between them. It polls
the job every second (`FIRST_POLL_SECONDS`, inside a 300 s budget; the job and the retries together stay inside 840 s), reads the finished
job's answer and records that call as its model invocation, as the collect step did. A
job that **failed** counts as a degenerate answer (`job_failed`) and is retried like a
placeholder. Behind a Wait For Async Job a failed job failed the run before the guard ran:
on a test deployment two live window runs failed on `INTERNAL_ERROR` when the model's answer was
stopped by its content filter, with no retry. An answer in `analyze-text`'s shape is
checked exactly as in 1.2.0.
