# Set Entity State

Archives identities, moves entities to the trash, or brings them back. It never purges:
there is no purge action, and the node never calls a purge route.

**Archive and the unattended gate.** On a deployment with `faces.unattended_identities=false`,
archive is refused per entity with 403 `UNATTENDED_IDENTITIES_OFF`. There is no way around it
from a pipeline: the route accepts a pipeline's evidence only while that flag is on. Trash and
restore are not gated.

**Trash.** Trash sets an automatic purge date (`purge_at`) on the entity and releases its key
art, best effort. Restore does not bring the key art back. Trashing an entity already in the
trash writes nothing and is reported `unchanged`.

## Actions

| `action` | What it does | Route |
|---|---|---|
| `archive` | An identity to archived: hidden from default lists, still readable | `POST /entities/{id}/archive` |
| `trash` | Any entity to the trash | `DELETE /entities/{id}` |
| `restore` | A trashed entity back | `POST /entities/{id}/restore` |

An archive cannot be undone by this node or any route today: `restore` brings back only a
trashed entity and answers `NOT_IN_TRASH` for an archived one, and there is no unarchive route.

Archive sends `authorization: {policyRef: "pipeline:set-entity-state", runId: <node run id>}`
as its evidence, as the identity nodes do, plus `reason` when set.

## Guards

- **Cap.** The step reads the tenant's `maxItemsPerStateChange` (1 to 500, default 100).
  `max_items` can only lower it. Over the cap the step fails before any call.
- **Empty pick.** With **Entity IDs** not set, the node acts on the run's entity subject. Set
  but empty acts on nothing. Nothing to act on fails the step unless `fail_when_empty` is off.
- **Read first.** Every entity is read first (`POST /entities/batch-get`). One already in the
  wanted state is `unchanged` and gets no write, so a second run changes nothing.
- **`dry_run`** reads only and reports what would change. It does not predict the gate.

## Outcomes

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

## Result

The `result` output holds `changed`, `unchanged` and `refused`, each entry with `entity_id`,
`code` and `reason`, plus the three counts, `action`, `dry_run` and `entity_ids` (changed or
unchanged, ready for the next step). A refusal does not fail the step unless
`fail_on_refused` is on; then the step fails after every entity was tried and the `failure`
port fires.

Changes are made as the service identity (`pipeline-node`), which holds `entities:read`,
`entities:transition`, `entities:delete` and `entities:restore`. It never holds
`entities:purge`.
