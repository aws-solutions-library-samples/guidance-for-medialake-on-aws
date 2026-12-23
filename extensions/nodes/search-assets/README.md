# Search Assets

Runs a Media Lake search inside a pipeline and hands the hits to the next step. It calls the
same route the search page uses (`POST /search`), as the pipeline's service identity.

Set the search text, a search profile, filters, a sort and a `limit`. The route answers 100 hits
at most per page, so the node reads pages by cursor until it has `limit` hits (up to 1000) or the
search has no more.

Only assets come back unless `include_moments` is on. Moments are the time spans the search
page shows; each one is its own item and carries a `ref` with `segment_id`, `start_ms` and
`end_ms`. The node never turns merging off, so moments arrive merged as on the search page.

`filters` takes the route's own object: `values`, `ranges`, `presence`, `entities` and
`collectionId`. Any other key is refused by the search service and fails the step. A bad filter
is not retried.

`purposes` is a filter the node applies after the search: a hit stays only when one of its
files has one of those purposes. Each kept item lists the matching purposes, so a later step
with `scope: representations` acts on exactly those files. With no `purposes` filter an item
lists no purposes (`purposes` is empty): the later step's own `scope`, `purposes` and
`representation_ids` settings decide which files it acts on. `limit` counts hits read from the
search, before this filter.

## Output

`results` carries:

| Field | Meaning |
|---|---|
| `items` | One entry per hit: `asset_id`, `kind` (`asset` or `moment`), `score`, `name`, `asset_type`, `purposes`, and `ref` for a moment. Same form the other asset nodes read. Over 128 KB the step fails and says to lower `limit`. |
| `count_assets`, `count_moments` | How many of each the items hold. |
| `truncated` | True when the search had more hits than `limit` allowed. |
| `partial` | True when the search service reported that a search channel did not answer. |

With `fail_when_empty` on, a search with no hits fails the step. Off, it continues with an
empty list.

## Errors

A refused request (a bad filter, a missing permission) is not retried. A 5xx or timeout is
retried. When no search profile is available at all, the step fails at once, because waiting
does not publish one.
