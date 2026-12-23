# Search Assets

`search-assets` · latest **1.0.0** · runs as `lambda`

Runs a Media Lake search and passes the hits to the next step.

> Runs a Media Lake search with a profile, filters and sort, pages through the hits up to a limit, and hands them on as items the next step can read.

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

### Output

`results` carries:

| Field | Meaning |
|---|---|
| `items` | One entry per hit: `asset_id`, `kind` (`asset` or `moment`), `score`, `name`, `asset_type`, `purposes`, and `ref` for a moment. Same form the other asset nodes read. Over 128 KB the step fails and says to lower `limit`. |
| `count_assets`, `count_moments` | How many of each the items hold. |
| `truncated` | True when the search had more hits than `limit` allowed. |
| `partial` | True when the search service reported that a search channel did not answer. |

With `fail_when_empty` on, a search with no hits fails the step. Off, it continues with an
empty list.

### Errors

A refused request (a bad filter, a missing permission) is not retried. A 5xx or timeout is
retried. When no search profile is available at all, the step fails at once, because waiting
does not publish one.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Any upstream output. The search reads its settings, not this payload. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `results` |  | The hits as items, with counts and flags for a cut or partial result. |
| `failure` |  | Emitted when the search is refused, has no profile, or finds nothing with Fail When Nothing Found on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `query` | Search Text | `text` | config | `` | The search text. Leave empty to list by filters and sort only. | What to look for, in the profile's query syntax. Empty returns everything the filters allow, newest first by the sort. |
| `profile` | Search Profile | `select` | config |  | Which search profile runs the search. Empty uses the tenant default. | The search profile that decides what is searched and how. Empty uses the tenant default. |
| `filters` | Filters | `json` | either |  | Facet values, ranges, presence, entities or a collection id. Other keys fail. | The route's filters object: values, ranges, presence, entities and collectionId. Any other key is refused by the search service. |
| `semantic` | Semantic Search | `select` | config | `profile` | Force meaning-based matching on or off, or follow the profile. | Whether meaning-based matching runs. Profile default leaves the choice to the search profile. |
| `include_moments` | Include Moments | `boolean` | config | `false` | Off returns assets only. On adds moments, each with its time range. | Also return moments (a time span inside an asset). Off returns whole assets only. |
| `sort` | Sort By | `text` | config | `relevance` | A sortable field id, or relevance for best match first. | A sortable field id from the profile, or relevance. |
| `order` | Order | `select` | config | `desc` | Sort direction for a field sort. | Sort direction. Ignored when sorting by relevance. |
| `limit` | Limit | `number (integer)` | config | `50` | Most hits to return, 1 to 1000. Read 100 at a time. | Most hits to read. The node pages the search 100 at a time until it has this many. |
| `purposes` | Purposes | `multiselect` | config |  | Keep hits with a file of these purposes. Unset keeps all. | Keep only hits that have a representation with one of these purposes. Not set keeps every hit; set but empty keeps none. |
| `fail_when_empty` | Fail When Nothing Found | `boolean` | config | `false` | Fail the step when there are no hits. Off continues with an empty list. | Fail the step when no hit remains. By default an empty result continues with an empty list. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Runs a Media Lake search with a profile, filters and sort, pages through |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
