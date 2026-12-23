# Vector Search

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
