# Set Asset State

`set-asset-state` · latest **1.0.0** · runs as `lambda`

Archives, trashes or restores assets, or removes representations.

> Archives, unarchives, trashes or restores assets, or removes picked representations for good. Limited by a tenant cap, with a dry run and per-item results.

Archives, unarchives, trashes or restores assets, or removes picked representations for
good. It runs unattended, so the guards come before the features.

### State is not storage tier

| Thing | Values | Node |
|---|---|---|
| Asset state | active, archived, trashed | this node |
| Storage tier | online, nearline, offline | [Set Storage Tier](../set-storage-tier/README.md) |
| Bring offline files back | wait until readable | [Retrieve Offline Media](../retrieve-offline-media/README.md) |

Archived means read-only and hidden from default lists; the files stay readable. Trashed
means soft-deleted and restorable. Moving bytes between tiers is a different node.

### Actions

| `action` | `scope` | What it does |
|---|---|---|
| `archive` | `asset` | Active to archived. |
| `unarchive` | `asset` | Archived to active. |
| `trash` | `asset` | Active or archived to trashed (bulk, 500 per call). |
| `restore` | `asset` | Trashed back to where it was trashed from. |
| `remove` | `representations` | Deletes the picked representations for good. Their files are deleted shortly after the step, not during it. |

Any other pairing is a setup error: the step fails, is not retried, and nothing changes.
The node never removes `source/original`, even if asked.
`remove` is refused on an asset that is trashed, being purged, archived or on hold.
Unarchive it first.

### Guards

- **Cap.** The step reads the tenant's `maxItemsPerStateChange` (1 to 500, default 100).
  `max_items` can only lower it. Assets are counted for the asset actions and
  representations for `remove`. Over the cap the step fails before any write.
- **Upstream list.** With `items` not given, a `params.batch.produced` that is present decides alone (a non-empty list is the answer, any other form is nothing to act on); an upstream `items` that is present, even empty, never falls back to the run's own asset.
- **Empty pick.** Nothing picked fails the step unless `fail_when_empty` is off. It is never read as "all".
- **Same input, same result.** Each asset is read first. One already in the wanted state is
  `unchanged` and gets no write, so a second run changes nothing. A `remove` answered 404
  means the representation is already gone: `unchanged`.
- **Stale revision.** The node re-reads and retries up to three times, then reports the
  item as refused with `REVISION_CONFLICT`.
- **Holds and wrong states.** An asset under a hold, or in a state that cannot take the
  action, is refused with the service's code and state. It is reported, not retried.
- **`dry_run`** reads only and reports what would change. It does not predict holds.

### Result

The `result` output holds `changed`, `unchanged` and `refused`, each entry with `asset_id`,
`representation_id` when it applies, `code` and `reason`, plus the three counts and `items`
(the assets changed or unchanged, ready for the next step). A refusal does not fail the
step unless `fail_on_refused` is on; then the step fails after every item was tried and
the `failure` port fires.

Changes are made as the service identity (`pipeline-node`), which holds `assets:update`,
`assets:delete` and `assets.representations:remove`.

### No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds with an empty `items`, zero counts and nothing is changed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | Assets or representations to act on, from an upstream list or the run's own asset. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | What changed, what was already in the wanted state and what was refused. |
| `failure` |  | Emitted on a setup error, a limit breach, or a refusal when fail_on_refused is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `scope` | Act On | `select` | config | `asset` | Act on whole assets or on picked representations. | Act on whole assets or on picked representations. |
| `purposes` | Purposes | `representation_type` | config |  | Keep representations with one of these purposes. | Keep representations with one of these purposes. |
| `representation_ids` | Representation IDs | `array` | either |  | Exact representation ids. Wins over purposes. | Exact representation ids. Wins over purposes. |
| `action` | Action | `select` | config | `archive` | Remove is for good. Needs picked files. Refused if trashed, archived or held. | What to do. Remove deletes picked representations for good and needs scope representations. |
| `reason` | Reason | `text` | config |  | Recorded with the change in the asset history. | Recorded with the change. Up to 500 characters. |
| `max_items` | Max Items | `number (integer)` | config |  | Fail when more items arrive. Can only go below the tenant limit. | Lowers the tenant limit for this step. It cannot raise it. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Read only. Report what would change and write nothing. | Read only. Report what would change without writing. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` | Fail the step after all items were tried if any was refused. | Fail the step after every item was tried if any was refused. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Archives, unarchives, trashes or restores assets, or removes picked |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
