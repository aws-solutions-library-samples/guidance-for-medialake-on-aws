# Build Entity Relationship

`build-entity-relationship` · latest **1.0.0** · runs as `lambda`

> Creates a typed entity-to-entity relationship through the Entity Service (POST /v1/entities/{sourceEntityId}/relationships).

Creates a typed entity-to-entity relationship through the Entity Service (POST /v1/entities/{sourceEntityId}/relationships). The relationship type must be a published scope=relationship schema; the service — never this node — enforces the type's endpoint, cardinality, self-link, and circularity contract, persists the dual-item edge, and emits RelationshipCreated (the graph sync worker MERGEs the typed Neptune edge). Source/target entity ids resolve from config or dot-paths into the upstream payload (source falls back to inputs.data.entity_id, so it chains naturally after create-entity / find-match-entity).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry entity ids accessible via the sourcePath fields (source falls back to inputs.data.entity_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `relationship_created` |  | {relationship_id, relationship_type, source_id, target_id}. Passes the upstream entity_id through top-level for further chaining. |
| `failure` |  | Structured NodeError when the Entity Service rejects the link (unknown type, endpoint/cardinality violation, missing target) or on transport failure. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `relationshipType` | Relationship Type | `text` | config |  |  | The relationship type id (a published scope=relationship schema, e.g. 'member-of'). |
| `sourceEntityId` | Source Entity ID | `text` | config |  |  | The owning/source entity. If absent, resolves sourceEntityIdSourcePath, then falls back to inputs.data.entity_id. |
| `sourceEntityIdSourcePath` | Source Entity ID Source Path | `text` | config |  |  | Dot-path into inputs.data resolving to the source entity id. |
| `targetEntityId` | Target Entity ID | `text` | config |  |  | The target entity. If absent, resolves targetEntityIdSourcePath. |
| `targetEntityIdSourcePath` | Target Entity ID Source Path | `text` | config |  |  | Dot-path into inputs.data resolving to the target entity id. |
| `metadata` | Edge Metadata | `json` | config |  |  | Typed edge metadata carried on the relationship (e.g. {"confidence": 0.9}). Only keys the relationship type declares are accepted, plus startTime, endTime, startDate, endDate, parts, guestStartTime, positionIdentity, sourceAssetId, hourAssetId, live, confidence and evidenceModality; any other key is refused (ENT_EDGE_METADATA_INVALID). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Creates a typed entity-to-entity relationship through the Entity Service |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
