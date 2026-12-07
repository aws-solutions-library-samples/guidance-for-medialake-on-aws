/**
 * Block grouping is a view over the store. These tests hold it to that: the
 * input nodes and edges are never mutated, the collapsed picture re-anchors
 * exactly the edges that cross the boundary, and a connection made on the
 * proxy resolves back to the member it really lands on.
 */

import { describe, it, expect } from 'vitest';
import type { Edge, Node } from '@xyflow/react';
import {
  buildBlockView,
  deriveBlockGroups,
  deriveProxyPorts,
  isProxyEdgeId,
  parseProxyHandle,
  proxyHandleId,
  proxyNodeId,
  resolveProxyConnection,
  type GroupableNode,
} from '../blockGrouping';

type N = GroupableNode & Node;

const member = (id: string, x: number, inputs: string[], outputs: string[], block = 'inst-1'): N =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 100 },
    measured: { width: 200, height: 80 },
    data: {
      label: id,
      blockInstanceId: block,
      sourceBlockId: 'async-align-words',
      config: {
        inputs: inputs.map((h) => ({
          id: h,
          label: h,
          kinds: h === 'start' ? ['trigger'] : ['data'],
        })),
        outputs: outputs.map((h) => ({
          id: h,
          label: h,
          kinds: h === 'failure' ? ['error'] : ['data'],
        })),
      },
    },
  }) as N;

const outside = (id: string, x: number): N =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 100 },
    measured: { width: 200, height: 80 },
    data: { label: id, config: { inputs: [{ id: 'in' }], outputs: [{ id: 'out' }] } },
  }) as N;

const TRIGGER = outside('trig', 0);
const SUBMIT = member('m_submit', 400, ['words', 'start'], ['job', 'failure']);
const WAIT = member('m_wait', 700, ['job'], ['result']);
const COLLECT = member('m_collect', 1000, ['job'], ['aligned', 'failure']);
const SINK = outside('sink', 1400);

const EDGES: Edge[] = [
  { id: 'e_in', source: 'trig', sourceHandle: 'out', target: 'm_submit', targetHandle: 'words' },
  { id: 'e1', source: 'm_submit', sourceHandle: 'job', target: 'm_wait', targetHandle: 'job' },
  { id: 'e2', source: 'm_wait', sourceHandle: 'result', target: 'm_collect', targetHandle: 'job' },
  { id: 'e_out', source: 'm_collect', sourceHandle: 'aligned', target: 'sink', targetHandle: 'in' },
];
const NODES = [TRIGGER, SUBMIT, WAIT, COLLECT, SINK];
const opts = (collapsed: string[] = []) => ({
  collapsed: new Set(collapsed),
  nameFor: (id?: string) => (id === 'async-align-words' ? 'Align words (async)' : (id ?? '?')),
  onToggle: () => {},
});

describe('deriveBlockGroups', () => {
  it('groups members by block instance and bounds them with a header', () => {
    const [g] = deriveBlockGroups(NODES);
    expect(g.memberIds).toEqual(['m_submit', 'm_wait', 'm_collect']);
    // members span x 400..1200, y 100..180; padding 16, header 22
    expect(g.box).toEqual({ x: 384, y: 62, width: 832, height: 134 });
  });

  it('one remaining member is not a group', () => {
    expect(deriveBlockGroups([TRIGGER, SUBMIT, SINK])).toEqual([]);
  });
});

describe('deriveProxyPorts', () => {
  it('Needs are inputs no member feeds; Gives are outputs no member drains', () => {
    const { inputs, outputs } = deriveProxyPorts([SUBMIT, WAIT, COLLECT], EDGES);
    expect(inputs.map((p) => p.id)).toEqual([proxyHandleId('m_submit', 'words')]);
    expect(outputs.map((p) => p.id)).toEqual([proxyHandleId('m_collect', 'aligned')]);
  });

  it('never offers a trigger as a Need or an error path as a Give', () => {
    const { inputs, outputs } = deriveProxyPorts([SUBMIT, WAIT, COLLECT], []);
    expect(inputs.some((p) => p.handle === 'start')).toBe(false);
    expect(outputs.some((p) => p.handle === 'failure')).toBe(false);
  });
});

describe('buildBlockView — expanded', () => {
  it('puts the box BEHIND the members and its label ABOVE everything, changing nothing else', () => {
    const { nodes, edges } = buildBlockView(NODES, EDGES, opts());
    expect(nodes[0].type).toBe('blockGroup');
    expect(nodes[0].zIndex).toBe(-1);
    // The label bar is its own node, last and on top, so a node from another
    // block overlapping this one can never cover its controls.
    const label = nodes[nodes.length - 1];
    expect(label.type).toBe('blockLabel');
    expect(label.zIndex).toBeGreaterThan(0);
    expect(label.data.name).toBe('Align words (async)');
    expect(nodes.slice(1, -1).map((n) => n.id)).toEqual(NODES.map((n) => n.id));
    expect(nodes.slice(1, -1).every((n) => !n.hidden)).toBe(true);
    expect(edges).toEqual(EDGES);
  });
});

describe('buildBlockView — collapsed', () => {
  const view = buildBlockView(NODES, EDGES, opts(['inst-1']));

  it('hides the members and places one proxy with the block ports', () => {
    const hidden = view.nodes.filter((n) => n.hidden).map((n) => n.id);
    expect(hidden).toEqual(['m_submit', 'm_wait', 'm_collect']);
    const proxy = view.nodes.find((n) => n.type === 'blockProxy')!;
    expect(proxy.id).toBe(proxyNodeId('inst-1'));
    expect((proxy.data.inputs as { id: string }[]).map((p) => p.id)).toEqual(['m_submit::words']);
    expect((proxy.data.outputs as { id: string }[]).map((p) => p.id)).toEqual([
      'm_collect::aligned',
    ]);
    // The proxy sits where the members' top-left was.
    expect(proxy.position).toEqual({ x: 400, y: 100 });
  });

  it('re-anchors exactly the boundary edges and drops the internal ones', () => {
    expect(view.edges.map((e) => e.id)).toEqual(['blockproxy-edge:e_in', 'blockproxy-edge:e_out']);
    const [inbound, outbound] = view.edges;
    expect(inbound.target).toBe(proxyNodeId('inst-1'));
    expect(inbound.targetHandle).toBe('m_submit::words');
    expect(inbound.source).toBe('trig');
    expect(outbound.source).toBe(proxyNodeId('inst-1'));
    expect(outbound.sourceHandle).toBe('m_collect::aligned');
    expect(outbound.data?.realEdgeId).toBe('e_out');
    expect(view.edges.every((e) => isProxyEdgeId(e.id))).toBe(true);
  });

  it('never mutates the store nodes or edges it was given', () => {
    expect(NODES.every((n) => !n.hidden)).toBe(true);
    expect(EDGES.map((e) => e.target)).toEqual(['m_submit', 'm_wait', 'm_collect', 'sink']);
  });
});

describe('resolveProxyConnection', () => {
  it('translates a proxy end back to the member handle', () => {
    const c = resolveProxyConnection({
      source: 'trig',
      sourceHandle: 'out',
      target: proxyNodeId('inst-1'),
      targetHandle: proxyHandleId('m_submit', 'words'),
    });
    expect(c).toEqual({
      source: 'trig',
      sourceHandle: 'out',
      target: 'm_submit',
      targetHandle: 'words',
    });
  });

  it('leaves an ordinary connection alone', () => {
    const c = { source: 'a', sourceHandle: 'x', target: 'b', targetHandle: 'y' };
    expect(resolveProxyConnection(c)).toEqual(c);
  });

  it('parseProxyHandle round-trips and rejects non-proxy ids', () => {
    expect(parseProxyHandle(proxyHandleId('m', 'h.with.dots'))).toEqual({
      memberId: 'm',
      handle: 'h.with.dots',
    });
    expect(parseProxyHandle('plain')).toBeNull();
    expect(parseProxyHandle(null)).toBeNull();
  });
});
