# Vector Search

`vector-search` · latest **1.0.0** · runs as `lambda`

Finds the nearest indexed items to a vector through a vector route.

> Finds the indexed segments and assets nearest to a vector through a vector route. Can drop low scores and the run's own asset.

Finds the indexed segments and assets nearest to a vector, through a vector route
(`POST /indexes/vector-routes/{alias}/query`). Use it for "more like this": wire in an
embedding from an upstream node and get back the closest matches, best score first.

**Route Alias** names the route, for example `video-visual-segment`, as `store-embeddings`
does. It is plain text because the route list is not readable by tenant users. The query
vector must come from the same model the route's index was built with; a vector of the wrong
width is refused by the route.

The route itself takes only the vector, a count and an optional list of assets. The node
adds two filters after the query:

- **Minimum Score** drops hits that score below it.
- **Leave Out This Asset** drops every hit on the run's subject asset. The node asks for one
  more hit than **Top K** so a single self hit does not shorten the list. When the subject
  matches on several segments, fewer than Top K hits can be left; the node never pads.

The output carries `hits` with the route's own fields and `items`, the same items list the
asset nodes take, so the matches can go straight into `get-asset` or a Map Items step.

An unknown route alias fails the step without a retry. A failing index service is retried.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data. The vector arrives through the Vector setting. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `matches` |  | The nearest hits, best first, after the node's own filters. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `routeAlias` | Route Alias | `text` | config |  | The route alias to query. The query vector must come from the route's model. | The vector route to query, for example video-visual-segment. |
| `vector` | Vector | `array` | wired |  | A list of numbers, wired from the node that made the embedding. | The query vector: a {{...}} reference to a list of numbers from an upstream node. |
| `top_k` | Top K | `number (integer)` | config | `10` | The most hits to return. Filters can leave fewer. | How many hits to return, 1 to 100. |
| `asset_ids` | Only These Assets | `array` | either |  | Up to 100 asset ids to search within. Empty searches all. | Search only within these assets, at most 100 ids. Empty searches every asset. |
| `min_score` | Minimum Score | `number` | config |  | Hits below this score are dropped after the query. | Drop hits that score below this. Empty keeps every hit. |
| `exclude_self` | Leave Out This Asset | `boolean` | config | `false` | Drops hits on the run's subject asset. Needs a subject asset. | Drop every hit on the run's own subject asset. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Finds the nearest indexed items to a vector through a vector route, with |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
