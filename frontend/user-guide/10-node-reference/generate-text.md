# Generate Text

`generate-text` · latest **1.0.0** · runs as `lambda`

> Generates text (write, rewrite, draft, template) from a prompt or structured input by invoking a model via the Models Service with a prompt compiled by the Prompt Service.

Generates text (write, rewrite, draft, template) from a prompt or structured input by invoking a model via the Models Service with a prompt compiled by the Prompt Service.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream text or structured data used as prompt input |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `text` |  | The generated text produced by the model |
| `failure` |  | Emitted when generation fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | Model to generate the text. Pick an alias or an onboarded provider model; the Models Service resolves the reference and applies policy and cost tracking. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "range": "^1"}` |  | The prompt the model runs, from the Prompt Service, bound to a major range (default ^1: every compatible version), a label such as production, or an exact version. An inline prompt is content this node carries (standard type only; not allowed in shipped pipeline templates). Variables the node supplies itself are listed in the node's supplied variables; the rest are mapped in Variables. |
| `variables` | Prompt Variables | `prompt_slots` | config | `{}` |  | Values for the variables the selected prompt declares, by name. Each value may reference upstream data with {{path.to.value}}; a media variable takes an asset reference. Rows come from the prompt; a variable the prompt does not declare, or a required one left unmapped, is refused when the pipeline is saved. Variables the node supplies itself need no row. |
| `safetyChecker` | Safety Checker | `boolean` | config | `true` |  | Keep the provider's content safety checks on (default). Turning them off needs the models:disable_safety permission and is recorded on the invocation. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Generates text (write, rewrite, draft, template) from a prompt or structured |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
