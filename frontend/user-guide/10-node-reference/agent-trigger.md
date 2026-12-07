# Agent Trigger

`agent-trigger` · latest **1.0.0** · runs as `eventbridge`

> Allows the interface agent to launch this pipeline on an asset from chat.

Allows the interface agent to launch this pipeline on an asset from chat. Optionally restrict which teams and/or users may launch it; when both filters are empty, any user with tenant-level pipeline execute permission may launch it.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when the interface agent launches this pipeline on an asset |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `allowedTeams` | Allowed Teams | `multiselect` | config | `[]` |  | Restrict launching to members of these teams. Leave empty to not filter by team. |
| `allowedUsers` | Allowed Users | `multiselect` | config | `[]` |  | Restrict launching to these specific users. Leave empty to not filter by user. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Allows the interface agent to launch this pipeline on an asset from chat. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
