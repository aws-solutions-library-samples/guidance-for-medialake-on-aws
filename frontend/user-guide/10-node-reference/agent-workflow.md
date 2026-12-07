# Agent Workflow

`agent-workflow` · latest **1.0.0** · runs as `agentcore`

> Run a multi-step AI agent workflow (Phase 3 — placeholder only). Reserved shell for the Agents Service integration; not placeable until the agent runtime ships.

Run a multi-step AI agent workflow (Phase 3 — placeholder only). Reserved shell for the Agents Service integration; not placeable until the agent runtime ships.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `context` |  | Upstream data and asset context passed to the agent workflow |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | Structured agent workflow result flowing downstream |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `agent_reference` | Agent | `agent_reference` | config |  |  | Reference to the agent workflow to execute |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Run a multi-step AI agent workflow (Phase 3 — placeholder only). Reserved |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
