/**
 * autoLayout — Unit Tests (shared Dagre layout for editor + replay).
 *
 * Covers: overlap detection, degenerate-position detection, layout produces a
 * non-overlapping graph, direction controls handle sides, already-clean layouts
 * are preserved by `autoLayoutIfNeeded`, decorative nodes pass through, and
 * cyclic / disconnected graphs never throw.
 */

import { describe, it, expect } from 'vitest';
import { Position, type Node, type Edge } from '@xyflow/react';

import {
  getLayoutedElements,
  hasOverlappingNodes,
  needsAutoLayout,
  autoLayoutIfNeeded,
  FALLBACK_NODE_WIDTH,
  EDITOR_LAYOUT_OPTIONS,
} from '../autoLayout';

/** Minimal aiNode factory. */
function n(id: string, x = 0, y = 0, extra: Partial<Node> = {}): Node {
  return {
    id,
    type: 'aiNode',
    position: { x, y },
    data: {},
    ...extra,
  } as Node;
}

function e(source: string, target: string): Edge {
  return { id: `${source}->${target}`, source, target };
}

describe('needsAutoLayout', () => {
  it('flags two or more coincident nodes (the (0,0) serializer fallback)', () => {
    expect(needsAutoLayout([n('a', 0, 0), n('b', 0, 0), n('c', 0, 0)])).toBe(true);
  });

  it('does not flag a single node', () => {
    expect(needsAutoLayout([n('a', 0, 0)])).toBe(false);
  });

  it('does not flag nodes at distinct positions', () => {
    expect(needsAutoLayout([n('a', 0, 0), n('b', 300, 0), n('c', 600, 0)])).toBe(false);
  });

  it('ignores decorative (non-aiNode) nodes when judging coincidence', () => {
    const nodes = [n('a', 0, 0), { ...n('wave', 0, 0), type: 'waveGroup' } as Node];
    expect(needsAutoLayout(nodes)).toBe(false);
  });
});

describe('hasOverlappingNodes', () => {
  it('detects boxes that overlap on both axes', () => {
    const nodes = [n('a', 0, 0), n('b', 10, 10)]; // clearly inside a WAVE_NODE box
    expect(hasOverlappingNodes(nodes)).toBe(true);
  });

  it('returns false for well-separated nodes', () => {
    const nodes = [n('a', 0, 0), n('b', FALLBACK_NODE_WIDTH + 200, 0)];
    expect(hasOverlappingNodes(nodes)).toBe(false);
  });

  it('tolerates just-touching borders', () => {
    const nodes = [n('a', 0, 0), n('b', FALLBACK_NODE_WIDTH, 0)];
    expect(hasOverlappingNodes(nodes)).toBe(false);
  });
});

describe('getLayoutedElements', () => {
  it('spreads a pile of coincident nodes into a non-overlapping graph', () => {
    const nodes = [n('a', 0, 0), n('b', 0, 0), n('c', 0, 0)];
    const edges = [e('a', 'b'), e('b', 'c')];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    expect(out).toHaveLength(3);
    expect(hasOverlappingNodes(out)).toBe(false);
    expect(needsAutoLayout(out)).toBe(false);
  });

  it('LR (default) puts source on the right, target on the left', () => {
    const { nodes: out } = getLayoutedElements([n('a', 0, 0), n('b', 0, 0)], [e('a', 'b')]);
    for (const node of out) {
      expect(node.sourcePosition).toBe(Position.Right);
      expect(node.targetPosition).toBe(Position.Left);
    }
  });

  it('TB puts source on the bottom, target on the top', () => {
    const { nodes: out } = getLayoutedElements([n('a', 0, 0), n('b', 0, 0)], [e('a', 'b')], {
      direction: 'TB',
    });
    for (const node of out) {
      expect(node.sourcePosition).toBe(Position.Bottom);
      expect(node.targetPosition).toBe(Position.Top);
    }
  });

  it('orders a linear LR chain left → right by dependency depth', () => {
    const { nodes: out } = getLayoutedElements(
      [n('a', 0, 0), n('b', 0, 0), n('c', 0, 0)],
      [e('a', 'b'), e('b', 'c')]
    );
    const byId = new Map(out.map((node) => [node.id, node.position.x]));
    expect(byId.get('a')!).toBeLessThan(byId.get('b')!);
    expect(byId.get('b')!).toBeLessThan(byId.get('c')!);
  });

  it('passes decorative nodes through untouched', () => {
    const wave = { ...n('wave', 5, 7), type: 'waveGroup' } as Node;
    const { nodes: out } = getLayoutedElements([n('a', 0, 0), wave], []);
    const outWave = out.find((node) => node.id === 'wave')!;
    expect(outWave.position).toEqual({ x: 5, y: 7 });
    expect(outWave.sourcePosition).toBeUndefined();
  });

  it('does not throw on a cyclic graph', () => {
    const nodes = [n('a', 0, 0), n('b', 0, 0)];
    const edges = [e('a', 'b'), e('b', 'a')];
    expect(() => getLayoutedElements(nodes, edges)).not.toThrow();
  });

  it('does not throw on disconnected nodes and places them', () => {
    const nodes = [n('a', 0, 0), n('b', 0, 0), n('island', 0, 0)];
    const edges = [e('a', 'b')];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    expect(out).toHaveLength(3);
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('is a no-op on an empty graph', () => {
    expect(getLayoutedElements([], [])).toEqual({ nodes: [], edges: [] });
  });

  it('respects a measured node size when spacing', () => {
    const big = n('big', 0, 0, { measured: { width: 400, height: 300 } });
    const { nodes: out } = getLayoutedElements([big, n('b', 0, 0)], [e('big', 'b')]);
    expect(hasOverlappingNodes(out)).toBe(false);
  });
});

describe('handle-order-aware anti-crossing (LR)', () => {
  // A source with two stacked outputs: `top_out` (index 0) above `bot_out`
  // (index 1). The stored graph wires top_out → the LOWER target and bot_out →
  // the UPPER target, so the edges cross (the bug in the reported screenshot).
  function source(id: string): Node {
    return {
      id,
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: { config: { outputs: [{ id: 'top_out' }, { id: 'bot_out' }] } },
    } as Node;
  }

  it('places the target fed by the higher source handle higher (no crossing)', () => {
    const nodes = [source('src'), n('A', 0, 0), n('B', 0, 0)];
    // top_out → B, bot_out → A  (crossing if B ends up below A)
    const edges: Edge[] = [
      { id: 'e1', source: 'src', target: 'B', sourceHandle: 'top_out' },
      { id: 'e2', source: 'src', target: 'A', sourceHandle: 'bot_out' },
    ];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    const y = (id: string) => out.find((nd) => nd.id === id)!.position.y;
    // B (top handle) must be above A (bottom handle).
    expect(y('B')).toBeLessThan(y('A'));
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('scales to N outputs — targets keep the source handle order top-to-bottom', () => {
    const src = {
      id: 'src',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: { config: { outputs: [{ id: 'o0' }, { id: 'o1' }, { id: 'o2' }, { id: 'o3' }] } },
    } as Node;
    const targets = ['t0', 't1', 't2', 't3'].map((id) => n(id, 0, 0));
    // Deliberately shuffle the wiring so only handle-order can fix it.
    const edges: Edge[] = [
      { id: 'a', source: 'src', target: 't2', sourceHandle: 'o0' },
      { id: 'b', source: 'src', target: 't0', sourceHandle: 'o1' },
      { id: 'c', source: 'src', target: 't3', sourceHandle: 'o2' },
      { id: 'd', source: 'src', target: 't1', sourceHandle: 'o3' },
    ];
    const { nodes: out } = getLayoutedElements([src, ...targets], edges);
    const y = (id: string) => out.find((nd) => nd.id === id)!.position.y;
    // Expected vertical order follows the source handle order o0..o3:
    // t2 (o0) < t0 (o1) < t3 (o2) < t1 (o3)
    expect(y('t2')).toBeLessThan(y('t0'));
    expect(y('t0')).toBeLessThan(y('t3'));
    expect(y('t3')).toBeLessThan(y('t1'));
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('propagates order across ranks so downstream nodes do not re-cross', () => {
    // Reproduces the reported scrub-track graph:
    //   src (out: vtt top, poster bottom)
    //     vtt    -> copyFrames  -> regScrub
    //     poster -> copyPoster  -> regPoster
    // Fixing only column 2 is not enough — column 3 (regScrub/regPoster) must
    // follow column 2's order, or the edges cross again one column later.
    const src = {
      id: 'src',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: { config: { outputs: [{ id: 'vtt' }, { id: 'poster' }] } },
    } as Node;
    const nodes = [
      src,
      n('copyFrames', 0, 0),
      n('copyPoster', 0, 0),
      n('regScrub', 0, 0),
      n('regPoster', 0, 0),
    ];
    const edges: Edge[] = [
      { id: 'e1', source: 'src', target: 'copyFrames', sourceHandle: 'vtt' },
      { id: 'e2', source: 'src', target: 'copyPoster', sourceHandle: 'poster' },
      { id: 'e3', source: 'copyFrames', target: 'regScrub' },
      { id: 'e4', source: 'copyPoster', target: 'regPoster' },
    ];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    const y = (id: string) => out.find((nd) => nd.id === id)!.position.y;
    // Column 2: vtt(top) target above poster(bottom) target.
    expect(y('copyFrames')).toBeLessThan(y('copyPoster'));
    // Column 3 must keep the same order (no re-cross): regScrub (fed by the
    // upper copyFrames) above regPoster (fed by the lower copyPoster).
    expect(y('regScrub')).toBeLessThan(y('regPoster'));
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('leaves single-target ranks and signal-less ranks untouched (no throw)', () => {
    const { nodes: out } = getLayoutedElements([n('a', 0, 0), n('b', 0, 0)], [e('a', 'b')]);
    expect(out).toHaveLength(2);
    expect(hasOverlappingNodes(out)).toBe(false);
  });
});

describe('map processor below-placement', () => {
  /** A map-items node referencing `processorId` as its per-chunk processor. */
  function mapNode(id: string, processorId: string): Node {
    return {
      id,
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: {
        nodeType: 'map-items',
        configuration: { processor: { node_instance_id: processorId } },
      },
    } as Node;
  }

  it('parks the processor directly below its owning map node, not at rank 0', () => {
    // chain: a -> b -> map ; map runs `proc` per chunk (proc is edgeless).
    const nodes = [n('a', 0, 0), n('b', 0, 0), mapNode('map', 'proc'), n('proc', 0, 0)];
    const edges = [e('a', 'b'), e('b', 'map')];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    const pos = (id: string) => out.find((nd) => nd.id === id)!.position;

    // The processor must NOT be flung back to the first column: its x should be
    // aligned with the map node (same column), to the right of node `a`.
    expect(pos('proc').x).toBeCloseTo(pos('map').x, 5);
    expect(pos('proc').x).toBeGreaterThan(pos('a').x);
    // And it sits BELOW the map node.
    expect(pos('proc').y).toBeGreaterThan(pos('map').y);
    // With clear space between the boxes (no overlap).
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('reads the camelCase processor key style too', () => {
    const mapCamel = {
      id: 'map',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: { nodeType: 'map-items', configuration: { processor: { nodeInstanceId: 'proc' } } },
    } as Node;
    const nodes = [n('a', 0, 0), mapCamel, n('proc', 0, 0)];
    const { nodes: out } = getLayoutedElements(nodes, [e('a', 'map')]);
    const pos = (id: string) => out.find((nd) => nd.id === id)!.position;
    expect(pos('proc').x).toBeCloseTo(pos('map').x, 5);
    expect(pos('proc').y).toBeGreaterThan(pos('map').y);
  });

  it('a map node deep in the chain keeps its processor beside it (regression)', () => {
    // Reproduces the reported graph: map is the second-to-last node; its
    // processor used to jump to the very first column.
    const nodes = [
      n('n0', 0, 0),
      n('n1', 0, 0),
      n('n2', 0, 0),
      mapNode('map', 'proc'),
      n('tail', 0, 0),
      n('proc', 0, 0),
    ];
    const edges = [e('n0', 'n1'), e('n1', 'n2'), e('n2', 'map'), e('map', 'tail')];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    const x = (id: string) => out.find((nd) => nd.id === id)!.position.x;
    // Processor column tracks the map node, not the root.
    expect(x('proc')).toBeCloseTo(x('map'), 5);
    expect(x('proc')).toBeGreaterThan(x('n0'));
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('does not throw on a dangling processor reference', () => {
    // processor id points at a node that does not exist — treated as ordinary.
    const nodes = [n('a', 0, 0), mapNode('map', 'ghost')];
    expect(() => getLayoutedElements(nodes, [e('a', 'map')])).not.toThrow();
  });
});

describe('linear-tail straightening', () => {
  const y = (out: Node[], id: string) => out.find((nd) => nd.id === id)!.position.y;

  it('keeps a 1:1 source→destination pair on the same row (parallel)', () => {
    // Two independent 2-node chains. Each destination is the sole child of its
    // sole parent, so each pair should render on one straight horizontal line.
    const nodes = [n('s1', 0, 0), n('d1', 0, 0), n('s2', 0, 0), n('d2', 0, 0)];
    const edges = [e('s1', 'd1'), e('s2', 'd2')];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    expect(y(out, 'd1')).toBeCloseTo(y(out, 's1'), 5);
    expect(y(out, 'd2')).toBeCloseTo(y(out, 's2'), 5);
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('straightens the tail of a longer 1:1 chain across ranks', () => {
    // a -> b -> c on one line; x -> y -> z on another. Tails must not drift up.
    const nodes = ['a', 'b', 'c', 'x', 'y', 'z'].map((id) => n(id, 0, 0));
    const edges = [e('a', 'b'), e('b', 'c'), e('x', 'y'), e('y', 'z')];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    // Whole top chain co-linear; whole bottom chain co-linear.
    expect(y(out, 'b')).toBeCloseTo(y(out, 'a'), 5);
    expect(y(out, 'c')).toBeCloseTo(y(out, 'a'), 5);
    expect(y(out, 'y')).toBeCloseTo(y(out, 'x'), 5);
    expect(y(out, 'z')).toBeCloseTo(y(out, 'x'), 5);
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('reproduces the default-video tails: each Register node stays level with its Copy node', () => {
    // Mirrors the reported graph's right half: three independent Copy→Register
    // 1:1 tails that used to shift up a row. Root fans out to the three copies.
    const nodes = [
      n('root', 0, 0),
      n('copyProxy', 0, 0),
      n('copyFrames', 0, 0),
      n('copyPoster', 0, 0),
      n('regProxy', 0, 0),
      n('regScrub', 0, 0),
      n('regPoster', 0, 0),
    ];
    const edges = [
      e('root', 'copyProxy'),
      e('root', 'copyFrames'),
      e('root', 'copyPoster'),
      e('copyProxy', 'regProxy'),
      e('copyFrames', 'regScrub'),
      e('copyPoster', 'regPoster'),
    ];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    // Every Register node sits level with the Copy node that feeds it.
    expect(y(out, 'regProxy')).toBeCloseTo(y(out, 'copyProxy'), 5);
    expect(y(out, 'regScrub')).toBeCloseTo(y(out, 'copyFrames'), 5);
    expect(y(out, 'regPoster')).toBeCloseTo(y(out, 'copyPoster'), 5);
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('does NOT straighten when the parent has multiple children (no unique line)', () => {
    // A single node fanning to two children must not drag either onto its row
    // and collapse them together.
    const nodes = [n('p', 0, 0), n('c1', 0, 0), n('c2', 0, 0)];
    const edges = [e('p', 'c1'), e('p', 'c2')];
    const { nodes: out } = getLayoutedElements(nodes, edges);
    expect(hasOverlappingNodes(out)).toBe(false);
    // The two children keep distinct rows.
    expect(y(out, 'c1')).not.toBeCloseTo(y(out, 'c2'), 1);
  });

  it('does not reintroduce a handle-order crossing when straightening', () => {
    // src top handle -> B, bottom handle -> A. After the anti-crossing pass B
    // is above A. B and A are each sole children, but straightening onto src's
    // single row is blocked (both cannot occupy it), so the no-cross order holds.
    const src = {
      id: 'src',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: { config: { outputs: [{ id: 'top_out' }, { id: 'bot_out' }] } },
    } as Node;
    const edges: Edge[] = [
      { id: 'e1', source: 'src', target: 'B', sourceHandle: 'top_out' },
      { id: 'e2', source: 'src', target: 'A', sourceHandle: 'bot_out' },
    ];
    const { nodes: out } = getLayoutedElements([src, n('A', 0, 0), n('B', 0, 0)], edges);
    expect(y(out, 'B')).toBeLessThan(y(out, 'A'));
    expect(hasOverlappingNodes(out)).toBe(false);
  });
});

describe('autoLayoutIfNeeded', () => {
  it('reflows when nodes are coincident', () => {
    const { changed, nodes: out } = autoLayoutIfNeeded([n('a', 0, 0), n('b', 0, 0)], [e('a', 'b')]);
    expect(changed).toBe(true);
    expect(hasOverlappingNodes(out)).toBe(false);
  });

  it('reflows when nodes overlap even if not coincident', () => {
    const { changed } = autoLayoutIfNeeded([n('a', 0, 0), n('b', 20, 20)], [e('a', 'b')]);
    expect(changed).toBe(true);
  });

  it('leaves an already-clean layout untouched', () => {
    const clean = [n('a', 0, 0), n('b', FALLBACK_NODE_WIDTH + 200, 0)];
    const { changed, nodes: out } = autoLayoutIfNeeded(clean, [e('a', 'b')]);
    expect(changed).toBe(false);
    expect(out).toBe(clean); // same reference — no work done
  });
});

describe('EDITOR_LAYOUT_OPTIONS — one layout for editor and replay', () => {
  it('is left to right, as the Auto-layout button lays the canvas out', () => {
    expect(EDITOR_LAYOUT_OPTIONS.direction).toBe('LR');
  });
});
