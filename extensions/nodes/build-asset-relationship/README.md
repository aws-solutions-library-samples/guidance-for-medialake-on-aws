# Build Asset Relationship

Links the pipeline's asset to another asset or to a canonical entity. targetKind=asset creates a typed cross-asset edge (POST /v1/assets/{id}/relationships; type is one of ATTACHES_TO, DERIVED_FROM, DUPLICATE_OF, MEMBER_OF, REFERENCES, DEPENDS_ON, GROUPED_WITH). targetKind=entity creates a typed asset-to-entity link (POST /v1/entities/assets/{id}/relationships; the relationship type is a published scope=relationship schema whose endpoint/cardinality contract the Entity Service enforces). The asset id falls back to the standard trigger locations (inputs.data.detail.asset_id, then inputs.data.asset_id).

## Run provenance

When the target is an entity, the link is sent with this node's run (and any model calls that
fed it), so Activity on the entity shows the pipeline run and step that created the link. The
body never names a user or a step; the Entity Service verifies the run and derives both. This
node makes one direct call and does not use the batch endpoint, so the 24-hour replay window of
the batch-writing nodes does not apply to it.
