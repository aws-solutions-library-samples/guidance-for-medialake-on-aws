# Retrieve Offline Media

`retrieve-offline-media` · latest **1.0.0** · runs as `task_token`

Brings one offline file back and waits until it reads.

> Makes an offline representation (Glacier, Deep Archive, Intelligent-Tiering archive) readable before the next step: passes through when readable, else retrieves and pauses the run.

Puts offline media within reach of the next step. A processing node that resolves a file a
lifecycle rule moved to Glacier or Deep Archive fails fast with `SubjectArchivedError`; placed
in front of it, this node reads the representation's storage facts, **passes straight through
when the bytes are readable** (online, nearline, or a retrieved copy that has not expired), and
otherwise **asks for a retrieval and pauses the run** until the asset service announces that
the bytes are readable.

The representation is picked by the four shared settings: `items` (empty reads the previous
step's output), `scope`, `purposes` and `representation_ids` (exact ids, win over `purposes`).
The default is scope `representations` with the source file (`source/original`, built into the
node, not a setting). A `purposes` you set beats an item's own file; an item's file beats the
built-in default.
**Exactly one representation must resolve.** More than one (scope `asset` on an asset with
proxies, several ids, several items) fails the step without a retry; put the node behind Map
Items to run it once per representation. Nothing picked fails too: there is no fallback to
another file. `retrieval_tier` picks
the speed (`Standard` by default; `Expedited` is not offered for Deep Archive and falls back to
`Standard` when S3 refuses it for capacity) and `days` how long the copy stays readable
(1-30; ignored for Intelligent-Tiering, where the object returns to Frequent Access for good).
The step waits up to `timeout_minutes`, or the documented high end of the wait for the chosen
speed and class plus an hour.

The node acts as the service identity, not on behalf of a user: a scheduled run has nobody
who clicked. `assets:restore` is in the `pipeline-node` service ceiling for this purpose.

Output (`readable` handle): `asset_id`, `representation_id`, `readable`, `waited` (false on a
pass-through), `request_id`, `storage_class`, `storage_tier`, `restore_expiry`.

Related nodes: [Set Storage Tier](../set-storage-tier/README.md) and
[Request Download](../request-download/README.md). To mark an asset active, archived or trashed,
see [Set Asset State](../set-asset-state/README.md): asset state and storage tier are two
different things.

### No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds with `readable` false and empty ids and nothing is changed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `subject` |  | The upstream payload naming the asset (and optionally the representation) whose bytes the next step needs. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `readable` |  | The representation, readable: either it already was, or the retrieval the node waited for completed. |
| `failure` |  | Emitted when the retrieval is refused, fails in storage or does not complete within the timeout. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `scope` | Act On | `select` | config | `representations` | Act on whole assets or on picked representations. | Act on whole assets or on picked representations. |
| `purposes` | Purposes | `representation_type` | config |  | Keep representations with one of these purposes. | Keep representations with one of these purposes. |
| `representation_ids` | Representation IDs | `array` | either |  | Exact representation ids. Wins over purposes. | Exact representation ids. Wins over purposes. |
| `retrieval_tier` | Retrieval Speed | `select` | config | `Standard` |  | How fast S3 should bring the bytes back. Expedited is not offered for Deep Archive; when S3 refuses it for capacity the retrieval goes on as Standard. |
| `days` | Keep Readable For (days) | `number` | config | `7` |  | How long the retrieved copy stays readable (1-30). Ignored for Intelligent-Tiering, where the object returns to Frequent Access permanently. |
| `timeout_minutes` | Timeout (minutes) | `number` | config |  |  | How long to wait for the retrieval before the step fails. Leave empty for the high end of the documented wait for the chosen speed and class, plus an hour. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Makes an offline representation (Glacier, Deep Archive, Intelligent-Tiering |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
