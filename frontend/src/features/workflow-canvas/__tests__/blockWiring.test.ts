/**
 * After a block is dropped: which inputs still need a connection, and what can feed them.
 */

import { describe, it, expect } from 'vitest';
import type { Edge } from '@xyflow/react';
import { planBlockWiring } from '../utils/blockWiring';

const node = (
  id: string,
  x: number,
  opts: {
    block?: string;
    category?: string;
    inputs?: [string, string[]][];
    outputs?: [string, string[]][];
  }
) =>
  ({
    id,
    position: { x, y: 100 },
    data: {
      label: id,
      category: opts.category,
      blockInstanceId: opts.block,
      config: {
        inputs: (opts.inputs ?? []).map(([h, kinds]) => ({ id: h, kinds, label: h })),
        outputs: (opts.outputs ?? []).map(([h, kinds]) => ({ id: h, kinds, label: h })),
      },
    },
  }) as never;

const TRIGGER = node('trig', 0, { category: 'trigger', outputs: [['trigger', ['any']]] });
const NORMALIZE = node('norm', 200, {
  outputs: [
    ['normalized', ['audio']],
    ['failure', ['error']],
  ],
});
const TEXT = node('text', 250, { outputs: [['summary', ['text']]] });
const FAR_RIGHT = node('right', 2000, { outputs: [['audio', ['audio']]] });
const PRESIGN = node('p', 600, {
  block: 'b1',
  inputs: [['upstream_result', ['audio']]],
  outputs: [['presigned', ['data']]],
});
const TRANSCRIBE = node('t', 900, {
  block: 'b1',
  inputs: [['audio', ['data']]],
  outputs: [['transcript', ['data']]],
});
const INNER: Edge[] = [
  { id: 'i', source: 'p', sourceHandle: 'presigned', target: 't', targetHandle: 'audio' },
];

describe('planBlockWiring', () => {
  it("lists only the block's Needs — inputs no member feeds", () => {
    const needs = planBlockWiring('b1', [TRIGGER, NORMALIZE, PRESIGN, TRANSCRIBE], INNER);
    expect(needs.map((n) => `${n.memberLabel}.${n.handle}`)).toEqual(['p.upstream_result']);
  });

  it('offers compatible outputs only, never an error path, exact kinds before `any`', () => {
    const [need] = planBlockWiring(
      'b1',
      [TRIGGER, NORMALIZE, TEXT, FAR_RIGHT, PRESIGN, TRANSCRIBE],
      INNER
    );
    expect(need.candidates.map((c) => `${c.nodeId}.${c.handle}`)).toEqual([
      'norm.normalized', // exact audio, left of the block
      'right.audio', // exact audio, but to the right
      'trig.trigger', // fits only via `any`
    ]);
    expect(need.candidates[0].exact).toBe(true);
    // `text` cannot feed audio; `failure` is an error path.
    expect(need.candidates.some((c) => c.nodeId === 'text' || c.handle === 'failure')).toBe(false);
  });

  it('a Need already connected from outside is not asked again', () => {
    const wired = [
      ...INNER,
      {
        id: 'w',
        source: 'norm',
        sourceHandle: 'normalized',
        target: 'p',
        targetHandle: 'upstream_result',
      },
    ];
    expect(planBlockWiring('b1', [NORMALIZE, PRESIGN, TRANSCRIBE], wired)).toEqual([]);
  });

  it('on a canvas with nothing else, the Need has no candidates rather than a wrong one', () => {
    const [need] = planBlockWiring('b1', [PRESIGN, TRANSCRIBE], INNER);
    expect(need.candidates).toEqual([]);
  });
});

describe('ranking by what is already on the canvas', () => {
  const blockNode = (
    id: string,
    x: number,
    inst: string,
    member: string,
    io: { inputs?: [string, string[]][]; outputs?: [string, string[]][] }
  ) => {
    const n = node(id, x, { block: inst, ...io }) as unknown as { data: Record<string, unknown> };
    n.data.sourceBlockId = 'transcribe-to-metadata';
    n.data.blockMemberId = member;
    return n as never;
  };
  // Copy 1 already on the canvas: trigger → presign1 → transcribe1.
  const P1 = blockNode('p1', 400, 'c1', 'm1', {
    inputs: [['upstream_result', ['any']]],
    outputs: [['presigned', ['data']]],
  });
  const T1 = blockNode('t1', 700, 'c1', 'm2', {
    inputs: [['audio', ['data']]],
    outputs: [['transcript', ['data']]],
  });
  // Copy 2, just dropped.
  const P2 = blockNode('p2', 400, 'c2', 'm1', {
    inputs: [['upstream_result', ['any']]],
    outputs: [['presigned', ['data']]],
  });
  const T2 = blockNode('t2', 700, 'c2', 'm2', {
    inputs: [['audio', ['data']]],
    outputs: [['transcript', ['data']]],
  });
  const EDGES: Edge[] = [
    {
      id: 'a',
      source: 'trig',
      sourceHandle: 'trigger',
      target: 'p1',
      targetHandle: 'upstream_result',
    },
    { id: 'b', source: 'p1', sourceHandle: 'presigned', target: 't1', targetHandle: 'audio' },
    { id: 'c', source: 'p2', sourceHandle: 'presigned', target: 't2', targetHandle: 'audio' },
  ];

  it('prefers the source the existing copy is fed from, over a nearer internal output', () => {
    const [need] = planBlockWiring('c2', [TRIGGER, P1, T1, P2, T2], EDGES);
    expect(need.candidates[0]).toMatchObject({ nodeId: 'trig', handle: 'trigger' });
  });

  it("demotes another block's internal outputs below open ones", () => {
    const [need] = planBlockWiring('c2', [TRIGGER, P1, T1, P2, T2], EDGES.slice(1));
    const order = need.candidates.map((c) => `${c.nodeId}.${c.handle}`);
    // p1.presigned feeds t1 inside copy 1 → after the open outputs.
    expect(order.indexOf('p1.presigned')).toBeGreaterThan(order.indexOf('t1.transcript'));
  });
});
