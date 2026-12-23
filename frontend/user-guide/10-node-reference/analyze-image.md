# Analyze Image

`analyze-image` · latest **1.0.0** · runs as `lambda`

> Sends an image to a multimodal (vision) model with a prompt compiled by the Prompt Service to extract topics, summarize, describe, classify, or caption.

Sends an image to a multimodal (vision) model with a prompt compiled by the Prompt Service to extract topics, summarize, describe, classify, or caption. The image is either an asset's own representation or an explicit S3 URI (e.g. an extracted video frame), so the node also serves frame-level analysis. Map-eligible: read-only, one image per invocation.

### 1.3.0 — an unset Reasoning Effort is Low (fix)

1.2.0's manifest and description give Reasoning Effort a default of Low, but the
handler read an absent value as None and sent no reasoning setting, so a pipeline
that never set the field ran Claude Sonnet 5.5 at its high default effort. 1.3.0
sends `low` when the field is absent; None or an empty value still sends no
reasoning setting. Inputs and outputs are unchanged.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `image` |  | Upstream image (or the triggering asset's image) to analyze |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | The structured analysis produced by the vision model (e.g. topics, summary) |
| `failure` |  | Emitted when the analysis fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Vision Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | Multimodal model that can see images. Pick an alias or an onboarded provider model; the Models Service resolves the reference and applies policy and cost tracking. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "range": "^1"}` |  | The prompt the model runs, from the Prompt Service, bound to a major range (default ^1: every compatible version), a label such as production, or an exact version. An inline prompt is content this node carries (standard type only; not allowed in shipped pipeline templates). Variables the node supplies itself are listed in the node's supplied variables; the rest are mapped in Variables. |
| `imageUri` | Image URI | `text` | config | `` |  | Explicit image to analyze, as an s3://bucket/key URI (presigned for the model) or an already-fetchable https:// URL. When set it BYPASSES asset resolution entirely — which is the only way to analyze a single video frame, since an asset's representations resolve to the video, not to a still. Accepts {{path}} references so a Map chunk item can supply one frame per invocation. |
| `assetId` | Asset ID | `text` | config | `` |  | Asset whose own image representation is analyzed. Defaults to the triggering asset ({{nodes.<trigger>.output.asset_id}}). Ignored when imageUri is set, except as provenance on the output. |
| `variables` | Prompt Variables | `prompt_slots` | config | `{}` |  | Values for the variables the selected prompt declares, by name. Each value may reference upstream data with {{path.to.value}}; a media variable takes an asset reference. Rows come from the prompt; a variable the prompt does not declare, or a required one left unmapped, is refused when the pipeline is saved. Variables the node supplies itself need no row. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `4096` |  | Maximum number of tokens the model may generate. Passed to the Models Service as input.maxTokens so a rich structured answer (e.g. a per-region graphic taxonomy) is not truncated mid-object by the provider's low default. Independent of the prompt: the prompt supplies the turns, input carries the provider knobs. Default 4096. Set to 0 to let the provider decide. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `low` |  | How much the model may think before it answers, for a model with extended reasoning. Default Low, because the default model (Claude Sonnet 5.5) thinks at high effort otherwise and can use up Max Output Tokens before it answers. Low, Medium or High is passed to the Models Service as input.reasoning.effort. None sends no reasoning setting; pick it for a model without reasoning. |
| `safetyChecker` | Safety Checker | `boolean` | config | `true` |  | Keep the provider's content safety checks on (default). Turning them off needs the models:disable_safety permission and is recorded on the invocation. |
| `hedgeAfterSeconds` | Resend A Slow Request After (Seconds) | `number` | config | `0` |  | When the model has not answered after this many seconds, send the same request once more and keep whichever answer arrives first. Cuts the rare slow read short, at the cost of a second model call for it. 0 (the default) never resends. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Sends an image to a multimodal (vision) model with a prompt compiled by the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
