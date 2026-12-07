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
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "alias": "production"}` |  | Prompt template that instructs the model. Referenced by its stable id (the picker shows the friendly name + alias); the Models Service compiles it via the Prompt Service. |
| `slots` | Prompt Slots | `prompt_slots` | config | `{}` |  | Values for the slots the selected prompt declares. Each value may reference upstream data with {{path.to.value}}. Rows come from the prompt; a slot the prompt does not declare, or a required slot left unmapped, is refused when the pipeline is saved. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Generates text (write, rewrite, draft, template) from a prompt or structured |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
