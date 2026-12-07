# Entity Graph Neighborhood contract

The graph-neighborhood payload JSON Schema (`graph.schema.json`, draft 2020-12)
— the one cross-codebase shape for the `data` body of
`GET /v1/entities/{id}/graph`.

## Owner

The **entities domain**. The route
(`backend/src/entities/api/routes/get_entity_graph.py`) validates the request
surface, runs ONE Neptune openCypher traversal through
`infra/graph_gateway.py`, and shapes the result with
`backend/src/entities/domain/graph_contract.py`.

## Consumers

| Consumer | Path | Uses it for |
|---|---|---|
| Graph Modal | `frontend/src/features/entities/view-renderer/` | the visual graph — focus/neighbour sizing, per-type identity, dashed time-anchored edges, per-node `+N` truncation chips, footer cap indicator |
| Accessible list rendering | same feature | the same neighborhood as a navigable table — **no refetch** on toggle, which is why one shape carries both |

## Rules (differ from `contracts/events/`)

This is a **read-payload contract**, not an event contract, so the
open-content rule of the events library does NOT apply here:

1. The shape is **closed** (`additionalProperties: false`) throughout. There
   is no property-bag passthrough anywhere on this contract — see rule 4.
2. Everything is **camelCase** on the wire.
3. The payload is **per-principal** (tenant-filtered): it must **never be
   shared-cached** (`Cache-Control: private`, no ETag). Permission filtering is
   at **tenant granularity** today, identically to the list and section reads —
   the caller's `entities:read` spans the tenant and no per-entity ACLs exist in
   the platform. If per-entity ACLs ever land, the filter tightens without a
   shape change. The graph and the list therefore apply identical filtering.
4. **Every id is a DOMAIN id.** The gateway's node id is the Neptune-INTERNAL
   vertex id and the domain id lives inside its property bag, with edges
   referencing internal ids. This contract remaps both, so a consumer can
   navigate straight from it, and Neptune internals never reach the wire.
   Dropping the property bag is also what makes rule 3 enforceable: a node that
   did not survive filtering leaks neither its existence nor its title, because
   there is nothing left to leak through. (An earlier version of the route
   forwarded `properties` verbatim, `tenantId` included.)
5. **Referential integrity is guaranteed.** An edge appears only when BOTH
   endpoints are present in `nodes`. Pruning runs after tenant filtering *and*
   again after the node cap, because both remove nodes.
6. **Truncation is never silent.** `truncation.nodes.{loaded,total,cap,truncated}`
   plus each node's `undisplayedEdgeCount` give the client the whole arithmetic
   without a second read. `total` is knowable because the cap is applied after
   parsing rather than as a query `LIMIT` — a `LIMIT` would make `total`
   unknowable, and an unknowable total cannot report truncation honestly.
7. **Tombstones are retained**, matching the section reads: a soft-deleted
   node renders as a tombstone, never as a live link and never as a silent
   absence.
8. **Ordering is deterministic** (`nodes` and `edges` sorted by id), because the
   cap makes ordering load-bearing — which 500 of 900 nodes survive must not
   depend on how Neptune happened to return them.

## Server policy vs presentation constraint (normative)

The graph read separates server policy from presentation constraints, and the
request surface encodes that split.

| Concern | Who decides | On the wire |
|---|---|---|
| Node cap (500) | **server policy** — no parameter raises or lowers it | echoed as `truncation.nodes.cap` |
| Per-node edge page (25) | **server policy**, not authorable | echoed as `truncation.edgePageSize` |
| Depth ceiling (5) | **server policy** — an over-range `depth` is a typed 400, never a silent clamp | — |
| `relationshipTypeAllowList` | **presentation constraint** the modal enforces | arrives as the validated `relationshipTypes` parameter |
| Depth subset | **presentation constraint** the modal enforces | arrives as the validated `depth` parameter |

**The route never reads a View Definition.** That is what keeps the graph read
usable by callers that are not the modal, and keeps an allow-list from being
mistaken for access control — the allow-list is presentation, not permission.

`depth` is the canonical parameter (matching the sibling asset graph's
`?depth=`); `hops` is still honoured as the older spelling, and `depth` wins
when both are present, so a client migrating one parameter at a time never
lands in a 400.

Relationship types are **validated against the merged SYSTEM + tenant registry**
and an unknown id is a typed 400. This is deliberately **stricter** than
`section_relationships`, which forwards an unvalidated type string to
OpenSearch where an unknown type is simply an empty result. The divergence is
worth it here because a graph filter that silently matches nothing is
indistinguishable from an entity with no neighborhood, and the modal renders
those two states differently.

## Sync

The backend bundles a byte-identical copy at
`backend/src/entities/domain/graph_schema.json` (Lambda cannot read `contracts/`
at runtime; the route suite validates live responses against the bundled copy).
Parity tests fail on drift in **both** suites —
`contracts/tests/test_entity_graph_schema.py` and
`backend/tests/entities/api/routes/test_get_entity_graph.py::test_bundled_schema_matches_contract`
— so edit the contract here first, then copy it over.
