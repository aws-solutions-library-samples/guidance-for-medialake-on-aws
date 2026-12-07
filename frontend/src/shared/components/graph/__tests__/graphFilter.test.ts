/**
 * Narrowing a neighbourhood in memory.
 *
 * The interesting behaviour is not "drop the edges you were told to drop" — it is what
 * happens to the nodes those edges were holding up. A filter that cut edges and kept every
 * node would leave crew members floating with nothing attached, still claiming to be part
 * of a neighbourhood they are no longer connected to.
 */

import { describe, expect, it } from 'vitest';

import {
  NO_GRAPH_FILTER,
  filterNeighbourhood,
  graphFilterVocabulary,
  isFiltering,
} from '../graphFilter';
import type { GraphEdge, GraphNeighbourhood, GraphNode } from '../types';

const FOCUS = 'prod';

function node(id: string, kind = 'entity', overrides: Partial<GraphNode> = {}): GraphNode {
  return {
    id,
    kind,
    subtype: kind === 'asset' ? 'video' : 'crewMember',
    title: id.toUpperCase(),
    tombstone: false,
    undisplayedEdgeCount: 0,
    ...overrides,
  };
}

function edge(id: string, source: string, target: string, type = 'crewedBy'): GraphEdge {
  return { id, source, target, relationshipType: type, startDate: null, endDate: null };
}

/**
 * A production with crew, a vendor, an asset, and one node reachable only THROUGH the
 * crew — the shape that makes orphaning visible.
 */
function neighbourhood(): GraphNeighbourhood {
  return {
    nodes: [
      node(FOCUS, 'entity', { subtype: 'production' }),
      node('crew-1'),
      node('crew-2'),
      node('vendor', 'entity', { subtype: 'vendor' }),
      node('asset-1', 'asset'),
      node('agency'), // hangs off crew-1 only
    ],
    edges: [
      edge('e1', FOCUS, 'crew-1'),
      edge('e2', FOCUS, 'crew-2'),
      edge('e3', FOCUS, 'vendor', 'outsourcedTo'),
      edge('e4', 'asset-1', FOCUS, 'mentions'),
      edge('e5', 'crew-1', 'agency', 'representedBy'),
    ],
    truncation: { nodes: { loaded: 6, total: 6, cap: 500, truncated: false }, edgePageSize: 25 },
  };
}

describe('isFiltering', () => {
  it('is false for the cleared selection, so callers can skip the work', () => {
    expect(isFiltering(NO_GRAPH_FILTER)).toBe(false);
    expect(isFiltering({ types: ['crewedBy'], kinds: [] })).toBe(true);
    expect(isFiltering({ types: [], kinds: ['asset'] })).toBe(true);
  });
});

describe('graphFilterVocabulary', () => {
  it('offers only what is on screen, sorted, with counts', () => {
    const { types, kinds } = graphFilterVocabulary(neighbourhood());

    // A chip that offered a type the graph does not contain would empty the canvas.
    expect(types).toEqual([
      { value: 'crewedBy', count: 2 },
      { value: 'mentions', count: 1 },
      { value: 'outsourcedTo', count: 1 },
      { value: 'representedBy', count: 1 },
    ]);
    // Kinds are counted in NODES and types in EDGES, because that is what each selects.
    expect(kinds).toEqual([
      { value: 'asset', count: 1 },
      { value: 'entity', count: 5 },
    ]);
  });

  it('degrades to empty axes rather than throwing on a partial payload', () => {
    expect(graphFilterVocabulary(undefined)).toEqual({ types: [], kinds: [] });
    expect(graphFilterVocabulary({ nodes: [], edges: [] })).toEqual({ types: [], kinds: [] });
  });
});

describe('filterNeighbourhood', () => {
  it('returns the SAME object when nothing is selected', () => {
    const graph = neighbourhood();
    // Identity, not equality: a new object every render would invalidate the memoised
    // layout and re-lay-out the canvas on every keystroke elsewhere on the page.
    expect(filterNeighbourhood(graph, FOCUS, NO_GRAPH_FILTER)).toBe(graph);
  });

  it('keeps only the selected relationship types', () => {
    const filtered = filterNeighbourhood(neighbourhood(), FOCUS, {
      types: ['crewedBy'],
      kinds: [],
    })!;

    expect(filtered.edges.map((e) => e.id).sort()).toEqual(['e1', 'e2']);
  });

  it('DROPS nodes orphaned by the cut, rather than leaving them floating', () => {
    /*
      `agency` reaches the focus only through `crew-1`'s `representedBy` edge. Selecting
      `crewedBy` cuts that edge, so agency is no longer connected to anything on screen —
      drawing it would be a claim of connection that no line supports.
    */
    const filtered = filterNeighbourhood(neighbourhood(), FOCUS, {
      types: ['crewedBy'],
      kinds: [],
    })!;

    expect(filtered.nodes.map((n) => n.id).sort()).toEqual(['crew-1', 'crew-2', 'prod']);
    expect(filtered.nodes.map((n) => n.id)).not.toContain('agency');
  });

  it('keeps a node that survives via a DIFFERENT selected type', () => {
    const filtered = filterNeighbourhood(neighbourhood(), FOCUS, {
      types: ['crewedBy', 'representedBy'],
      kinds: [],
    })!;

    expect(filtered.nodes.map((n) => n.id)).toContain('agency');
  });

  it('filters by node kind, and never hides the focus itself', () => {
    /*
      The focus survives its own kind filter. Hiding entities on an ENTITY's page would
      otherwise delete the subject, and a canvas without its subject is not a narrowed
      neighbourhood — it is a different question.
    */
    const filtered = filterNeighbourhood(neighbourhood(), FOCUS, {
      types: [],
      kinds: ['asset'],
    })!;

    expect(filtered.nodes.map((n) => n.id).sort()).toEqual(['asset-1', 'prod']);
    expect(filtered.edges.map((e) => e.id)).toEqual(['e4']);
  });

  it('combines both axes', () => {
    const filtered = filterNeighbourhood(neighbourhood(), FOCUS, {
      types: ['crewedBy'],
      kinds: ['entity'],
    })!;

    expect(filtered.nodes.map((n) => n.id).sort()).toEqual(['crew-1', 'crew-2', 'prod']);
  });

  it('leaves the focus alone when a selection matches nothing', () => {
    // The surface reads this as "your filter emptied it", which is recoverable — as
    // opposed to "this entity has no neighbourhood", which would be a false claim.
    const filtered = filterNeighbourhood(neighbourhood(), FOCUS, {
      types: ['noSuchType'],
      kinds: [],
    })!;

    expect(filtered.nodes.map((n) => n.id)).toEqual([FOCUS]);
    expect(filtered.edges).toEqual([]);
  });

  it('carries truncation through untouched — it is the SERVER\u2019s count, not the filter\u2019s', () => {
    const filtered = filterNeighbourhood(neighbourhood(), FOCUS, {
      types: ['crewedBy'],
      kinds: [],
    })!;

    expect(filtered.truncation).toEqual(neighbourhood().truncation);
  });

  it('survives an absent or partial payload', () => {
    expect(filterNeighbourhood(undefined, FOCUS, { types: ['x'], kinds: [] })).toBeUndefined();
    const partial = filterNeighbourhood(
      { nodes: [node(FOCUS)], edges: undefined as unknown as GraphEdge[] },
      FOCUS,
      { types: ['x'], kinds: [] }
    )!;
    expect(partial.nodes.map((n) => n.id)).toEqual([FOCUS]);
  });
});
