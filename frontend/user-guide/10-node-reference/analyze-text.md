# Analyze Text

`analyze-text` · latest **1.0.0** · runs as `lambda`

> Analyzes text content (summarize, classify, extract, translate, sentiment) by invoking a model via the Models Service with a prompt compiled by the Prompt Service.

Analyzes text content (summarize, classify, extract, translate, sentiment) by invoking a model via the Models Service with a prompt compiled by the Prompt Service. Runs inline by default; set Asynchronous to submit a queued job instead, which lifts the 29-second API Gateway ceiling to the 15-minute job budget. In asynchronous mode the node emits a job handle for wait-for-async-job and, placed again after the wait, reads the finished job and emits the same analysis output as an inline run.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream text or structured data to analyze — or, in asynchronous mode, the completion payload from wait-for-async-job, which makes this instance read the finished job instead of submitting a new one. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | The structured analysis result produced by the model |
| `job_handle` |  | Asynchronous mode only: the {event_source, job_id, metadata} handle that wait-for-async-job consumes to park the execution until the model finishes. |
| `failure` |  | Emitted when the analysis fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | Model to run the analysis. Pick an alias or an onboarded provider model; the Models Service resolves the reference and applies policy and cost tracking. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "range": "^1"}` |  | The prompt the model runs, from the Prompt Service, bound to a major range (default ^1: every compatible version), a label such as production, or an exact version. An inline prompt is content this node carries (standard type only; not allowed in shipped pipeline templates). Variables the node supplies itself are listed in the node's supplied variables; the rest are mapped in Variables. |
| `variables` | Prompt Variables | `prompt_slots` | config | `{}` |  | Values for the variables the selected prompt declares, by name. Each value may reference upstream data with {{path.to.value}}; a media variable takes an asset reference. Rows come from the prompt; a variable the prompt does not declare, or a required one left unmapped, is refused when the pipeline is saved. Variables the node supplies itself need no row. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `4096` |  | Maximum number of tokens the model may generate. Passed to the Models Service as input.maxTokens so a rich structured answer (e.g. a segmentation/extraction JSON) is not truncated mid-object by the provider's low default. Independent of the prompt: the prompt supplies the turns, input carries the provider knobs. Default 4096. Set to 0 to let the provider decide. |
| `temperature` | Temperature | `number` | config |  |  | Sampling temperature (0-2). Use 0 for repeatable extraction and segmentation, so two runs over one input can be compared. Leave empty for the model's default; the service then sends none. Not sent when Reasoning Effort is set. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `low` |  | How much the model may think before it answers, for a model with extended reasoning. Default Low, because the default model (Claude Sonnet 5.5) thinks at high effort otherwise and can use up Max Output Tokens before it answers. None sends no reasoning setting; pick it for a model without reasoning. Low, Medium or High is passed to the Models Service as input.reasoning.effort and no temperature is sent, because a reasoning model refuses one. Thinking shares Max Output Tokens with the answer, so leave room for both. |
| `async` | Asynchronous | `boolean` | config | `false` |  | Submit the invocation as a queued job instead of calling the model inline. Use this when the model is slow rather than large: API Gateway cuts a connection at 29 seconds and that is a hard service limit, so a model needing longer cannot be reached inline at all. Wire the Job Handle output into wait-for-async-job, then place this node again after the wait to read the result. |
| `safetyChecker` | Safety Checker | `boolean` | config | `true` |  | Keep the provider's content safety checks on (default). Turning them off needs the models:disable_safety permission and is recorded on the invocation. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Analyzes text content (summarize, classify, extract, translate, sentiment) by |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
