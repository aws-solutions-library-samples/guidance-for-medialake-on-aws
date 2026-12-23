# Remove Entity Relationship

`remove-entity-relationship` · latest **1.0.0** · runs as `lambda`

Deletes relationships of an entity, by id or by type and other end.

> Deletes an entity's relationships named by id, or every relationship of one type to one other end. A link already gone is unchanged. Limited by a tenant cap, with a dry run.

Deletes relationships of one entity. Each delete removes both copies of the link, from either
end.

### What goes

Name the links one of two ways, never both:

| Setting | What is removed |
|---|---|
| `relationship_ids` | Exactly these ids, for example wired from Get Entity's `relationships`. |
| `type` plus `target_entity_id` | Every relationship of that type between the entity and that other end (an entity or an asset). They are listed first with `GET /entities/{id}/relationships`. |

`type` alone is refused: it would remove every link of a type. With **Entity ID** empty the node
uses the run's entity subject; with none, or several, the step fails.

A link listed from an entity merged into this one is stored under that entity, so it is deleted
through that entity.

### Guards

- **Cap.** The tenant's `maxItemsPerStateChange` (1 to 500, default 100); `max_items` can only
  lower it. More ids, or more matching links, fail the step before any delete.
- **Same input, same result.** A link already gone (404) is `unchanged`, so a second run writes
  nothing. A type and other end with no match is one `unchanged` entry with an empty
  `relationship_id`.
- **`dry_run`** deletes nothing. In type mode it lists the matches; with `relationship_ids` it
  does not check that the ids exist.
- **Empty.** `relationship_ids` given but empty fails the step unless `fail_when_empty` is off.

### Result

The `result` output holds `changed`, `unchanged` and `refused`, each entry with
`relationship_id`, `code` and `reason`, plus the three counts, `entity_id`, `dry_run` and
`relationship_ids` (removed or already gone). A refused delete (for example 409
`ENTITY_MERGED`) is reported with the service's code and does not fail the step unless
`fail_on_refused` is on. A denied call (403) fails the step.

Deletes are made as the service identity (`pipeline-node`), which holds `entities:read` and
`entities:link`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data. Ids arrive through the settings. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | What was removed, what was already gone and what was refused. |
| `failure` |  | Emitted on a setup error, a limit breach, a denied call, or a refusal when fail_on_refused is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entity_id` | Entity ID | `text` | either |  | Empty uses the run's entity subject. | The entity whose relationships go. Leave empty to use the run's entity subject. |
| `relationship_ids` | Relationship IDs | `array` | either |  | Exact ids, for example from Get Entity's relationships. | The relationships to remove. Leave empty to remove by type and other end instead. |
| `type` | Relationship Type | `text` | either |  | For example has-participant. Needs Other End. | With Other End: remove every relationship of this type between the two. |
| `target_entity_id` | Other End | `text` | either |  | An entity or asset id. Needs Relationship Type. | With Relationship Type: the entity or asset at the other end. |
| `max_items` | Max Items | `number (integer)` | config |  | Fail when more relationships match. Can only go below the tenant limit. | Lowers the tenant limit for this step. It cannot raise it. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Read only. Report what would change and write nothing. | Read only. Report what would change without writing. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` | Fail the step after all were tried if any was refused. | Fail the step after every relationship was tried if any was refused. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when Relationship IDs is given but empty (the default). Off: the step succeeds with zero counts. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Deletes an entity's relationships by id, or every relationship of one |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
