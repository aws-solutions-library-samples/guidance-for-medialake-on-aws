# Create Entity

`create-entity` · latest **1.0.0** · runs as `lambda`

> Creates a canonical entity, once per identity: a repeat create (retry, parallel Map item, another run) returns the existing entity. Reports whether each one resolved.

Creates a canonical entity through the Entity Service (POST /v1/entities). The entity type must be a published scope=entity schema (the type catalog is projected from the Schema Service). Carries optional aliases, external ids, and loose V1 metadata; schema-governed versioned metadata is written separately by the update-entity-metadata node. Emits the new entity_id at the top level of its output so downstream entity nodes resolve it automatically. Server-side, creation emits EntityCreated (identity resolution + graph sync + search indexing follow asynchronously).

### One entity per identity

Every create sends an identity key, and the Entity Service returns the existing entity when the key was used before: a retry, a parallel Map Items item or another run never creates a duplicate. A key that belongs to a merged entity returns the entity it was merged into.

**Resolution** decides the key:

| Resolution | Key | Use for |
|---|---|---|
| Resolve | the external id, else the name | topics, organisations, places (the default for non-person types) |
| Corroborate | the external id, else the name plus the first **Corroborate With** field that has a value | people (the default for person types) |
| Always create | none: every mention is its own entity | types where duplicates are expected |

A person with neither an external id nor a corroborating value is created on its own and flagged `uncorroborated`, so two people who share a name are never merged on the name alone. Fuzzy matching against existing entities is not done here: use Find Match Entity (scored) before this step.

Every result carries `resolution`: `outcome` (`created`, `converged` when the entity already existed, `merged_redirect` with `resolvedFrom`, `uncorroborated`, or `skipped` for a chunk item with no name), `resolved`, `basis` and `identityKey`.

As a Map Items processor it creates one entity per chunk item (paths are read relative to the item) and returns `results` in item order plus `counts` per outcome; use a `concat` reduce. Keep chunks at 50 items or fewer.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry the entity name and metadata fields accessible via nameSourcePath / sourcePath. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `entity_created` |  | The entity: {entity_id, entity_type_id, name, entity} plus resolution {outcome, resolved, basis, identityKey, resolvedFrom}. entity_id is also set top-level. As a Map Items processor: results (one per chunk item, same shape) and counts per outcome. |
| `failure` |  | Structured NodeError when the Entity Service rejects the create (unknown type, validation) or on transport failure. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entityTypeId` | Entity Type | `text` | config |  |  | The entity type id (a published scope=entity schema, e.g. 'person'). |
| `resolution` | Resolution | `select` | config | `auto` |  | How a mention becomes an identity. Auto: Corroborate for person types, Resolve otherwise. Resolve keys on the external id, else the name. Corroborate also needs a Corroborate With field. Create never matches. |
| `corroborateWith` | Corroborate With | `array` | config |  |  | Fields that confirm who a same-name person is (for example affiliation, role, faceId), read from Corroborate Source Path. The first with a value joins the name in the identity key. |
| `corroborateSourcePath` | Corroborate Source Path | `text` | config | `` |  | Dot-path in the input (or the chunk item) to the object holding the Corroborate With fields. Empty for the input itself. |
| `externalIdKey` | External ID Key | `text` | config | `` |  | Which external id keys the identity when there are several (for example wikidata). Empty uses the first in sorted order. |
| `name` | Name | `text` | config |  |  | Static entity name. Overridden by nameSourcePath when that resolves. |
| `nameSourcePath` | Name Source Path | `text` | config |  |  | Dot-path into the input (or, in Map Items, into each chunk item) whose string value becomes the entity name (wins over the static name). |
| `aliases` | Aliases | `json` | config |  |  | Alternative names for the entity (JSON array of strings). |
| `aliasesSourcePath` | Aliases Source Path | `text` | config | `` |  | Dot-path in the input (or the chunk item) to a list of alternative names, added to Aliases. |
| `externalIds` | External IDs | `json` | config |  |  | Static external id map, e.g. {"tmdb": "123"}. Merged with externalIdsSourcePath extraction (extracted values win). |
| `externalIdsSourcePath` | External IDs Source Path | `text` | config |  |  | Dot-path into inputs.data whose dict value is merged over 'externalIds'. |
| `metadata` | Metadata | `json` | config |  |  | Loose V1 entity metadata (NOT the versioned namespace surface). Merged with sourcePath extraction (sourcePath values win). |
| `sourcePath` | Metadata Source Path | `text` | config |  |  | Dot-path into inputs.data whose dict value is merged over 'metadata'. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Creates a canonical entity, once per identity: a repeat create (retry, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
