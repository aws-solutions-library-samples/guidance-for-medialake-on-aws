/**
 * The neighbourhood contract every graph surface reads.
 *
 * ## Why this is not `EntityGraph`
 *
 * Two hand-rolled graph renderings existed side by side: the entity view's modal
 * (multi-hop rings, list mode, truncation chips, ~850 lines) and asset detail's
 * `RelationshipGraphModal` (one ring, no error state, no depth control, ~200
 * lines). They disagreed about field names for the same ideas — `title` vs `name`,
 * `relationshipType` vs `label`, derived `startDate`/`endDate` vs a precomputed
 * `timeAnchored` boolean — so neither could render the other's payload, and the
 * weaker one kept its own copy of every bug the stronger one had already fixed
 * (`role="img"` pruning the node buttons out of the a11y tree, neighbours in
 * payload order so the ring reshuffled between fetches, labels stacked at the
 * midpoint).
 *
 * This module is the one shape, so there is one rendering. It takes the RICHER of
 * the two contracts, because every field the entity side carries is a distinction a
 * reader can see — a tombstone, a withheld-edge count, which bound of a date range
 * is open — and dropping them to reach a lowest common denominator would delete
 * behaviour rather than share it. What a thinner payload lacks it supplies as a
 * constant: `tombstone: false`, `undisplayedEdgeCount: 0`.
 *
 * ## The focus is NOT part of this shape
 *
 * Both old layouts dug the centre out of the payload, by different field names
 * (`graph.focus.entityId`, `graph.assetId`). Neither is neutral, and a `focus`
 * object here would force every future caller to invent one. So the focus arrives
 * as a plain `focusId` argument beside the graph: the caller already knows what its
 * page is about, and this module does not need to learn its vocabulary to lay out
 * concentric rings around a given id.
 */

/**
 * What a vertex IS — the axis that decides how a node is treated, not painted.
 *
 * Deliberately `string`, not a union. The entity side ships `'entity' | 'asset'`,
 * asset detail also ships `'segment'`, and a workflow graph will ship something
 * else again; a closed union here would make adding a consumer a change to shared
 * code. Renderers branch on the kinds they know (assets navigate elsewhere) and
 * treat the rest as ordinary nodes.
 */
export type GraphNodeKind = string;

export interface GraphNode {
  id: string;
  kind: GraphNodeKind;
  /**
   * Type WITHIN the kind: an entity type slug for entities, a media type for
   * assets. Named `subtype` rather than `entityType` because half its values never
   * were entity types — the server fills it from `asset_type` for asset vertices.
   */
  subtype: string | null;
  title: string | null;
  /** Deleted-but-retained. Marked, never dropped, and never a navigation target. */
  tombstone: boolean;
  /** Edges this node has that the payload did not ship. Drawn as a `+N` count. */
  undisplayedEdgeCount: number;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  relationshipType: string;
  /** Verbatim as stored — may be a bare year, a date, or a full datetime. */
  startDate: string | null;
  endDate: string | null;
}

export interface GraphTruncation {
  nodes: { loaded: number; total: number; cap: number; truncated: boolean };
  edgePageSize: number;
}

/**
 * A neighbourhood as rendered.
 *
 * `truncation` is optional because a server that imposes no cap has nothing to
 * report, and a footer that invented `loaded === total` would be claiming
 * completeness on that server's behalf.
 */
export interface GraphNeighbourhood {
  nodes: GraphNode[];
  edges: GraphEdge[];
  truncation?: GraphTruncation | null;
}

/** The canvas coordinate space. Differs per surface — a modal has more room. */
export interface GraphViewport {
  width: number;
  height: number;
}

/** How one node is painted. Supplied by the caller — see `GraphSurfaceProps`. */
export interface GraphNodePaint {
  fill: string;
  stroke: string;
  strokeWidth: number;
  radius: number;
}

/** Which rendering a surface is showing. */
export type GraphViewMode = 'graph' | 'list';
