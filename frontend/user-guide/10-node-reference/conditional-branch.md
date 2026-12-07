# Conditional Branch

`conditional-branch` · latest **1.0.0** · runs as `lambda`

> Evaluates an ordered list of conditional rules against the incoming data and routes the payload to the first matching output branch.

Evaluates an ordered list of conditional rules against the incoming data and routes the payload to the first matching output branch. Supports 13 operators (eq, ne, gt, gte, lt, lte, exists, notExists, contains, startsWith, endsWith, in, regex). Unmatched inputs are sent to the default output.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Data to evaluate against the configured branch rules |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `default` |  | Output for data that does not match any defined branch rule |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `branches` | WORKFLOWS.CONDITIONAL_BRANCH.FIELD.LABEL | `conditional_branch_rules` | config | `[]` |  | WORKFLOWS.CONDITIONAL_BRANCH.FIELD.DESCRIPTION |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Evaluates an ordered list of conditional rules against the incoming data and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
