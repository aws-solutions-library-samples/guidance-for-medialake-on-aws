# Update Entity Metadata

`update-entity-metadata` · latest **1.0.0** · runs as `lambda`

> Writes validated, versioned metadata onto a canonical entity through the Entity scope owner (Epic 4).

Writes validated, versioned metadata onto a canonical entity through the Entity scope owner. The service resolves the namespace config from Schema, validates the payload, persists an immutable MetaVersion, verifies the run's true execution mode server-side, and applies the direct|gated|review gate; this node carries createdByRunId = node_run_id and an optional writeModeOverride, and surfaces the returned {metaVersion, alias} on its step output so operators see which writes were held candidate and why. Under a 'review'-mode namespace the value lands as a held candidate; promotion of held candidates is API-only in Phase 1 (the human review surface is deferred). This node is one of exactly two nodes permitted to write scope-owner metadata (with update-asset-metadata) — enforced by the packaging lint.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry entity_id and the namespace payload fields accessible via sourcePath. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `metadata_updated` |  | Versioned write result: {entity_id, namespace, meta_version, alias, held_candidate, effective_write_mode, gate_reason, compliance_status, validation_errors}. |
| `failure` |  | Structured NodeError when the write is rejected (schema validation 422) and fail_on_invalid is true, or on transport failure. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entityId` | Entity ID | `text` | config |  |  | The entity to update. If absent, falls back to inputs.data.detail.entity_id then inputs.data.entity_id. |
| `namespace` | Namespace | `text` | config |  |  | Versioned metadata namespace id on the entity scope (e.g. 'person-core', 'person-editorial'). |
| `metadata` | Metadata | `json` | config |  |  | Static namespace payload fields. Merged with sourcePath extraction (sourcePath values win on collision). |
| `sourcePath` | Source Path | `text` | config |  |  | Dot-path into inputs.data whose dict value is merged over 'metadata'. |
| `confidence` | Confidence | `number` | config |  |  | Producer-declared confidence signal (0-1) consumed by the 'gated' write mode. |
| `complianceStatus` | Compliance Status | `select` | config |  |  | Producer-declared compliance signal; can only make the write stricter. |
| `writeModeOverride` | Write Mode Override | `select` | config |  |  | Per-node write-mode override applied with precedence namespace default <- this override. Test/draft runs are forced candidate server-side regardless. |
| `fail_on_invalid` | Fail on Invalid | `boolean` | config | `true` |  | When true (default), a scope-owner schema validation rejection (422) raises and stops the node. When false, the rejection is recorded in the output and the step completes. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes validated, versioned metadata onto a canonical entity through the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
