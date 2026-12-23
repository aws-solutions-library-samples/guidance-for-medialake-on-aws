# Set Share Link

`set-share-link` · latest **1.0.0** · runs as `lambda`

Creates, reuses or revokes share links on assets as the pipeline.

> Creates a share link on each asset, or reuses this pipeline's live one, or revokes links. Off until the tenant switch is on; expiry required and capped. No route serves a link yet.

Makes a share link on the run's assets, reuses the pipeline's own live link, or revokes
links. The node calls `GET`, `POST` and `DELETE /assets/{id}/share-links` **as the
`pipeline-node` service identity**.

**No route serves a link yet.** A link made here is a record on the asset. Opening it
gives nothing until a route that serves links exists.

**Off by default.** The tenant switch `pipelines.shareLinksEnabled` is `false` until an
admin turns it on with `PATCH /tenants/{id}/settings` (`pipelineShareLinksEnabled: true`).
While it is off, `create` fails the step with `SHARE_LINKS_DISABLED` before any asset call,
dry run included. `revoke` always runs, because it only takes access away.

The switch and the expiry cap bind this node only. The route itself does not read them.

### What gets a link

`items`, `scope`, `purposes` and `representation_ids` pick the targets, the same way on every
asset node. Empty `items` reads the previous step's output. A link is on an asset, so a
picked representation acts on its asset, and each asset is acted on once.

### Create

- `expires_in_hours` is required: a whole number from 1 to the tenant's
  `pipelines.maxShareLinkHours` (168 by default). Over it fails the step with
  `SHARE_LINK_HOURS_OVER_CAP` and nothing is made.
- `allow_download` is off by default. There is no password setting; a `password` fails the
  step.
- `segment` shares part of the asset: `{"start": 12.5, "end": 20}` in seconds, or a wired
  ref to a segment of the same asset.

Reuse comes first. The node lists the asset's links and takes **this pipeline's own** live
link with the same subject and `allow_download`, when at least `reuse_if_hours_left` hours are
left (default 24, or half of `expires_in_hours` when that is less; it must be below
`expires_in_hours`; 0 takes any live one). A link with more time left than the tenant's
current `maxShareLinkHours` is not reused, so a lowered cap takes effect. The list shows
expired links as active, so the node checks `expiresAt` itself. With
several, it takes the one with the most time left. A person's link, another pipeline's link
and a link with no expiry are never reused.

Otherwise it makes a new link with `pipelineId` and an `idempotencyKey` built from the
execution, the step, the Map iteration and the asset. A retried step gets its first link
back (`reused: true`). If that first link was revoked or has expired since, the asset is
`refused` with `REPLAYED_LINK_INACTIVE` or `REPLAYED_LINK_EXPIRED`, not reported as reused.

With the default window, a 24-hour link is reused by any run in its first 12 hours, and a
one-hour link in its first half hour.

### Revoke

- `link_id` set: revokes that link on each asset where it is live, only when this pipeline
  made it. A person's or another pipeline's link is `refused` with `NOT_OWN_LINK`.
- `link_id` empty: revokes every live link **this pipeline** made on each asset.

A link already revoked or gone is `unchanged`, and no call is made for it.

### Results

Port `result`:

| Field | What |
|---|---|
| `links[]` | `link_id`, `asset_id`, `expires_at` (epoch seconds), `allow_download`, `reused`. One per asset on create |
| `changed[]` | `CREATED`, `REVOKED`; on a dry run `WOULD_CREATE`, `WOULD_REVOKE` |
| `unchanged[]` | `REUSED`, `UNCHANGED` (already revoked, gone, or no own link) |
| `refused[]` | the service's code (for example an asset that is not active), `REPLAYED_LINK_INACTIVE`, `REPLAYED_LINK_EXPIRED`, `NOT_OWN_LINK` |
| counts, `action`, `dry_run`, `items` | as on `set-asset-state` |

Each entry has `asset_id`, `link_id` when there is one, `code` and `reason`.
`fail_on_refused` fails the step after every asset was tried. A 403 (the service refused the
pipeline identity), a throttle or a 5xx fails the step as usual.

### Dry run

`dry_run` reads the settings and the links, and writes nothing. It reports what it would
create or revoke, and which links it would reuse.

### Limit

The step reads the tenant's `maxItemsPerStateChange` and counts assets. `max_items` can only
lower it. Over the limit the step fails before any asset call.

### No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds
with empty results and nothing is changed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | Assets to act on, from an upstream list or the run's own asset. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | The links made or reused, and what changed, was unchanged or was refused. |
| `failure` |  | Emitted on a setup error, the switch off, an expiry over the cap, a limit breach, or a refusal when fail_on_refused is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `scope` | Act On | `select` | config | `asset` | Act on whole assets or on picked representations. | Act on whole assets or on picked representations. |
| `purposes` | Purposes | `representation_type` | config |  | Keep representations with one of these purposes. | Keep representations with one of these purposes. |
| `representation_ids` | Representation IDs | `array` | either |  | Exact representation ids. Wins over purposes. | Exact representation ids. Wins over purposes. |
| `action` | Action | `select` | config | `create` | Create needs the tenant switch on. Revoke always runs. | Create a link (or reuse this pipeline's live one), or revoke links. |
| `expires_in_hours` | Expires In (Hours) | `number (integer)` | config |  | Required for create. Over the tenant limit fails the step. | How long a new link lives. Required for create; at most the tenant's pipelines.maxShareLinkHours (168 by default). |
| `reuse_if_hours_left` | Reuse If Hours Left | `number` | config |  | 0 reuses any live link of this pipeline. Default 24 or half the expiry. | Reuse this pipeline's live link for the asset when at least this many hours are left. Default 24, or half the expiry when less; below expires_in_hours. |
| `allow_download` | Allow Download | `boolean` | config | `false` | Off by default. A link is reused only with the same setting. | Let the link download the file. Off by default. |
| `segment` | Segment | `json` | either |  | Part of the asset: start and end in seconds, or a wired ref. Empty: whole asset. | Share part of the asset: {start, end} in seconds, or a wired ref to a segment of the asset. Create only. |
| `link_id` | Link ID | `text` | either |  | Empty: revoke this pipeline's own links. | Revoke this link if this pipeline made it. Empty revokes every live link this pipeline made on each asset. |
| `max_items` | Max Items | `number (integer)` | config |  | Fail when more items arrive. Can only go below the tenant limit. | Lowers the tenant limit for this step. It cannot raise it. |
| `dry_run` | Preview Only | `boolean` | config | `false` | Read only. Report what would change and write nothing. | Read only. Report what would change without writing. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` | Fail the step after all items were tried if any was refused. | Fail the step after every item was tried if any was refused. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-22 | feature | Initial release. Creates a share link on the run's assets as the pipeline, reuses the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
