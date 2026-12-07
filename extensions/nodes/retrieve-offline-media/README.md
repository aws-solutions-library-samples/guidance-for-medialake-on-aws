# Retrieve Offline Media

Puts offline media within reach of the next step. A processing node that resolves a file a
lifecycle rule moved to Glacier or Deep Archive fails fast with `SubjectArchivedError`; placed
in front of it, this node reads the representation's storage facts, **passes straight through
when the bytes are readable** (online, nearline, or a retrieved copy that has not expired), and
otherwise **asks for a retrieval and pauses the run** until the asset service announces that
the bytes are readable.

The representation is the one named by the `representation_id` parameter, else the upstream
payload's `representationId`, else the asset's source representation. `retrieval_tier` picks
the speed (`Standard` by default; `Expedited` is not offered for Deep Archive and falls back to
`Standard` when S3 refuses it for capacity) and `days` how long the copy stays readable
(1-30; ignored for Intelligent-Tiering, where the object returns to Frequent Access for good).
The step waits up to `timeout_minutes`, or the documented high end of the wait for the chosen
speed and class plus an hour.

The node acts as the service identity, not on behalf of a user: a scheduled run has nobody
who clicked. `assets:restore` is in the `pipeline-node` service ceiling for this purpose.

Output (`readable` handle): `asset_id`, `representation_id`, `readable`, `waited` (false on a
pass-through), `request_id`, `storage_class`, `storage_tier`, `restore_expiry`.
