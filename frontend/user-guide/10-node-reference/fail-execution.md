# Fail Execution

`fail-execution` · latest **1.0.0** · runs as `lambda`

> Stops the run as failed, with your error code and message. Compiles to a native Step Functions Fail state; place it on a branch, an outcome or a failure output.

Stops the run as failed, with your error code and message. Compiles to a native Step Functions Fail state; place it on a branch, an outcome or a failure output.

### What happens

The run ends **Failed** with error `PipelineStopped` and cause `<Error Code>: <Message>`.
No Lambda runs. Steps running beside it in the same parallel group are stopped.

A deliberate stop is shown as **Stopped by the Pipeline** (error class `stopped`), and it is not sent to the
pipeline's step dead-letter queue, so it is never redriven automatically.

### Where it can go

Save refuses (`PIPE_033`) a Fail Execution step that:

- leads to another step: it ends the run;
- every run would reach: put it after a Conditional Branch output, an outcome such
  as TMDB Lookup's No Match or HTTP Request's Client Error, a review decision, or a
  failure output;
- would be followed by another step. A branching pipeline runs parallel steps one
  after another, and a failure output runs its steps in order; connect Fail
  Execution after the last step on its path.

### Gotchas

- Code and message are fixed text; `{{…}}` references are refused.
- On a failure output, the run ends with this step's code instead of the failing
  step's own error. The failing step's error is still on its step record.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The path that should stop the run. Its data is not read. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `flow_type` | Flow Type | `select` | config | `fail` |  | Compiles to a native Step Functions Fail state. |
| `code` | Error Code | `text` | config |  |  | A short code for why the run stopped, in capitals: letters, digits and underscores. Shown with the failed run and in the run's Cause. |
| `message` | Message | `text` | config |  |  | What happened, for whoever reads the failed run. Fixed text: {{...}} references are not supported in this version. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Stops the run as failed, with your error code and message. Compiles to a |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
