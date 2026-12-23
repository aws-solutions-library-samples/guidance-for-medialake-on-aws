# Build Asset Relationship

`build-asset-relationship` · latest **1.0.0** · runs as `lambda`

> Links the pipeline's asset to another asset or to a canonical entity. The link carries this pipeline run, so Activity on the entity shows the run and step that made it.

Links the pipeline's asset to another asset or to a canonical entity. targetKind=asset creates a typed cross-asset edge (POST /v1/assets/{id}/relationships; type is one of ATTACHES_TO, DERIVED_FROM, DUPLICATE_OF, MEMBER_OF, REFERENCES, DEPENDS_ON, GROUPED_WITH). targetKind=entity creates a typed asset-to-entity link (POST /v1/entities/assets/{id}/relationships; the relationship type is a published scope=relationship schema whose endpoint/cardinality contract the Entity Service enforces). The asset id falls back to the standard trigger locations (inputs.data.detail.asset_id, then inputs.data.asset_id).

### Run provenance

When the target is an entity, the link is sent with this node's run (and any model calls that
fed it), so Activity on the entity shows the pipeline run and step that created the link. The
body never names a user or a step; the Entity Service verifies the run and derives both. This
node makes one direct call and does not use the batch endpoint, so the 24-hour replay window of
the batch-writing nodes does not apply to it.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry the asset id (detail.asset_id / asset_id) and the target id accessible via targetIdSourcePath. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `relationship_created` |  | targetKind=asset: {source_asset_id, target_asset_id, type}. targetKind=entity: {relationship_id, relationship_type, source_id, target_id}. asset_id passes through top-level. |
| `failure` |  | Structured NodeError when the service rejects the link (unknown type, endpoint/cardinality violation, missing target) or on transport failure. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `targetKind` | Target Kind | `select` | config | `entity` |  | Link the asset to another asset, or to a canonical entity. |
| `relationshipType` | Relationship Type | `text` | config |  |  | targetKind=asset: one of ATTACHES_TO, DERIVED_FROM, DUPLICATE_OF, MEMBER_OF, REFERENCES, DEPENDS_ON, GROUPED_WITH. targetKind=entity: a published scope=relationship schema id (e.g. 'depicts'). |
| `assetId` | Asset ID | `text` | config |  |  | The source asset. If absent, falls back to inputs.data.detail.asset_id then inputs.data.asset_id. |
| `targetId` | Target ID | `text` | config |  |  | The target asset id (targetKind=asset) or entity id (targetKind=entity). Overridden by targetIdSourcePath when that resolves. |
| `targetIdSourcePath` | Target ID Source Path | `text` | config |  |  | Dot-path into inputs.data resolving to the target id (e.g. 'entity_id' after a create-entity node). |
| `metadata` | Edge Metadata | `json` | config |  |  | Typed edge metadata carried on the relationship (e.g. {"confidence": 0.9}). Only keys the relationship type declares are accepted, plus startTime, endTime, startDate, endDate, parts, guestStartTime, positionIdentity, sourceAssetId, hourAssetId, live, confidence and evidenceModality; any other key is refused (ENT_EDGE_METADATA_INVALID). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Links the pipeline's asset to another asset or to a canonical entity. The |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
