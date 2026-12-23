# Add Asset Comment

Posts a comment on the run's assets as the pipeline. "Flag every file the QC step rejected"
or "leave a note on the proxy we just made" becomes a step instead of a manual task.

The node calls `POST /assets/{id}/comments` **as the `pipeline-node` service identity**.
The author is shown as `Pipeline: <pipeline name>` (cut to 120 characters), so people can
tell a pipeline's note from a person's.

## What gets a comment

`items`, `scope`, `purposes` and `representation_ids` pick the targets, the same way on every
asset node. Empty `items` reads the previous step's output: a batch's `produced` list, a
`representations[]` output, or the run's own asset.

- `scope: asset` (the default): one comment per asset.
- `scope: representations`: one comment per picked representation. Comments live on assets,
  so each one lands on the representation's asset. Two picked representations of one asset
  give two comments on that asset.

`body` may use `{{representation.purpose}}` and `{{representation.id}}`; the node fills them
per representation (both are empty for a whole-asset comment). These two are filled by the
node itself, not by the pipeline's reference resolver.

## Segment, mentions, reply

- `segment`: `{"start": 12.5, "end": 20}` in seconds comments on that time range of each
  asset. A wired ref (`{"ref": {...}}` or the ref itself) must name the same asset; a ref on
  another asset fails the step before anything is posted.
- `mentions`: `[{"kind": "user" | "team", "id": "..."}]`, at most 50. Mentioned people are
  told through their notification preferences.
- `reply_to`: a comment id on the same asset. The new comment is posted as its reply.

## Retries

Each comment carries an `idempotencyKey` built from the execution, the step, the asset and
the representation. A retried or redriven step gets the first comment back and writes no
second one. A new run of the pipeline posts new comments.

Every subject and body is checked before the first post, so a bad segment or an over-long
body fails the step with nothing written. A 403 (the service refused the pipeline identity)
fails the step and is not retried.

## No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds with empty `comments` and `items` and nothing is changed.

## Limit

The step reads the tenant's `maxItemsPerStateChange` and counts comments (one per asset, or per picked representation). `max_items` can only lower it. Over the limit the step fails before the first post and posts nothing, so a search of 1000 assets cannot post 1000 comments.
