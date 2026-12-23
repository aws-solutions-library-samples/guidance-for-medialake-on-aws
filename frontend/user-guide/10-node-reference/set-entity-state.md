# Set Entity State

`set-entity-state` · latest **1.0.0** · runs as `lambda`

Archives, trashes or restores entities. Never purges.

> Archives identities, moves entities to the trash or brings them back. Limited by a tenant cap, with a dry run and per-entity results. There is no purge.

Archives identities, moves entities to the trash, or brings them back. It never purges:
there is no purge action, and the node never calls a purge route.

**Archive and the unattended gate.** On a deployment with `faces.unattended_identities=false`,
archive is refused per entity with 403 `UNATTENDED_IDENTITIES_OFF`. There is no way around it
from a pipeline: the route accepts a pipeline's evidence only while that flag is on. Trash and
restore are not gated.

**Trash.** Trash sets an automatic purge date (`purge_at`) on the entity and releases its key
art, best effort. Restore does not bring the key art back. Trashing an entity already in the
trash writes nothing and is reported `unchanged`.

### Actions

| `action` | What it does | Route |
|---|---|---|
| `archive` | An identity to archived: hidden from default lists, still readable | `POST /entities/{id}/archive` |
| `trash` | Any entity to the trash | `DELETE /entities/{id}` |
| `restore` | A trashed entity back | `POST /entities/{id}/restore` |

An archive cannot be undone by this node or any route today: `restore` brings back only a
trashed entity and answers `NOT_IN_TRASH` for an archived one, and there is no unarchive route.

Archive sends `authorization: {policyRef: "pipeline:set-entity-state", runId: <node run id>}`
as its evidence, as the identity nodes do, plus `reason` when set.

### Guards

- **Cap.** The step reads the tenant's `maxItemsPerStateChange` (1 to 500, default 100).
  `max_items` can only lower it. Over the cap the step fails before any call.
- **Empty pick.** With **Entity IDs** not set, the node acts on the run's entity subject. Set
  but empty acts on nothing. Nothing to act on fails the step unless `fail_when_empty` is off.
- **Read first.** Every entity is read first (`POST /entities/batch-get`). One already in the
  wanted state is `unchanged` and gets no write, so a second run changes nothing.
- **`dry_run`** reads only and reports what would change. It does not predict the gate.

### Outcomes

| Answer | Outcome | `code` |
|---|---|---|
| Changed | `changed` | `CHANGED` (`WOULD_CHANGE` on a dry run) |
| Already archived, already in the trash | `unchanged` | `UNCHANGED` |
| Restore of an entity not in the trash (read, or 409) | `unchanged` | `NOT_IN_TRASH` |
| Archive 403 `UNATTENDED_IDENTITIES_OFF` | `refused` | `UNATTENDED_IDENTITIES_OFF` |
| Archive of a non-identity | `refused` | `NOT_AN_IDENTITY` |
| Archive of a merged entity (read, or 422) | `refused` | `MERGED` |
| Restore 409 `ENTITY_PURGING` or `ENTITY_TYPE_UNAVAILABLE` | `refused` | that code |
| Entity missing or not readable | `refused` | `NOT_FOUND`, `NO_ACCESS` |
| Other 4xx | `refused` | the service's code |
| `CONFLICT_RETRY` (too many writes at once) | the step fails and is retried | |
| Any other 403 | the step fails, not retried | |

A retried step reads again, so entities finished on the first try are `unchanged`.

### Result

The `result` output holds `changed`, `unchanged` and `refused`, each entry with `entity_id`,
`code` and `reason`, plus the three counts, `action`, `dry_run` and `entity_ids` (changed or
unchanged, ready for the next step). A refusal does not fail the step unless
`fail_on_refused` is on; then the step fails after every entity was tried and the `failure`
port fires.

Changes are made as the service identity (`pipeline-node`), which holds `entities:read`,
`entities:transition`, `entities:delete` and `entities:restore`. It never holds
`entities:purge`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data. Entity ids arrive through the Entity IDs setting. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | What changed, what was already in the wanted state and what was refused. |
| `failure` |  | Emitted on a setup error, a limit breach, a denied call, or a refusal when fail_on_refused is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entity_ids` | Entity IDs | `array` | either |  | Entity ids. Empty acts on the run's entity subject. | The entities to act on. Leave empty to act on the run's entity subject. |
| `action` | Action | `select` | config | `archive` | Archive needs unattended identities on. Trash sets a purge date. | What to do. Archive is for identities; trash and restore are for any entity. There is no purge. |
| `reason` | Reason | `text` | config |  | Recorded in the entity's history on archive. | Recorded with an archive. Up to 500 characters. |
| `max_items` | Max Items | `number (integer)` | config |  | Fail when more items arrive. Can only go below the tenant limit. | Lowers the tenant limit for this step. It cannot raise it. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Read only. Report what would change and write nothing. | Read only. Report what would change without writing. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` | Fail the step after all entities were tried if any was refused. | Fail the step after every entity was tried if any was refused. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no entity is given (the default). Off: the step succeeds with zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Archives identities, trashes or restores entities, with a tenant item |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
