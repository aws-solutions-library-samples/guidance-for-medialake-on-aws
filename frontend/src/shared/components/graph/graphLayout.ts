/**
 * Positions for a graph canvas.
 *
 * Pure geometry — no React, no fetching — so the layout is testable without
 * mounting an SVG, which matters because jsdom resolves no layout at all.
 *
 * ## Concentric rings by hop distance, not one circle
 *
 * Asset detail's original layout laid out ONE hop: centre plus a single ring. A
 * graph that defaults to depth 2 and allows up to 5 would then put a node two hops
 * out at the same radius as its parent and throw away the only structural
 * information the reader came for. Rings carry hop distance in the one channel a
 * reader reads without a legend.
 *
 * Hop distance is computed HERE by breadth-first search over the returned edges
 * rather than read off the payload, because the contract deliberately does not
 * carry it: caps shape which nodes arrive, and the server has no per-node depth to
 * report (the traversal is an openCypher `*1..N` with no level bookkeeping). BFS
 * over the edges that actually shipped is therefore both available and correct — it
 * describes the graph as rendered.
 *
 * A node the walk cannot reach is placed on the outermost ring rather than dropped:
 * the canvas must never silently omit something the payload listed.
 *
 * ## Every field is guarded, and that is not defensiveness
 *
 * A payload missing `nodes` or `edges` reached `.length` and a bare `for..of` and
 * took the whole surface down. One consumer (`useEntityGraph`) maps at the
 * boundary; asset detail returns `response.data` raw. Since this module is now
 * shared, it must hold for the weaker caller too — the non-optional types are a
 * compile-time promise about a runtime payload only some callers validate.
 */

import type { GraphEdge, GraphNeighbourhood, GraphNode, GraphViewport } from './types';

/** The default canvas viewBox — a full-screen modal's body. */
export const VIEW_W = 1100;
export const VIEW_H = 560;

/** Ring radii by hop distance — the MINIMUM for each hop. Index 0 is the focus. */
export const RING_RADII = [0, 150, 250, 320] as const;

/** Where a truncation chip sits relative to its node. */
export const TRUNCATION_CHIP_OFFSET = 46;

/** The truncation chip is an r14 dashed circle. */
export const TRUNCATION_CHIP_RADIUS = 14;

/**
 * How much room one node needs along its arc before it touches its neighbour.
 *
 * The widest thing a node occupies is not its circle, it is its LABEL: an r25 focus
 * circle sits under a ~9.5px title that runs well past it. So the spacing budget is
 * label-sized, not circle-sized, and the ring grows until it fits.
 */
export const NODE_ARC_FOOTPRINT = 92;

/** Radial distance between two bands belonging to the same hop. */
const BAND_GAP = 78;

/** Radial distance kept between the last band of one hop and the first of the next. */
const HOP_GAP = 86;

/** Space left around the drawn graph inside the viewBox. */
const VIEWPORT_PADDING = 70;

export interface PositionedNode extends GraphNode {
  x: number;
  y: number;
  /** Hop distance from the focus. 0 = the focus node. */
  depth: number;
  isFocus: boolean;
  /** Where this node's `+N` truncation chip goes, or `null` when it has none. */
  chip: { x: number; y: number; count: number } | null;
}

/** A laid-out neighbourhood and the viewBox that actually contains it. */
export interface GraphLayout {
  nodes: PositionedNode[];
  viewport: GraphViewport;
}

/** Adjacency as `nodeId -> the ids it shares an edge with`. */
function adjacency(edges: readonly GraphEdge[]): Map<string, string[]> {
  const map = new Map<string, string[]>();
  const push = (from: string, to: string) => {
    const existing = map.get(from);
    if (existing) existing.push(to);
    else map.set(from, [to]);
  };
  for (const edge of edges) {
    push(edge.source, edge.target);
    push(edge.target, edge.source);
  }
  return map;
}

/**
 * Hop distance from the focus for every node, by BFS over the shipped edges.
 *
 * Unreachable ids are ABSENT from the result; the caller decides where to put them
 * (see the module doc — outermost ring, never dropped).
 */
export function hopDepths(
  nodes: readonly GraphNode[],
  edges: readonly GraphEdge[],
  focusId: string
): Map<string, number> {
  const present = new Set(nodes.map((node) => node.id));
  const depths = new Map<string, number>();
  if (!present.has(focusId)) return depths;

  const neighbours = adjacency(edges);
  depths.set(focusId, 0);
  const queue = [focusId];
  for (let cursor = 0; cursor < queue.length; cursor += 1) {
    const current = queue[cursor]!;
    const currentDepth = depths.get(current)!;
    for (const next of neighbours.get(current) ?? []) {
      if (!present.has(next) || depths.has(next)) continue;
      depths.set(next, currentDepth + 1);
      queue.push(next);
    }
  }
  return depths;
}

/**
 * Ramanujan's ellipse perimeter approximation — exact enough for seat counting.
 *
 * Needed because the rings are ELLIPSES, not circles (see `layoutNeighbourhood`), and "how
 * many labelled nodes fit on this ring" is a question about arc length. The error is under
 * 0.05% at these eccentricities, far inside one node footprint.
 */
function ellipsePerimeter(a: number, b: number): number {
  return Math.PI * (3 * (a + b) - Math.sqrt((3 * a + b) * (a + 3 * b)));
}

/**
 * `count` points spaced by equal ARC LENGTH around an ellipse.
 *
 * Equal ANGLE steps are what a circle gets away with and an ellipse cannot: stepping the
 * parameter uniformly bunches points at the ends of the major axis, which is exactly where
 * an ellipse has the least room — so a flattened ring would collide at its two widest
 * points while leaving gaps top and bottom. Sampling the arc and cutting it into equal
 * lengths spaces them the way a reader sees spacing.
 *
 * `offset` shifts every point by a fraction of one gap, so a second band is not drawn
 * directly behind the first.
 */
function ellipseArcPoints(
  a: number,
  b: number,
  count: number,
  offset: number
): { x: number; y: number; angle: number }[] {
  if (count <= 0) return [];
  const SAMPLES = 720;
  /*
    ONE parametrisation for both the arc table and the placement, starting at the top:
    `(a·sin t, −b·cos t)` traces the same ellipse as `(a·cos t, b·sin t)` but begins at
    12 o'clock. Sampling with one and placing with the other — a parameter rotated by π/2 —
    is what broke the first cut: the rotation swaps which axis the parameter is fast along,
    so arc lengths measured on one curve were applied to the other and consecutive nodes
    near the left and right extremes came out 50px apart instead of 96.
  */
  const pointAt = (t: number) => ({ x: a * Math.sin(t), y: -b * Math.cos(t) });

  const arcs: number[] = [0];
  let previous = pointAt(0);
  for (let step = 1; step <= SAMPLES; step += 1) {
    const current = pointAt((step / SAMPLES) * 2 * Math.PI);
    arcs.push(arcs[step - 1]! + Math.hypot(current.x - previous.x, current.y - previous.y));
    previous = current;
  }
  const total = arcs[SAMPLES]!;

  const points: { x: number; y: number; angle: number }[] = [];
  for (let index = 0; index < count; index += 1) {
    const target = (((index + offset) % count) / count) * total;
    // The first sample whose cumulative arc reaches the target.
    let low = 0;
    let high = SAMPLES;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (arcs[mid]! < target) low = mid + 1;
      else high = mid;
    }
    const point = pointAt((low / SAMPLES) * 2 * Math.PI);
    // The OUTWARD direction, for anything hung off the node (the truncation chip).
    points.push({ ...point, angle: Math.atan2(point.y, point.x) });
  }
  return points;
}

/**
 * Lay a neighbourhood out as concentric rings around `focusId`, and report the viewBox
 * that contains the result.
 *
 * ## Rings GROW to fit their population, and split when growing is not enough
 *
 * Fixed radii were the overlap. `RING_RADII[1]` is 150, whose circumference seats about
 * ten labelled nodes — and one production had thirty nodes on a single hop, so they were
 * drawn a third of a label apart and the ring read as a smear. The radii here are
 * MINIMUMS: a hop first grows its radius until the arc gives every node
 * {@link NODE_ARC_FOOTPRINT}, and when one band would have to swell so far that it
 * swallows the hops outside it, the hop splits into concentric BANDS instead. Nodes stay
 * grouped by hop either way, which is the one structural fact the rings carry.
 *
 * Hops are packed outward in order, each starting clear of the last band of the one
 * inside it, so a dense hop pushes its neighbours out rather than drawing over them.
 *
 * ## The rings are ELLIPSES shaped like the surface
 *
 * Circular rings in a 2:1 box inscribe the graph in a circle and leave a third of the width
 * empty either side — measured on the deployment, a 44-node neighbourhood drew inside 620px
 * of a 1911px viewBox. The rings therefore take the caller's aspect: a wide surface gets
 * wide rings and the drawing fills the box it was given.
 *
 * ## The viewBox is DERIVED, and TIGHT
 *
 * A dense graph gets a bigger coordinate space rather than the same one packed tighter, and
 * the box hugs the outermost band — a box wider than its drawing renders the graph small and
 * centred with dead space at the edges, which is what the first cut of this did. A minimum
 * is honoured so a two-node neighbourhood is not blown up to fill a wall.
 *
 * Ordering within a band is by node id — deterministic, so the same payload renders
 * identically twice. (Angular position by arrival order is what made asset detail's ring
 * rearrange itself on a refetch that changed nothing.)
 */
export function layoutNeighbourhood(
  graph: GraphNeighbourhood | undefined,
  focusId: string,
  minViewport: GraphViewport = { width: VIEW_W, height: VIEW_H }
): GraphLayout {
  if (!graph || !Array.isArray(graph.nodes) || graph.nodes.length === 0) {
    return { nodes: [], viewport: minViewport };
  }

  const depths = hopDepths(graph.nodes, Array.isArray(graph.edges) ? graph.edges : [], focusId);
  const outermost = RING_RADII.length - 1;

  const byHop = new Map<number, GraphNode[]>();
  for (const node of [...graph.nodes].sort((a, b) => a.id.localeCompare(b.id))) {
    const hop = Math.min(depths.get(node.id) ?? outermost, outermost);
    const ring = byHop.get(hop);
    if (ring) ring.push(node);
    else byHop.set(hop, [node]);
  }

  /*
    Positions are computed around the ORIGIN and translated once at the end. Placing them
    around a fixed centre is what forced a fixed viewBox: the centre had to be known
    before the extent was, so the extent could never inform the box.
  */
  /*
    The ring SHAPE, taken from the box the caller asked for. `ax`/`ay` are 1 for a square
    surface and ~1.96/1 for the modal's 1100x560, so a "radius" below is the elliptical
    radius scaled by these on each axis.
  */
  const shortest = Math.max(Math.min(minViewport.width, minViewport.height), 1);
  const ax = minViewport.width / shortest;
  const ay = minViewport.height / shortest;
  // Perimeter is linear in the radius, so the unit ellipse gives the whole conversion.
  const perimeterPerUnit = ellipsePerimeter(ax, ay);

  const placed: { node: GraphNode; x: number; y: number; hop: number; angle: number }[] = [];
  let occupiedTo = 0;

  for (const [hop, hopNodes] of [...byHop.entries()].sort((a, b) => a[0] - b[0])) {
    if (hop === 0) {
      hopNodes.forEach((node) => placed.push({ node, x: 0, y: 0, hop, angle: 0 }));
      continue;
    }

    let remaining = [...hopNodes];
    let radius = Math.max(RING_RADII[Math.min(hop, outermost)]!, occupiedTo + HOP_GAP);
    let band = 0;

    while (remaining.length > 0) {
      // The radius the whole remainder needs to sit one footprint apart, and the seats the
      // current radius actually offers. Grow to fit when growing is cheap; otherwise fill
      // this band and push the rest outward.
      const needed = (remaining.length * NODE_ARC_FOOTPRINT) / perimeterPerUnit;
      const grown = Math.max(radius, needed);
      const takeAll = grown <= radius + BAND_GAP;
      const bandRadius = takeAll ? grown : radius;
      const seats = Math.max(1, Math.floor((bandRadius * perimeterPerUnit) / NODE_ARC_FOOTPRINT));
      const slice = takeAll ? remaining : remaining.slice(0, seats);

      // Odd bands are offset half a gap so a node is not hidden directly behind its own
      // parent on the band inside it.
      const points = ellipseArcPoints(
        bandRadius * ax,
        bandRadius * ay,
        slice.length,
        (hop + band) % 2 === 0 ? 0 : 0.5
      );
      slice.forEach((node, index) => {
        const point = points[index]!;
        placed.push({ node, x: point.x, y: point.y, hop, angle: point.angle });
      });

      occupiedTo = Math.max(occupiedTo, bandRadius);
      remaining = takeAll ? [] : remaining.slice(slice.length);
      radius = bandRadius + BAND_GAP;
      band += 1;
    }
  }

  // Tight around the outermost band, chips included, in the aspect the rings were drawn to.
  const reach = occupiedTo + TRUNCATION_CHIP_OFFSET + TRUNCATION_CHIP_RADIUS;
  const viewport: GraphViewport = {
    width: Math.max(minViewport.width, Math.round(reach * 2 * ax + VIEWPORT_PADDING * 2)),
    height: Math.max(minViewport.height, Math.round(reach * 2 * ay + VIEWPORT_PADDING * 2)),
  };
  const centreX = viewport.width / 2;
  const centreY = viewport.height / 2;

  const nodes: PositionedNode[] = placed.map(({ node, x, y, hop, angle }) => {
    const px = centreX + x;
    const py = centreY + y;
    return {
      ...node,
      x: px,
      y: py,
      depth: hop,
      isFocus: node.id === focusId,
      chip:
        node.undisplayedEdgeCount > 0
          ? {
              // Pushed radially outward from the centre, so a chip never lands on top of
              // the band it belongs to.
              x: px + TRUNCATION_CHIP_OFFSET * (hop === 0 ? 1 : Math.cos(angle)),
              y: py + TRUNCATION_CHIP_OFFSET * (hop === 0 ? -1 : Math.sin(angle)),
              count: node.undisplayedEdgeCount,
            }
          : null,
    };
  });

  return { nodes, viewport };
}

/**
 * The positioned nodes alone, for callers that own their own viewBox.
 *
 * `layoutNeighbourhood` is the one to reach for — it reports the box the graph actually
 * needs, which is how the canvas stopped cramming a dense neighbourhood into a fixed one.
 */
export function layoutGraph(
  graph: GraphNeighbourhood | undefined,
  focusId: string,
  viewport: GraphViewport = { width: VIEW_W, height: VIEW_H }
): PositionedNode[] {
  return layoutNeighbourhood(graph, focusId, viewport).nodes;
}

/**
 * The relationship types present in a neighbourhood, sorted.
 *
 * Filter chips are built from what the graph ACTUALLY contains rather than from the
 * whole catalog, so a chip can never offer a type that would return an empty
 * canvas. The trade-off, stated: filtering to one type and then widening again
 * re-reads, because the narrowed response no longer lists the others — which is why
 * a caller should keep the vocabulary from its UNFILTERED response.
 */
export function relationshipTypesIn(graph: GraphNeighbourhood | undefined): string[] {
  if (!graph || !Array.isArray(graph.edges)) return [];
  return [...new Set(graph.edges.map((edge) => edge.relationshipType).filter(Boolean))].sort();
}

/** Whether an edge carries a time anchor — the dashed-stroke condition. */
export function isTimeAnchored(edge: GraphEdge): boolean {
  return edge.startDate !== null || edge.endDate !== null;
}

/** `SHOT_AT · 2024-03-04–2024-07-19` — the edge label, range included. */
export function edgeLabel(edge: GraphEdge): string {
  const range = [edge.startDate, edge.endDate].filter(Boolean).join('–');
  return range ? `${edge.relationshipType} · ${range}` : edge.relationshipType;
}

// Edge label placement

/**
 * Fractions along an edge at which a label may sit.
 *
 * Every label at the exact midpoint is what made the first cut unreadable on a real
 * deployment: a 12-node / 19-edge neighbourhood put two relationship names on top
 * of each other, because edges between nearby nodes share very nearly the same
 * midpoint. Clustered positions plus fixed-size text is a collision, not an edge
 * case — asset detail's layout still has it.
 *
 * Cycling the fraction spreads labels ALONG their edges, which is the axis that has
 * room. Five entries so a fan of parallel edges cycles slowly enough for neighbours
 * to separate.
 */
export const EDGE_LABEL_FRACTIONS = [0.5, 0.34, 0.66, 0.26, 0.74] as const;

/** Perpendicular offsets paired with the fractions, in the -1 / 0 / +1 pattern. */
const EDGE_LABEL_NUDGE_PX = 7;

/**
 * Where one edge's label goes.
 *
 * Deterministic in `index`, so the same payload places every label identically
 * twice — the same reason the ring layout sorts by id.
 */
export function edgeLabelPosition(
  sourceX: number,
  sourceY: number,
  targetX: number,
  targetY: number,
  index: number
): { x: number; y: number } {
  const fraction = EDGE_LABEL_FRACTIONS[index % EDGE_LABEL_FRACTIONS.length]!;
  const dx = targetX - sourceX;
  const dy = targetY - sourceY;
  const length = Math.hypot(dx, dy) || 1;
  // Perpendicular unit vector, scaled to one of three lanes.
  const lane = ((index % 3) - 1) * EDGE_LABEL_NUDGE_PX;
  return {
    x: sourceX + dx * fraction + (-dy / length) * lane,
    // The extra -4 lifts the text off the stroke it labels.
    y: sourceY + dy * fraction + (dx / length) * lane - 4,
  };
}
