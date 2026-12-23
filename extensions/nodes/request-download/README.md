# Request Download

Asks the downloads service, **on behalf of the user who started the run**, for a download of
the assets and representations the run names. One file downloads on its own; several are
zipped. Either way a download job appears on the user's Activity panel and in their
notifications; the link is minted when they click it, never stored.

Built for the batch pattern: a `batch-settled-trigger` run carries `params.batch.produced`
(everything the batch's runs registered), and this node hands that list to `POST /downloads`.
It works equally after a single `register-renditions` step, with `items` wired to its
`representations`.

## Which files

The four shared settings pick the files: `items` (empty reads the previous step's output),
`scope` (`asset` or `representations`), `purposes` and `representation_ids` (exact ids, win
over `purposes`). The default is scope `representations` with the source file (`source/original`,
built into the node, not a setting). A `purposes` you set beats an item's own file; an item's
file beats the built-in default.
The downloads route resolves one file per item, so the node always sends explicit
representation ids: scope `asset` expands to every file of the asset, proxies included. An
item's `version_id` travels with its own `representation_id`. An item that names a
representation downloads that file unless `purposes` is set; with `purposes` set, it downloads
what `purposes` pick (keeping the item's version when the pick is the item's own file). The
shipped `batch-download-pipeline` sets no `purposes`, so each produced entry downloads its own
file at its produced version. Scope `representations` that
matches nothing fails the step; it is never read as "all". A batch that produced nothing
returns `mode: none` when `fail_when_empty` is off.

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

Related nodes: [Set Storage Tier](../set-storage-tier/README.md) and
[Retrieve Offline Media](../retrieve-offline-media/README.md). To mark an asset active, archived or trashed,
see [Set Asset State](../set-asset-state/README.md): asset state and storage tier are two
different things.
