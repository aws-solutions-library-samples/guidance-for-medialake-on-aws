# Request Download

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
