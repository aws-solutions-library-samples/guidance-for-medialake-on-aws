# Request Download

`request-download` · latest **1.0.0** · runs as `lambda`

> Requests a download of the run's assets or representations on behalf of the user who started the run: one file direct, several zipped, shown on their Activity panel.

Asks the downloads service, **on behalf of the user who started the run**, for a download of
the assets and representations the run names. One file downloads on its own; several are
zipped. Either way a download job appears on the user's Activity panel and in their
notifications; the link is minted when they click it, never stored.

Built for the batch pattern: a `batch-settled-trigger` run carries `params.batch.produced`
(everything the batch's runs registered), and this node hands that list — filtered to the
purposes you choose, `proxy/reframe` by default — to `POST /downloads`. It works equally
after a single `register-renditions` step, with `items` wired to its `representations`.

The run must come from a settled batch: the node acts as the batch's creator
(`origin.triggeredBy`) and asserts exactly the permission scopes the batch recorded for them
(`params.batch.permissions_snapshot`) through the signature-covered on-behalf-of headers. The
authorizer trusts asserted scopes within the pipeline-node service ceiling, so the node never
adds a scope of its own and never lets a pipeline author choose the actor: a run with no
initiator or no snapshot (a direct manual Run, a schedule, a bare domain event) fails here
with a clear message rather than downloading as nobody or as more than the user. The run-group
API already refuses to start a batch whose downstream needs a scope its creator does not hold.

Archived items are not restored automatically: the service answers `restore_required` and
the node reports it (`mode: restore_required`) so the user can confirm from Activity.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | A batch-settled-trigger output (params.batch.produced) or a representations[] output naming the assets/representations to download. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `download` |  | The download job the service created for the user, or the restore decision it asked for. |
| `failure` |  | Emitted when the request is refused or fails |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  |  | What to download: a {{...}} reference to a batch's produced list ({{nodes.<batch trigger>.output.params.batch.produced}}) or a representations[] output. Leave empty to read params.batch.produced (then representations) from the upstream payload. |
| `purposes` | Purposes | `multiselect` | config | `["proxy/reframe"]` |  | Keep only items carrying one of these purposes (entries without purposes are kept). Default: the reframed social renditions. |
| `archive_name` | Archive Name | `text` | config | `social-renditions-{batch_id}` |  | Name of the zip (and of the Activity entry). Placeholders: {batch_id}, {pipeline_name}, {count}, {asset_id}. |
| `quality` | Quality | `select` | config | `viewing` |  | For items that name only an asset: the viewing copy or the original. |
| `include_metadata` | Include Metadata Sidecars | `boolean` | config | `false` |  | Add one JSON metadata file per asset to the zip. |
| `always_job` | Always Create a Job | `boolean` | config | `true` |  | Create a job row even for a single file, so the download appears on the user's Activity panel. Off returns presigned URLs in the run output instead, which expire. |
| `fail_when_empty` | Fail When Nothing Matches | `boolean` | config | `true` |  | Fail the step when no item matches the purposes (the default); off returns mode 'none'. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Requests a download of the run's assets or representations on behalf of the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
