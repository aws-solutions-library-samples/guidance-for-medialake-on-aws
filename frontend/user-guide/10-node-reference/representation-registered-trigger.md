# Representation Registered Trigger

`representation-registered-trigger` · latest **1.0.0** · runs as `eventbridge`

> Triggers the pipeline when a representation of the selected type is registered on an asset by another workflow.

Triggers the pipeline when a representation of the selected type is registered on an asset by another workflow. For example, fire when a viewing proxy is produced so a downstream pipeline can consume that proxy.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when a representation matching the selected type(s) is registered |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `representation_types` | Representation Types | `multiselect` | config | `[]` |  | Fire when a representation of any selected type is registered. Leave empty to fire for any representation. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Triggers the pipeline when a representation of the selected type is |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
