# Place Asset Hold

`place-asset-hold` · latest **1.0.0** · runs as `lambda`

Places a retention or investigation hold on assets.

> Places a retention or investigation hold. Only a person can release it. A re-run adds no second hold. Tenant cap, dry run.

Places a `retention` or `investigation` hold on assets. A held asset is never purged and its
representations cannot be removed until a person releases the hold. A hold does not stop
archive or trash: a held asset can still be archived or moved to the trash, and stays there
unpurged.

### A pipeline can place a hold, never release one

The release route refuses a pipeline caller (403 `HOLD_RELEASE_HUMAN_ONLY`). Someone must
release each hold in the app. Only `retention` and `investigation` are offered; `legal` and
`compliance` stay a person's call.

A released hold does not stay released for the pipeline. The asset is no longer held, so the
next run of that pipeline places the same hold again. Remove the step, or stop the asset
reaching it, to keep it released.

### Settings

| Setting | Meaning |
|---|---|
| `kind` | `retention` or `investigation`. Required. |
| `reason` | Why. Required, 1 to 1024 characters. |
| `max_items` | Lowers the tenant limit `maxItemsPerStateChange` for this step. It cannot raise it. |
| `dry_run` | Reads only and reports what would change. |
| `fail_on_refused` | Fail the step after every asset was tried if any was refused. |
| `fail_when_empty` | Default on: no assets fails the step. Off: success with nothing held. |

There is no `reference` setting. The node sets it to the run's page in the app,
`/workflows/executions?executionId=<run id>`, so the person who sees the hold can open the run.

### Re-runs do not stack holds

The hold id is always a hash of the pipeline id, the kind and the asset id; there is no
setting for it. It does not contain the run id. The same pipeline holding the same asset with the same kind twice is one
hold: the second run reads the asset's holds, finds it and reports the asset `unchanged`
without a write. The first run's link stays on the hold. A second pipeline, or the other
kind, makes its own hold.

### Guards

- **Cap.** Over the limit fails the step before any call.
- **Slots for people.** An asset may carry 20 holds. A pipeline fills at most 15: an asset
  that already has 15 or more is `refused` `HOLD_SLOTS_RESERVED` with no call, so a person
  can still place a legal or compliance hold.
- **Stale revision.** The node reads the asset's revision with its holds and sends it. The
  asset client re-reads and retries once on a conflict. A conflict that still stands is
  reported as `refused` `REVISION_CONFLICT`.
- **Wrong state.** An asset the service refuses (for example a purging one) is `refused`
  with the service's code and state.

### Result

`result` holds `changed`, `unchanged` and `refused` (each entry has `asset_id`, `code`,
`reason`; held ones also `hold_id` and `kind`), the three counts, `holds` (`asset_id`,
`hold_id`, `kind`), `kind`, `reference`, `dry_run` and `items` (assets held or already held,
for the next step). A refusal fails the step only with `fail_on_refused`; then the `failure`
port fires.

Holds are placed as the service identity (`pipeline-node`), which holds `assets:hold`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | Assets to hold, from an upstream list or the run's own asset. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | What changed, what was already so and what was refused. |
| `failure` |  | Emitted on a setup error, a limit breach, or a refusal when fail_on_refused is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `kind` | Hold Kind | `select` | config |  | Retention or investigation. Only a person can release a hold. | Why the asset is held. Legal and compliance holds stay a person's call. |
| `reason` | Reason | `text` | config |  | Shown to the person who releases the hold. | Why the hold is placed. 1 to 1024 characters. |
| `max_items` | Max Items | `number (integer)` | config |  | Fail when more items arrive. Can only go below the tenant limit. | Lowers the tenant limit for this step. It cannot raise it. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Read only. Report what would change and write nothing. | Read only. Report what would change without writing. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` | Fail the step after all items were tried if any was refused. | Fail the step after every item was tried if any was refused. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Places retention or investigation holds on assets, with a tenant item cap, a dry run, a stable hold id and per-item results. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
