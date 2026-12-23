# Add Asset Comment

`add-asset-comment` · latest **1.0.0** · runs as `lambda`

Posts a comment on each asset or picked representation as the pipeline.

> Posts a comment on the run's assets, or one per picked representation, as the pipeline. The author shows as Pipeline: <name>, and a retried step posts no second comment.

Posts a comment on the run's assets as the pipeline. "Flag every file the QC step rejected"
or "leave a note on the proxy we just made" becomes a step instead of a manual task.

The node calls `POST /assets/{id}/comments` **as the `pipeline-node` service identity**.
The author is shown as `Pipeline: <pipeline name>` (cut to 120 characters), so people can
tell a pipeline's note from a person's.

### What gets a comment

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

### Segment, mentions, reply

- `segment`: `{"start": 12.5, "end": 20}` in seconds comments on that time range of each
  asset. A wired ref (`{"ref": {...}}` or the ref itself) must name the same asset; a ref on
  another asset fails the step before anything is posted.
- `mentions`: `[{"kind": "user" | "team", "id": "..."}]`, at most 50. Mentioned people are
  told through their notification preferences.
- `reply_to`: a comment id on the same asset. The new comment is posted as its reply.

### Retries

Each comment carries an `idempotencyKey` built from the execution, the step, the asset and
the representation. A retried or redriven step gets the first comment back and writes no
second one. A new run of the pipeline posts new comments.

Every subject and body is checked before the first post, so a bad segment or an over-long
body fails the step with nothing written. A 403 (the service refused the pipeline identity)
fails the step and is not retried.

### No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds with empty `comments` and `items` and nothing is changed.

### Limit

The step reads the tenant's `maxItemsPerStateChange` and counts comments (one per asset, or per picked representation). `max_items` can only lower it. Over the limit the step fails before the first post and posts nothing, so a search of 1000 assets cannot post 1000 comments.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | An upstream output naming assets or representations: produced, representations[] or a trigger payload. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `comment` |  | The comments posted, one per asset or picked representation, and the items acted on. |
| `failure` |  | Emitted when a comment is refused or denied, or the settings name nothing to comment on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `scope` | Act On | `select` | config | `asset` | Act on whole assets or on picked representations. | Act on whole assets or on picked representations. |
| `purposes` | Purposes | `representation_type` | config |  | Keep representations with one of these purposes. | Keep representations with one of these purposes. |
| `representation_ids` | Representation IDs | `array` | either |  | Exact representation ids. Wins over purposes. | Exact representation ids. Wins over purposes. |
| `body` | Comment | `textarea` | config |  | The comment text. May use {{representation.purpose}} and {{representation.id}}. | The comment text, 1 to 10000 characters. {{representation.purpose}} and {{representation.id}} are filled per representation. |
| `segment` | Segment | `json` | either |  | Part of the asset: start and end in seconds, or a wired ref. Empty: whole asset. | Comment on part of the asset: {start, end} in seconds, or a wired ref to a segment of the asset. |
| `mentions` | Mentions | `json` | either |  | People and teams to mention: a list of {kind: user or team, id}. | People and teams to mention, at most 50: a list of {kind: user \| team, id}. |
| `reply_to` | Reply To | `text` | either |  | A comment id to reply to. Empty posts a new thread. | A comment id on the same asset; the new comment is posted as its reply. |
| `max_items` | Max Items | `number (integer)` | config |  | Fail when more items arrive. Can only go below the tenant limit. | Lowers the tenant limit for this step. It cannot raise it. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Posts a comment on the run's assets, or one per picked representation, as the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
