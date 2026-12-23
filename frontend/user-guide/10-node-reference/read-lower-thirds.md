# Read Lower Thirds

`read-lower-thirds` · latest **1.0.0** · runs as `lambda`

> Reads on-screen name cards from extracted frames, one frame at a time, via a vision model — and keeps each reading joined to the speaker_id the frame was grabbed for.

Reads on-screen name cards from extracted frames, one frame at a time, via a vision model — and keeps each reading joined to the speaker_id the frame was grabbed for. Takes extract-lower-third-frames' {time, speaker_id, frameUri} list, presigns each frame, invokes the lower-third prompt through the Models Service, and attaches the strict JSON reading {nameCard, name, role, organization, ...} to each frame as analysis. Its output is exactly merge-onscreen-names' input. A single frame's failure degrades to fewer names, not none. Purpose-built because map-items' reduce cannot carry the speaker join. The readings may instead come from a map-items fan-out over analyze-image (set mapManifestUri): the vision calls then run in parallel, removing the ~280-frame ceiling a single invocation has, while this node keeps the frame -> reading -> speaker_id join that merge-onscreen-names depends on.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `frames` |  | Upstream payload carrying a list of {time, speaker_id, frameUri} — typically extract-lower-third-frames' output. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `frames` |  | The frames enriched with an analysis object per frame (the lower-third reading), speaker_id preserved. Feed to merge-onscreen-names. |
| `failure` |  | Emitted when config is invalid, or when failOnError is set and a frame read fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `model` | Vision Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | Multimodal model that can see images. The Models Service resolves the reference and applies policy and cost tracking. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "range": "^1"}` |  | The prompt the model runs, from the Prompt Service, bound to a major range (default ^1: every compatible version), a label such as production, or an exact version. An inline prompt is content this node carries (standard type only; not allowed in shipped pipeline templates). Variables the node supplies itself are listed in the node's supplied variables; the rest are mapped in Variables. |
| `framesPath` | Frames Path | `text` | config | `frames` |  | Dot-path into the input to the list of frames to read. |
| `frameUriField` | Frame URI Field | `text` | config | `frameUri` |  | Field on each frame carrying the s3:// URI (or https:// URL) of the still to read. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `1024` |  | Maximum tokens the model may generate per frame. A card reading is small, so the default is modest. Set to 0 to let the provider decide. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `low` |  | How much the model may think before it reads a frame, for a model with extended reasoning. Default Low: a name card is a short read, and a model that thinks at high effort spends seconds and output tokens on it. Low, Medium or High is passed to the Models Service as input.reasoning.effort. None sends no reasoning setting; pick it for a model without reasoning. Applies to the inline path; with mapManifestUri set, the processor's own setting applies. |
| `mapManifestUri` | Map Manifest URI | `text` | config | `` |  | Optional. When set, the vision calls were ALREADY made by a map-items fan-out whose processor is analyze-image, and this node only re-attaches each reading to its frame — matching analyze-image's image_uri against the frame's frameUri, the one identifier that survives a chunk. Point it at {{nodes.<map alias>.output.manifest_uri}}. Leave blank to read inline, one model call per frame in this invocation, which is simpler but bounded by the 900s Lambda maximum at roughly 280 frames. The Map's chunks must hold exactly one frame each (chunking.chunk_size: 1); the node refuses a larger chunk rather than silently reading only its first frame. |
| `failOnError` | Fail On Error | `boolean` | config | `false` |  | Fail the node when any single frame read fails. Off by default: one unreadable frame degrades the lane to fewer names, not none. |
| `safetyChecker` | Safety Checker | `boolean` | config | `true` |  | Keep the provider's content safety checks on (default). Turning them off needs the models:disable_safety permission and is recorded on the invocation. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads on-screen name cards from extracted frames, one frame at a time, via a |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
