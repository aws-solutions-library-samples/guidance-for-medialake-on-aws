/**
 * The shared canvas geometry — pure, so it is testable without an SVG.
 *
 * jsdom resolves no layout, so nothing here asserts pixels a browser would produce.
 * What it asserts is the STRUCTURE the canvas depends on: hop distance, ring
 * assignment, determinism, and the two derived labels.
 *
 * The focus arrives as an ARGUMENT rather than inside the payload, which is what makes
 * this module domain-neutral — the two callers name their centre differently
 * (`focus.entityId`, `assetId`) and neither vocabulary belongs here.
 */

import { describe, expect, it } from 'vitest';
import type { GraphEdge, GraphNeighbourhood, GraphNode } from '../types';
import {
  NODE_ARC_FOOTPRINT,
  RING_RADII,
  VIEW_H,
  VIEW_W,
  edgeLabel,
  edgeLabelPosition,
  hopDepths,
  isTimeAnchored,
  layoutGraph,
  layoutNeighbourhood,
  relationshipTypesIn,
} from '../graphLayout';

function node(id: string, overrides: Partial<GraphNode> = {}): GraphNode {
  return {
    id,
    kind: 'entity',
    subtype: 'person',
    title: id.toUpperCase(),
    tombstone: false,
    undisplayedEdgeCount: 0,
    ...overrides,
  };
}

function edge(
  id: string,
  source: string,
  target: string,
  overrides: Partial<GraphEdge> = {}
): GraphEdge {
  return {
    id,
    source,
    target,
    relationshipType: 'shotAt',
    startDate: null,
    endDate: null,
    ...overrides,
  };
}

/** The focus every fixture below is centred on. Passed explicitly, never inferred. */
const FOCUS = 'a';

function graph(nodes: GraphNode[], edges: GraphEdge[]): GraphNeighbourhood {
  return {
    nodes,
    edges,
    truncation: {
      nodes: { loaded: nodes.length, total: nodes.length, cap: 500, truncated: false },
      edgePageSize: 25,
    },
  };
}

describe('hopDepths', () => {
  it('measures distance from the focus over the shipped edges', () => {
    const depths = hopDepths(
      [node('a'), node('b'), node('c')],
      [edge('e1', 'a', 'b'), edge('e2', 'b', 'c')],
      'a'
    );
    expect(depths.get('a')).toBe(0);
    expect(depths.get('b')).toBe(1);
    expect(depths.get('c')).toBe(2);
  });

  it('treats edges as undirected — an incoming edge still reaches its source', () => {
    // The contract's `source`/`target` are the EDGE's direction, not the walk's.
    // An asset -mentions-> person edge must still place the asset one hop from
    // the person whose page this is.
    const depths = hopDepths([node('a'), node('asset-1')], [edge('e1', 'asset-1', 'a')], 'a');
    expect(depths.get('asset-1')).toBe(1);
  });

  it('omits an unreachable node rather than guessing its distance', () => {
    const depths = hopDepths([node('a'), node('z')], [], 'a');
    expect(depths.has('z')).toBe(false);
  });

  it('returns nothing when the focus is absent from the payload', () => {
    expect(hopDepths([node('b')], [], 'a').size).toBe(0);
  });
});

describe('layoutNeighbourhood', () => {
  /*
    Distances are measured from the REPORTED viewport's centre, not from a fixed one. The
    layout sizes its own box now — a dense hop grows its ring and the box grows with it —
    so a test anchored to `VIEW_W / 2` would be asserting against a centre that moved.
  */
  const distanceFrom = ({ nodes, viewport }: ReturnType<typeof layoutNeighbourhood>) => {
    const byId = new Map(nodes.map((p) => [p.id, p]));
    return (id: string) =>
      Math.round(
        Math.hypot(byId.get(id)!.x - viewport.width / 2, byId.get(id)!.y - viewport.height / 2)
      );
  };

  it('puts the focus dead centre of the box it reports', () => {
    const layout = layoutNeighbourhood(graph([node('a')], []), FOCUS);
    expect(layout.nodes[0]).toMatchObject({
      x: layout.viewport.width / 2,
      y: layout.viewport.height / 2,
      depth: 0,
      isFocus: true,
    });
  });

  it('keeps the requested box for a graph that fits in it', () => {
    // A two-node neighbourhood must not be blown up to fill a wall.
    const layout = layoutNeighbourhood(
      graph([node('a'), node('b')], [edge('e1', 'a', 'b')]),
      FOCUS
    );
    expect(layout.viewport).toEqual({ width: VIEW_W, height: VIEW_H });
  });

  it('FILLS the box it reports, rather than drawing a small circle in the middle', () => {
    /*
      The bug this replaced, stated as a measurement. Circular rings in a 2:1 box inscribe
      the graph in a circle: on the deployment a 44-node neighbourhood drew inside 620px of a
      1911px viewBox, two thirds of the width empty and the graph rendered tiny.

      The sharp test is not "how much is filled" but whether the DRAWING IS SHAPED LIKE THE
      BOX. A circle in a wide box fills its height and a third of its width — so the two fill
      ratios diverge wildly, while an elliptical layout keeps them together.
    */
    const many = Array.from({ length: 40 }, (_, i) => node(`n${String(i).padStart(2, '0')}`));
    const spokes = many.map((n, i) => edge(`e${i}`, 'a', n.id));
    const layout = layoutNeighbourhood(graph([node('a'), ...many], spokes), FOCUS);

    const xs = layout.nodes.map((p) => p.x);
    const ys = layout.nodes.map((p) => p.y);
    const fillX = (Math.max(...xs) - Math.min(...xs)) / layout.viewport.width;
    const fillY = (Math.max(...ys) - Math.min(...ys)) / layout.viewport.height;

    expect(fillX).toBeGreaterThan(0.5);
    expect(fillY).toBeGreaterThan(0.5);
    // Within a fifth of each other. A circle in this box would be 0.32 against 0.95.
    expect(Math.abs(fillX - fillY)).toBeLessThan(0.2);
    // And the box still follows the requested shape rather than turning square.
    expect(layout.viewport.width).toBeGreaterThan(layout.viewport.height * 1.5);
  });

  it('places each hop on its own ring', () => {
    const layout = layoutNeighbourhood(
      graph([node('a'), node('b'), node('c')], [edge('e1', 'a', 'b'), edge('e2', 'b', 'c')]),
      FOCUS
    );
    const distance = distanceFrom(layout);
    expect(distance('b')).toBe(RING_RADII[1]);
    expect(distance('c')).toBe(RING_RADII[2]);
  });

  it('GROWS a crowded ring instead of packing nodes on top of each other', () => {
    /*
      The overlap bug, as a rule. Thirty nodes on hop 1 at the old fixed r150 sat 31px
      apart along the arc while their labels ran ~90px wide, so the ring rendered as a
      smear. Every neighbour on a ring must now be at least one footprint away.
    */
    const crowd = Array.from({ length: 30 }, (_, i) => node(`n${String(i).padStart(2, '0')}`));
    const layout = layoutNeighbourhood(
      graph(
        [node('a'), ...crowd],
        crowd.map((n, i) => edge(`e${i}`, 'a', n.id))
      ),
      FOCUS
    );
    const hop1 = layout.nodes.filter((p) => p.depth === 1);
    expect(hop1).toHaveLength(30);

    // Nearest-neighbour distance across the whole hop, bands included.
    let closest = Infinity;
    for (let i = 0; i < hop1.length; i += 1) {
      for (let j = i + 1; j < hop1.length; j += 1) {
        closest = Math.min(closest, Math.hypot(hop1[i]!.x - hop1[j]!.x, hop1[i]!.y - hop1[j]!.y));
      }
    }
    expect(closest).toBeGreaterThanOrEqual(NODE_ARC_FOOTPRINT * 0.8);
  });

  it('splits a hop into bands rather than pushing one ring out forever', () => {
    // Sixty nodes on one hop would need a radius near 900 as a single ring, which drags
    // every outer hop with it. Bands keep the hop compact and still non-overlapping.
    const crowd = Array.from({ length: 60 }, (_, i) => node(`n${String(i).padStart(2, '0')}`));
    const layout = layoutNeighbourhood(
      graph(
        [node('a'), ...crowd],
        crowd.map((n, i) => edge(`e${i}`, 'a', n.id))
      ),
      FOCUS
    );
    const distance = distanceFrom(layout);
    const radii = new Set(layout.nodes.filter((p) => p.depth === 1).map((p) => distance(p.id)));
    expect(radii.size).toBeGreaterThan(1);
  });

  it('is deterministic — the same payload lays out identically twice', () => {
    const nodes = [node('a'), node('b'), node('c'), node('d')];
    const edges = [edge('e1', 'a', 'b'), edge('e2', 'a', 'c'), edge('e3', 'a', 'd')];
    const first = layoutGraph(graph(nodes, edges), FOCUS);
    const second = layoutGraph(graph([...nodes].reverse(), [...edges].reverse()), FOCUS);
    expect(first.map((p) => [p.id, Math.round(p.x), Math.round(p.y)])).toEqual(
      second.map((p) => [p.id, Math.round(p.x), Math.round(p.y)])
    );
  });

  it('places an unreachable node on the outermost ring rather than dropping it', () => {
    // The canvas must never silently omit something the payload listed.
    const positioned = layoutGraph(graph([node('a'), node('z')], []), FOCUS);
    expect(positioned.map((p) => p.id).sort()).toEqual(['a', 'z']);
    expect(positioned.find((p) => p.id === 'z')!.depth).toBe(RING_RADII.length - 1);
  });

  it('gives a node with withheld edges a chip, and one without none', () => {
    const positioned = layoutGraph(
      graph([node('a', { undisplayedEdgeCount: 12 }), node('b')], [edge('e1', 'a', 'b')]),
      FOCUS
    );
    const byId = new Map(positioned.map((p) => [p.id, p]));
    expect(byId.get('a')!.chip).toMatchObject({ count: 12 });
    expect(byId.get('b')!.chip).toBeNull();
  });

  it('returns nothing for an absent or empty graph', () => {
    expect(layoutGraph(undefined, FOCUS)).toEqual([]);
    expect(layoutGraph(graph([], []), FOCUS)).toEqual([]);
  });
});

describe('relationshipTypesIn', () => {
  it('lists the types present, de-duped and sorted', () => {
    const types = relationshipTypesIn(
      graph(
        [node('a'), node('b'), node('c')],
        [
          edge('e1', 'a', 'b', { relationshipType: 'shotAt' }),
          edge('e2', 'a', 'c', { relationshipType: 'mentions' }),
          edge('e3', 'b', 'c', { relationshipType: 'shotAt' }),
        ]
      )
    );
    expect(types).toEqual(['mentions', 'shotAt']);
  });

  it('is empty for an absent graph', () => {
    expect(relationshipTypesIn(undefined)).toEqual([]);
  });

  it('is empty for a PARTIAL graph, rather than taking the modal down', () => {
    /*
      The absent-graph case was guarded and the partial one was not, so a payload carrying
      nodes without edges reached `.map` on `undefined` and the whole Graph Modal white-
      screened. Found by pointing the view builder's preview at a graph fixture — every
      other reader in that module degrades, and this one threw.
    */
    expect(relationshipTypesIn({ nodes: [] } as never)).toEqual([]);
    expect(relationshipTypesIn({ edges: null } as never)).toEqual([]);
  });
});

describe('edgeLabelPosition', () => {
  it('separates the labels of two edges sharing a midpoint', () => {
    // The dev environment defect: every label at the exact midpoint stacked
    // `affiliatedWith` on `hasParticipant` on a real 19-edge neighborhood.
    const a = edgeLabelPosition(0, 0, 100, 0, 0);
    const b = edgeLabelPosition(0, 0, 100, 0, 1);
    expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan(10);
  });

  it('keeps a label on its own edge rather than drifting off it', () => {
    const { x } = edgeLabelPosition(0, 0, 100, 0, 0);
    expect(x).toBeGreaterThan(0);
    expect(x).toBeLessThan(100);
  });

  it('is deterministic in the index', () => {
    expect(edgeLabelPosition(10, 20, 90, 80, 3)).toEqual(edgeLabelPosition(10, 20, 90, 80, 3));
  });

  it('does not divide by zero on a self-edge', () => {
    const position = edgeLabelPosition(50, 50, 50, 50, 2);
    expect(Number.isFinite(position.x)).toBe(true);
    expect(Number.isFinite(position.y)).toBe(true);
  });
});

describe('edge presentation', () => {
  it('marks an edge with either date as time-anchored', () => {
    expect(isTimeAnchored(edge('e', 'a', 'b'))).toBe(false);
    expect(isTimeAnchored(edge('e', 'a', 'b', { startDate: '2024-01-01' }))).toBe(true);
    expect(isTimeAnchored(edge('e', 'a', 'b', { endDate: '2024-01-01' }))).toBe(true);
  });

  it('carries the range in the label when there is one', () => {
    expect(edgeLabel(edge('e', 'a', 'b'))).toBe('shotAt');
    expect(edgeLabel(edge('e', 'a', 'b', { startDate: '2024-03-04', endDate: '2024-07-19' }))).toBe(
      'shotAt · 2024-03-04–2024-07-19'
    );
    // A half-open range prints the end it has, not an empty side.
    expect(edgeLabel(edge('e', 'a', 'b', { startDate: '2024-03-04' }))).toBe('shotAt · 2024-03-04');
  });
});
