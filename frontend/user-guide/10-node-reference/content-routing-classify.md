# Content Routing Classify

`content-routing-classify` · latest **1.0.0** · runs as `lambda`

> Labels a video's content type, programme form and production stage with Nova 2 Lite; first pass on 16 frames, second tier on 32-frame contact sheets plus audio.

Labels a video — content type, programme form, production stage — and the model's confidence
for each, through the Models Service. The wording and the answer's shape are a Prompt Service
prompt (`prompt` parameter: `content-routing-first-pass-prompt` or
`content-routing-second-tier-prompt`); the node only fills its slots and reads the contracted
answer. Two tiers: `first_pass` on the evidence node's 16 frames, routing to `escalate` when the
content-type or programme-form confidence is below `escalationThreshold`; `second_tier` on the
evidence node's 32 `sheet_frames` drawn as two contact sheets plus an audio transcript, always
final. The output `routing`
is the `analysis.content-routing` namespace value.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | First pass: the evidence node's output. Second tier: the transcription output (segments, language); the evidence is read from the node named by 'evidenceNode'. |
| `sheets` |  | Second tier only: the contact-sheet node's output (its sheet_uris are read). Also reachable by alias via 'sheetNode'. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `decision` |  | routed_to (accept \| escalate \| final), routing (the analysis.content-routing namespace value), facets with confidences, tier, schema_violations, usage. |
| `failure` |  | Emitted when evidence is missing or the model call fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | Vision model that labels the video. The evaluated default is Amazon Nova 2 Lite. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "range": "^1"}` |  | The prompt the model runs, from the Prompt Service, bound to a major range (default ^1: every compatible version), a label such as production, or an exact version. An inline prompt is content this node carries (standard type only; not allowed in shipped pipeline templates). Variables the node supplies itself are listed in the node's supplied variables; the rest are mapped in Variables. |
| `tier` | Tier | `select` | config | `first_pass` |  | first_pass: up to 16 frames, routes to escalate when unsure. second_tier: the evidence node's 32 sheet frames on two contact sheets plus the audio transcript, final. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `low` |  | Nova 2 extended reasoning. Evaluated: low for the first pass (makes its confidence meaningful), medium for the second tier. |
| `escalationThreshold` | Escalation Threshold | `number` | config | `0.95` |  | First pass only: escalate when the content-type or programme-form confidence is below this (0.95 escalated ~39 % of the test corpus; 0.9 ~8 %). |
| `evidenceNode` | Evidence Node Alias | `text` | config | `routing_evidence` |  | Alias of the content-routing-evidence node whose output to read when the upstream payload does not carry the evidence. |
| `sheetNode` | Contact-Sheet Node Alias | `text` | config | `routing_contact_sheets` |  | Second tier only: alias of the contact-sheet node whose sheet_uris to use (default routing_contact_sheets). Ignored if the upstream payload already carries sheet_uris. |
| `safetyChecker` | Safety Checker | `boolean` | config | `true` |  | Keep the provider's content safety checks on (default). Turning them off needs the models:disable_safety permission and is recorded on the invocation. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Labels a video's content type, programme form and production stage with Nova |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
