/**
 * The graph boundary mapper.
 *
 * `useEntityGraph` used to return `response.data` directly, which made
 * `EntityGraph` a TypeScript claim about a payload nobody checked. Three real
 * crashes came out of that, all the same shape: a payload with `edges` and no
 * `nodes` passed an `Array.isArray(graph.edges)` guard and then threw inside a
 * `graph.nodes` loop. Each was fixed at its own call site, so the fourth consumer
 * would have written the fourth guard.
 *
 * These cases are the payloads that produced those crashes, asserted against the
 * mapper rather than against a call site.
 */

import { describe, it, expect } from 'vitest';
import { toEntityGraph } from '../graph';

const WELL_FORMED = {
  focus: { entityId: 'ent-1', subtype: 'person', title: 'A Person', present: true },
  nodes: [
    {
      id: 'ent-1',
      kind: 'entity',
      subtype: 'person',
      title: 'A Person',
      tombstone: false,
      undisplayedEdgeCount: 3,
    },
  ],
  edges: [
    {
      id: 'rel-1',
      source: 'ent-1',
      target: 'ent-2',
      relationshipType: 'appearsIn',
      startDate: '2020-01-01',
      endDate: null,
    },
  ],
  truncation: {
    nodes: { loaded: 1, total: 9, cap: 500, truncated: true },
    edgePageSize: 25,
  },
};

describe('a well-formed payload passes through unchanged', () => {
  it('preserves every field', () => {
    expect(toEntityGraph(WELL_FORMED)).toEqual(WELL_FORMED);
  });

  it('echoes server truncation policy rather than substituting a default', () => {
    // `cap` and `edgePageSize` are server policy precisely so the client does not
    // hardcode 500/25. The mapper must not quietly become the source of them.
    const mapped = toEntityGraph({
      ...WELL_FORMED,
      truncation: { nodes: { loaded: 2, total: 2, cap: 50, truncated: false }, edgePageSize: 5 },
    });
    expect(mapped.truncation.nodes.cap).toBe(50);
    expect(mapped.truncation.edgePageSize).toBe(5);
  });
});

describe('the payloads that caused the three crashes', () => {
  it('edges present, nodes absent — the exact shape that threw', () => {
    const mapped = toEntityGraph({ edges: WELL_FORMED.edges });
    expect(mapped.nodes).toEqual([]);
    expect(mapped.edges).toHaveLength(1);
  });

  it('nodes present, edges absent', () => {
    const mapped = toEntityGraph({ nodes: WELL_FORMED.nodes });
    expect(mapped.edges).toEqual([]);
    expect(mapped.nodes).toHaveLength(1);
  });

  it('focus absent — `present` is a definite boolean, and false is the safe answer', () => {
    // `false` means "exists but was never projected", which is the empty state.
    // Drawing that for a payload that did not say is safer than claiming presence.
    expect(toEntityGraph({}).focus.present).toBe(false);
  });

  it('truncation absent — counts are numbers, never undefined', () => {
    const { truncation } = toEntityGraph({});
    expect(truncation.nodes).toEqual({ loaded: 0, total: 0, cap: 0, truncated: false });
    expect(truncation.edgePageSize).toBe(0);
  });
});

describe('a hostile payload cannot produce a non-conforming graph', () => {
  it.each([
    ['null', null],
    ['undefined', undefined],
    ['a string', 'nope'],
    ['a number', 42],
    ['an array', [1, 2, 3]],
  ])('survives %s at the top level', (_label, raw) => {
    const mapped = toEntityGraph(raw);
    expect(mapped.nodes).toEqual([]);
    expect(mapped.edges).toEqual([]);
    expect(mapped.focus.present).toBe(false);
  });

  it.each([
    ['a string', 'edges'],
    ['an object', { 0: 'edge' }],
    ['a number', 7],
  ])('coerces %s in place of the nodes/edges arrays', (_label, value) => {
    const mapped = toEntityGraph({ nodes: value, edges: value });
    expect(mapped.nodes).toEqual([]);
    expect(mapped.edges).toEqual([]);
  });

  it('drops nothing but types every field of a partial node', () => {
    const mapped = toEntityGraph({ nodes: [{}] });
    expect(mapped.nodes[0]).toEqual({
      id: '',
      kind: 'entity',
      subtype: null,
      title: null,
      tombstone: false,
      undisplayedEdgeCount: 0,
    });
  });

  it('types every field of a partial edge', () => {
    const mapped = toEntityGraph({ edges: [{}] });
    expect(mapped.edges[0]).toEqual({
      id: '',
      source: '',
      target: '',
      relationshipType: '',
      startDate: null,
      endDate: null,
    });
  });

  it('treats an unknown node kind as an entity, not as a broken deep link', () => {
    // `kind` decides which surface a node navigates to. An unrecognised value must
    // fall back to the navigable default rather than being passed through.
    expect(toEntityGraph({ nodes: [{ kind: 'wormhole' }] }).nodes[0].kind).toBe('entity');
    expect(toEntityGraph({ nodes: [{ kind: 'asset' }] }).nodes[0].kind).toBe('asset');
  });

  it('does not accept a truthy non-boolean as tombstone or present', () => {
    // A tombstone marks a row as deleted; inferring it from a truthy string would
    // mark live rows dead.
    expect(toEntityGraph({ nodes: [{ tombstone: 'yes' }] }).nodes[0].tombstone).toBe(false);
    expect(toEntityGraph({ focus: { present: 'yes' } }).focus.present).toBe(false);
  });

  it('rejects a non-finite count rather than propagating NaN into a chip', () => {
    // `undisplayedEdgeCount` renders as "+N". NaN would render as "+NaN".
    expect(
      toEntityGraph({ nodes: [{ undisplayedEdgeCount: Number.NaN }] }).nodes[0].undisplayedEdgeCount
    ).toBe(0);
    expect(
      toEntityGraph({ nodes: [{ undisplayedEdgeCount: '12' }] }).nodes[0].undisplayedEdgeCount
    ).toBe(0);
  });

  it('nulls a non-string title instead of rendering an object', () => {
    expect(toEntityGraph({ nodes: [{ title: { text: 'x' } }] }).nodes[0].title).toBeNull();
  });
});
