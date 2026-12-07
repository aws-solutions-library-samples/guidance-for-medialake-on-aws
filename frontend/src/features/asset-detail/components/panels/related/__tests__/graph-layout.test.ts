/**
 * The graph keys nodes by VERTEX id; the app addresses assets by DOMAIN id.
 *
 * `layoutGraph` compared the asset id against `node.id`, which is a Neptune vertex
 * uuid — so the comparison never matched, the centre node was dropped from the
 * layout, and on a one-node graph that left it empty and put the modal into its
 * "nothing to show" state. Node click-through navigated to the vertex id too.
 *
 * Observed live: `GET /entities/assets/{id}/graph` returns
 * `id: "019e37a2-bd74-…"` with `properties.id: "01a0644c9724_82c813504d4c"`.
 */
import { describe, it, expect } from 'vitest';

import { layoutGraph, nodeDomainId, VIEW_W, VIEW_H } from '../graph-layout';

const ASSET = '01a0644c9724_82c813504d4c';
const OTHER = '01a060b3225f_c474cec12e57';

const node = (vertexId: string, domainId: string, kind = 'asset') =>
  ({ id: vertexId, kind, name: null, properties: { id: domainId } }) as never;

describe('nodeDomainId', () => {
  it('prefers the id in properties', () => {
    expect(nodeDomainId(node('019e37a2-vertex', ASSET))).toBe(ASSET);
  });

  it('falls back to the vertex id', () => {
    // A node with no domain id should still render and still be addressable rather
    // than vanishing from the layout.
    expect(nodeDomainId({ id: 'v-1', kind: 'asset', properties: {} } as never)).toBe('v-1');
  });
});

describe('layoutGraph', () => {
  it('centres the asset even though ids differ', () => {
    const nodes = layoutGraph(
      { nodes: [node('019e37a2-vertex', ASSET)], edges: [] } as never,
      ASSET
    );
    expect(nodes).toHaveLength(1);
    expect(nodes[0].isCenter).toBe(true);
    expect([nodes[0].x, nodes[0].y]).toEqual([VIEW_W / 2, VIEW_H / 2]);
  });

  it('does not drop the centre when the vertex id is a uuid', () => {
    // The regression: the centre used to be dropped, so a one-node graph laid out
    // as zero nodes and the modal reported nothing to show.
    const nodes = layoutGraph({ nodes: [node('uuid-only', ASSET)], edges: [] } as never, ASSET);
    expect(nodes.length).toBeGreaterThan(0);
  });

  it('places a neighbour off centre', () => {
    const nodes = layoutGraph(
      { nodes: [node('v-a', ASSET), node('v-b', OTHER)], edges: [] } as never,
      ASSET
    );
    expect(nodes.filter((n) => n.isCenter)).toHaveLength(1);
    const neighbour = nodes.find((n) => !n.isCenter)!;
    expect(neighbour.domainId).toBe(OTHER);
    expect(neighbour.y).not.toBe(VIEW_H / 2);
  });

  it('keeps the vertex id so edges still wire up', () => {
    // Edges reference vertex ids, so `id` must survive alongside `domainId`.
    const nodes = layoutGraph({ nodes: [node('v-a', ASSET)], edges: [] } as never, ASSET);
    expect(nodes[0].id).toBe('v-a');
    expect(nodes[0].domainId).toBe(ASSET);
  });

  it('returns nothing without a graph', () => {
    expect(layoutGraph(undefined, ASSET)).toEqual([]);
  });
});
